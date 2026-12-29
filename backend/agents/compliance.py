"""
Compliance & document-audit capability for Sovereign.

The flagship use case: a regulated team uploads a contract or policy and the
agent audits it against a regulatory framework (GDPR, HIPAA, SOC 2), returning a
cited, severity-ranked risk report. Inference runs through the multi-provider
router (:mod:`agents.llm`), so the *same* audit can run privately on the
customer's own AMD Instinct GPUs (``provider='amd'``) or on a fast managed
endpoint (``provider='groq'``). That toggle is the whole product story:
confidential documents never have to leave your own hardware.

Two registry tools compose into the ``compliance_audit`` workflow:

    audit_document_compliance(document_text, framework, provider) -> audit dict
    compliance_report(audit, document_name)                       -> markdown

The audit *shape* is deterministic (always the same JSON structure and always
one finding per rule) even though the individual judgments come from an LLM.
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from .llm import LLMError, LLMRouter, get_router
from .registry import register_tool

logger = logging.getLogger(__name__)

RULESETS_DIR = Path(__file__).resolve().parent / 'rulesets'

#: Most text one audit will read. The API rejects anything longer.
MAX_DOC_CHARS = 100_000

#: Longer documents are read in parts of this size, because providers limit how
#: much text one request may carry. Parts overlap so a clause isn't cut in two.
PART_CHARS = 16_000
PART_OVERLAP = 600

#: When a provider is rate-limited part-way through a long document, wait and
#: retry until this much time has passed, then report what was not read.
LONG_AUDIT_SECONDS = 240
RETRY_WAIT_SECONDS = 20

#: Relative weight of each severity band when computing the overall risk score.
SEVERITY_WEIGHTS = {'critical': 10, 'high': 6, 'medium': 3, 'low': 1}

#: How much "risk" each compliance status contributes (0 = no risk).
STATUS_RISK = {
    'compliant': 0.0,
    'partial': 0.5,
    'not_addressed': 0.7,
    'non_compliant': 1.0,
}

VALID_STATUS = set(STATUS_RISK)

#: Set by us, never by the model: no usable answer for this rule.
NOT_CHECKED = 'not_checked'
VALID_SEVERITY = set(SEVERITY_WEIGHTS)

# Statuses that represent an actual gap worth reporting.
ISSUE_STATUSES = {'non_compliant', 'partial', 'not_addressed'}


# ─── Ruleset loading ───────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def _load_all_rulesets() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if RULESETS_DIR.exists():
        for path in sorted(RULESETS_DIR.glob('*.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                out[data['framework'].lower()] = data
            except Exception as exc:  # noqa: BLE001
                logger.warning('Skipping invalid ruleset %s: %s', path, exc)
    return out


def list_frameworks() -> List[Dict[str, Any]]:
    """Metadata for every available framework (for the builder/UI)."""
    return [
        {
            'framework': key,
            'name': rs.get('name', key),
            'description': rs.get('description', ''),
            'num_rules': len(rs.get('rules', [])),
        }
        for key, rs in _load_all_rulesets().items()
    ]


def load_ruleset(framework: str) -> Dict[str, Any]:
    rs = _load_all_rulesets().get((framework or '').lower())
    if rs is None:
        available = ', '.join(sorted(_load_all_rulesets().keys())) or 'none'
        raise ValueError(
            f'Unknown compliance framework: {framework!r}. Available: {available}'
        )
    return rs


# ─── LLM plumbing ────────────────────────────────────────────────────────


def _router_for(provider: Optional[str]) -> LLMRouter:
    """Return a router that prefers ``provider`` but still falls back.

    ``provider='amd'`` routes inference onto the customer's own AMD Instinct
    GPUs; anything else uses the configured default chain.
    """
    if provider:
        chain: List[str] = []
        for name in [provider, 'amd', 'groq', 'cloudflare', 'openrouter-free']:
            if name and name not in chain:
                chain.append(name)
        return LLMRouter(chain=chain)
    return get_router()


def _extract_json_array(text: str) -> Any:
    """Best-effort parse of a JSON array from a model response.

    Tolerates ```json fences and leading/trailing prose, which reasoning
    models sometimes emit around the payload.
    """
    if not text:
        raise ValueError('empty model response')
    # Strip Markdown code fences.
    fenced = re.search(r'```(?:json)?\s*(.+?)```', text, re.DOTALL)
    candidate = fenced.group(1).strip() if fenced else text.strip()
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass
    # Fall back to the outermost [...] span.
    start, end = candidate.find('['), candidate.rfind(']')
    if start != -1 and end != -1 and end > start:
        return json.loads(candidate[start:end + 1])
    raise ValueError('no JSON array found in model response')


_SYSTEM_PROMPT = (
    'You are a meticulous compliance auditor. You assess a DOCUMENT against a '
    'list of RULES from a regulatory framework. For each rule decide whether the '
    'document satisfies it, then cite the evidence.\n\n'
    'Respond with ONLY a JSON array — no prose, no Markdown. Each element:\n'
    '{\n'
    '  "rule_id": "<the rule id, verbatim>",\n'
    '  "status": "compliant" | "partial" | "non_compliant" | "not_addressed",\n'
    '  "severity": "critical" | "high" | "medium" | "low",\n'
    '  "evidence": "<one short passage copied word for word from the document; empty string if there is none>",\n'
    '  "issue": "<what is missing or wrong; empty string if compliant>",\n'
    '  "recommendation": "<concrete fix; empty string if compliant>"\n'
    '}\n\n'
    'Use "not_addressed" when the document is simply silent on the rule. Use '
    '"partial" when it is mentioned but incomplete. Base every judgment strictly '
    'on the document text provided — do not invent content.'
)


def _split_document(text: str) -> List[str]:
    """Split a document into overlapping parts, preferring paragraph breaks."""
    parts: List[str] = []
    start = 0
    while len(text) - start > PART_CHARS:
        end = start + PART_CHARS
        for sep in ('\n\n', '\n', '. ', ' '):
            cut = text.rfind(sep, start + PART_CHARS // 2, end)
            if cut != -1:
                end = cut + len(sep)
                break
        parts.append(text[start:end])
        start = end - PART_OVERLAP
    parts.append(text[start:])
    return parts


def _build_user_prompt(part: str, ruleset: Dict[str, Any], number: int = 1, total: int = 1) -> str:
    rules_block = '\n'.join(
        f'- id: {r["id"]}\n  title: {r["title"]}\n  requirement: {r["requirement"]}'
        for r in ruleset['rules']
    )
    note = (
        f'This is part {number} of {total} of a longer document. Judge only this part, and use '
        f'"not_addressed" for any rule it does not mention.\n\n'
    ) if total > 1 else ''
    return (
        f'FRAMEWORK: {ruleset.get("name", ruleset["framework"])}\n\n'
        f'RULES:\n{rules_block}\n\n{note}'
        f'DOCUMENT:\n"""\n{part}\n"""\n\n'
        f'Return one JSON object per rule, in the same order as the rules above.'
    )


def _words(text: str) -> str:
    """Reduce text to lower-case words, so only the wording is compared."""
    return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', text).lower()))


def _quote_in_document(quote: str, document_words: str) -> bool:
    """Whether every piece of ``quote`` (split at "...") is in the document."""
    pieces = [_words(p) for p in re.split(r'\.{3,}|…', quote)]
    pieces = [p for p in pieces if p]
    if sum(len(p.split()) for p in pieces) < 3:
        return False  # too short to prove anything
    return all(f' {p} ' in f' {document_words} ' for p in pieces)


def _status_of(item: Dict[str, Any]) -> str:
    return str(item.get('status', '')).lower().strip()


def _parse_audit(text: str, ruleset: Dict[str, Any]) -> List[Any]:
    """Parse a model's audit, raising ``ValueError`` if it is unusable.

    An answer that matches none of the rules is rejected too: otherwise it
    would be reported as a real audit with every rule "not addressed".
    """
    raw = _extract_json_array(text)
    rule_ids = {r['id'] for r in ruleset['rules']}
    if not isinstance(raw, list) or not any(
        isinstance(item, dict)
        and str(item.get('rule_id')) in rule_ids
        and _status_of(item) in VALID_STATUS
        for item in raw
    ):
        raise ValueError('the answer matches none of the rules')
    return raw


_STATUS_RANK = {'not_addressed': 0, 'partial': 1, 'compliant': 2, 'non_compliant': 3}
_NO_EVIDENCE = re.compile(r'^\W*(not (found|present|mentioned|addressed)\b.*|none|n/?a)?\W*$', re.I | re.S)


def _judge_rule(rule_id: str, answers: List[List[Any]], document_words: str) -> Dict[str, Any]:
    """Combine what each part of the document said about one rule.

    A judgment backed by a real quote beats one without. A rule that some part
    skipped, and no other part settled, is "not checked" rather than a gap.
    """
    best: Optional[Dict[str, Any]] = None
    best_key = (-1, -1)
    skipped = False
    for answer in answers:
        item = next(
            (i for i in answer if isinstance(i, dict)
             and str(i.get('rule_id')) == rule_id and _status_of(i) in VALID_STATUS),
            None,
        )
        if item is None:
            skipped = True
            continue
        quote = str(item.get('evidence') or '').strip().strip('"“”').strip()
        if _NO_EVIDENCE.match(quote):
            quote = ''
        verified = bool(quote) and _quote_in_document(quote, document_words)
        status = _status_of(item)
        if len(answers) > 1 and status == 'non_compliant' and not verified:
            # One part can't show that the whole document lacks something.
            status = 'not_addressed'
        key = (int(verified and status != 'not_addressed'), _STATUS_RANK[status])
        if key > best_key:
            best_key = key
            best = {**item, 'status': status, 'evidence': quote, 'evidence_verified': verified}
    if best is None or (skipped and best['status'] == 'not_addressed'):
        return {'status': NOT_CHECKED}
    return best


def _normalize_findings(
    answers: List[List[Any]], ruleset: Dict[str, Any], document: str, complete: bool = True,
) -> List[Dict[str, Any]]:
    """Merge model output with rule metadata; guarantee one finding per rule."""
    document_words = _words(document)
    findings: List[Dict[str, Any]] = []
    for rule in ruleset['rules']:
        item = _judge_rule(rule['id'], answers, document_words)
        status = item['status']
        if status == 'not_addressed' and not complete:
            status = NOT_CHECKED  # it may be covered in the text we could not read
        checked = status != NOT_CHECKED
        # Severity only matters for gaps; anchor it to the rule's defined band
        # unless the model proposes a valid one for an actual issue.
        severity = str(item.get('severity', '')).lower().strip()
        if severity not in VALID_SEVERITY:
            severity = rule.get('severity', 'medium')
        evidence = item.get('evidence', '') if checked else ''
        findings.append({
            'rule_id': rule['id'],
            'title': rule['title'],
            'requirement': rule['requirement'],
            'reference': rule.get('reference', ''),
            'status': status,
            'severity': severity,
            'evidence': evidence,
            # None when there is no quote to verify.
            'evidence_verified': item.get('evidence_verified') if evidence else None,
            'issue': str(item.get('issue', '') or '').strip() if checked else '',
            'recommendation': str(item.get('recommendation', '') or '').strip() if checked else '',
        })
    return findings


def _summarize(findings: List[Dict[str, Any]], ruleset: Dict[str, Any]) -> Dict[str, Any]:
    status_counts = {s: 0 for s in [*VALID_STATUS, NOT_CHECKED]}
    severity_counts = {s: 0 for s in VALID_SEVERITY}
    actual = 0.0
    possible = 0.0
    for f in findings:
        status_counts[f['status']] += 1
        if f['status'] == NOT_CHECKED:
            continue  # unknown, so it must not move the score either way
        # Weight by the rule's defined severity for a stable, deterministic score.
        rule_severity = next(
            (r.get('severity', 'medium') for r in ruleset['rules'] if r['id'] == f['rule_id']),
            'medium',
        )
        weight = SEVERITY_WEIGHTS.get(rule_severity, 3)
        possible += weight
        actual += STATUS_RISK[f['status']] * weight
        if f['status'] in ISSUE_STATUSES:
            severity_counts[f['severity']] += 1

    risk_score = int(round(100 * actual / possible)) if possible else 0
    if not possible:
        risk_level = 'Unknown'
    elif risk_score >= 70:
        risk_level = 'Critical'
    elif risk_score >= 45:
        risk_level = 'High'
    elif risk_score >= 20:
        risk_level = 'Medium'
    elif risk_score > 0:
        risk_level = 'Low'
    else:
        risk_level = 'Minimal'

    return {
        'total_rules': len(findings),
        'issues': sum(1 for f in findings if f['status'] in ISSUE_STATUSES),
        'not_checked': status_counts[NOT_CHECKED],
        'unverified_quotes': sum(1 for f in findings if f['evidence_verified'] is False),
        'status_counts': status_counts,
        'severity_counts': severity_counts,
        'risk_score': risk_score,
        'risk_level': risk_level,
    }


# ─── Public audit entrypoint ─────────────────────────────────────────────


def _ask(router: LLMRouter, part: str, ruleset: Dict[str, Any], number: int, total: int):
    """Audit one part of a document, raising ``LLMError`` if nothing usable came back."""
    response = router.chat(
        messages=[
            {'role': 'system', 'content': _SYSTEM_PROMPT},
            {'role': 'user', 'content': _build_user_prompt(part, ruleset, number, total)},
        ],
        tools=None,
        tool_choice='auto',
        model=None,
        temperature=0.0,
        max_tokens=3000,
        # An unreadable answer moves on to the next provider.
        validate=lambda res: _parse_audit(res.content, ruleset),
    )
    try:
        _parse_audit(response.content, ruleset)
    except ValueError as exc:
        raise LLMError(f'Could not parse audit response: {exc}') from exc
    return response


def run_audit(
    document_text: str,
    framework: str = 'gdpr',
    provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Audit ``document_text`` against ``framework``; return a structured result.

    Importable directly (e.g. from API views) as well as via the registered
    tool below.
    """
    if not (document_text or '').strip():
        raise ValueError('document_text is required')
    ruleset = load_ruleset(framework)
    router = _router_for(provider)

    text = document_text[:MAX_DOC_CHARS]
    parts = _split_document(text)
    deadline = time.monotonic() + LONG_AUDIT_SECONDS
    answers: List[List[Any]] = []
    responses = []
    parts_read = 0
    last_error: Optional[LLMError] = None
    for number, part in enumerate(parts, start=1):
        while True:
            try:
                response = _ask(router, part, ruleset, number, len(parts))
            except LLMError as exc:
                last_error = exc
                if len(parts) > 1 and time.monotonic() + RETRY_WAIT_SECONDS < deadline:
                    time.sleep(RETRY_WAIT_SECONDS)
                    continue
                break
            responses.append(response)
            answers.append(_parse_audit(response.content, ruleset))
            parts_read += 1
            break
    if not answers:
        raise last_error or LLMError('No part of the document could be checked')

    complete = parts_read == len(parts) and len(text) == len(document_text)
    findings = _normalize_findings(answers, ruleset, text, complete)
    summary = _summarize(findings, ruleset)
    return {
        'framework': ruleset['framework'],
        'framework_name': ruleset.get('name', ruleset['framework']),
        # A long document may have been read by more than one provider.
        'provider_used': ', '.join(dict.fromkeys(r.provider for r in responses)),
        'model_used': ', '.join(dict.fromkeys(r.model for r in responses)),
        'coverage': {'complete': complete, 'parts': len(parts), 'parts_read': parts_read},
        'summary': summary,
        'findings': findings,
    }


# ─── Markdown report ─────────────────────────────────────────────────────


_STATUS_LABEL = {
    'compliant': '✅ Compliant',
    'partial': '⚠️ Partial',
    'not_addressed': '⬜ Not addressed',
    'non_compliant': '❌ Non-compliant',
    NOT_CHECKED: '❔ Not checked',
}
_SEVERITY_ORDER = ['critical', 'high', 'medium', 'low']


def _evidence_text(finding: Dict[str, Any]) -> str:
    quote = finding.get('evidence')
    if not quote:
        return 'No quote given'
    if finding.get('evidence_verified') is False:
        return f'"{quote}" (**quote not found in the document**)'
    return f'"{quote}"'


def render_report(audit: Dict[str, Any], document_name: str = 'Document') -> str:
    """Render a cited, severity-ranked Markdown risk report from an audit dict."""
    summary = audit.get('summary', {})
    findings = audit.get('findings', [])
    lines: List[str] = []

    lines.append(f'# Compliance Audit — {document_name}')
    lines.append('')
    lines.append(f'**Framework:** {audit.get("framework_name", audit.get("framework", "?"))}')
    lines.append(
        f'**Overall risk:** {summary.get("risk_level", "?")} '
        f'({summary.get("risk_score", 0)}/100)'
    )
    lines.append(
        f'**Result:** {summary.get("issues", 0)} of {summary.get("total_rules", 0)} '
        f'checks raised a gap.'
    )
    # The sovereignty line — where inference actually ran.
    prov = audit.get('provider_used', '')
    if prov:
        where = 'your own AMD Instinct GPUs (private)' if prov == 'amd' else f'{prov}'
        lines.append(f'**Audited on:** {where} · model `{audit.get("model_used", "?")}`')
    lines.append('')

    coverage = audit.get('coverage') or {}
    if coverage and not coverage.get('complete'):
        lines.append(
            f'> **Incomplete audit:** only {coverage["parts_read"]} of {coverage["parts"]} parts of this '
            f'document could be read. Rules with no match so far are marked "Not checked".'
        )
        lines.append('')
    if summary.get('unverified_quotes'):
        lines.append(
            f'> **Check these yourself:** {summary["unverified_quotes"]} quote(s) could not be found '
            f'word for word in the document.'
        )
        lines.append('')

    sc = summary.get('status_counts', {})
    lines.append('| Status | Count |')
    lines.append('| --- | --- |')
    for status in ['non_compliant', 'partial', 'not_addressed', 'compliant', NOT_CHECKED]:
        lines.append(f'| {_STATUS_LABEL[status]} | {sc.get(status, 0)} |')
    lines.append('')

    issues = [f for f in findings if f['status'] in ISSUE_STATUSES]
    if issues:
        lines.append('## Findings')
        lines.append('')
        issues.sort(key=lambda f: _SEVERITY_ORDER.index(f['severity'])
                    if f['severity'] in _SEVERITY_ORDER else 99)
        for f in issues:
            lines.append(f'### {_STATUS_LABEL[f["status"]]} — {f["title"]}  `[{f["severity"].upper()}]`')
            if f.get('reference'):
                lines.append(f'*Reference:* {f["reference"]}')
            lines.append('')
            lines.append(f'- **Requirement:** {f["requirement"]}')
            lines.append(f'- **Evidence:** {_evidence_text(f)}')
            if f.get('issue'):
                lines.append(f'- **Issue:** {f["issue"]}')
            if f.get('recommendation'):
                lines.append(f'- **Recommendation:** {f["recommendation"]}')
            lines.append('')

    compliant = [f for f in findings if f['status'] == 'compliant']
    if compliant:
        lines.append('## Satisfied checks')
        lines.append('')
        for f in compliant:
            lines.append(f'- ✅ {f["title"]}: {_evidence_text(f)}')
        lines.append('')

    not_checked = [f for f in findings if f['status'] == NOT_CHECKED]
    if not_checked:
        lines.append('## Not checked')
        lines.append('')
        lines.append('The audit gave no answer for these rules. This is not a finding either way.')
        lines.append('')
        for f in not_checked:
            lines.append(f'- ❔ {f["title"]}')
        lines.append('')

    return '\n'.join(lines).strip() + '\n'


# ─── Registry tools (composed by the compliance_audit workflow) ─────────────


@register_tool(
    name='list_compliance_frameworks',
    description='List the regulatory frameworks available for a compliance audit (e.g. GDPR, HIPAA, SOC 2).',
    parameters={'type': 'object', 'properties': {}},
    category='compliance',
)
def list_compliance_frameworks_tool() -> List[Dict[str, Any]]:
    return list_frameworks()


@register_tool(
    name='audit_document_compliance',
    description=(
        'Audit a document (contract, policy, privacy notice) against a regulatory '
        'framework and return structured, cited findings with a risk score. Use for '
        'compliance review of legal/governance text.'
    ),
    parameters={
        'type': 'object',
        'properties': {
            'document_text': {'type': 'string', 'description': 'Full text of the document to audit.'},
            'framework': {
                'type': 'string',
                'enum': ['gdpr', 'hipaa', 'soc2'],
                'default': 'gdpr',
                'description': 'Regulatory framework to audit against.',
            },
            'provider': {
                'type': 'string',
                'description': "LLM provider override. Use 'amd' to run privately on AMD Instinct GPUs, "
                               "'groq' for the fast managed path. Empty = configured default.",
                'default': '',
            },
        },
        'required': ['document_text'],
    },
    category='compliance',
    timeout_s=180,
)
def audit_document_compliance(
    document_text: str,
    framework: str = 'gdpr',
    provider: str = '',
) -> Dict[str, Any]:
    return run_audit(document_text, framework=framework, provider=provider or None)


@register_tool(
    name='compliance_report',
    description='Render a Markdown risk report from the structured output of audit_document_compliance.',
    parameters={
        'type': 'object',
        'properties': {
            'audit': {'type': 'object', 'description': 'The audit object returned by audit_document_compliance.'},
            'document_name': {'type': 'string', 'default': 'Document'},
        },
        'required': ['audit'],
    },
    category='compliance',
)
def compliance_report(audit: Dict[str, Any], document_name: str = 'Document') -> str:
    return render_report(audit, document_name=document_name)
