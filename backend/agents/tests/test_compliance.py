"""Tests for the compliance-audit capability.

These are network-free: the LLM router is replaced with a stub that returns a
canned findings array, so we can assert on parsing, normalization, risk scoring
and report rendering deterministically.
"""

from __future__ import annotations

import json

import pytest

from agents import compliance
from agents.llm import LLMError, LLMResponse, LLMRouter
from agents.registry import registry


class _StubRouter:
    def __init__(self, content: str, *, provider='groq', model='stub-model'):
        self._content = content
        self._provider = provider
        self._model = model
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        return LLMResponse(content=self._content, provider=self._provider, model=self._model)


# A canned model response: covers some rules, omits others, includes one bad
# severity and one bad status to exercise normalization.
_CANNED = json.dumps([
    {"rule_id": "gdpr-lawful-basis", "status": "compliant", "severity": "high",
     "evidence": "Section 2 cites legitimate interests.", "issue": "", "recommendation": ""},
    {"rule_id": "gdpr-breach-notification", "status": "non_compliant", "severity": "critical",
     "evidence": "Not found in document", "issue": "No 72-hour breach process.",
     "recommendation": "Add a breach-notification procedure."},
    {"rule_id": "gdpr-consent", "status": "partial", "severity": "not-a-real-severity",
     "evidence": "Consent mentioned but withdrawal absent.", "issue": "No withdrawal mechanism.",
     "recommendation": "Describe how to withdraw consent."},
    {"rule_id": "gdpr-data-subject-rights", "status": "weird-status", "severity": "high",
     "evidence": "", "issue": "", "recommendation": ""},
])


@pytest.fixture
def stub_router(monkeypatch):
    router = _StubRouter(_CANNED)
    monkeypatch.setattr(compliance, 'get_router', lambda: router)
    return router


# ─── ruleset loading ──────────────────────────────────────────────────────

def test_list_frameworks_includes_core_packs():
    frameworks = {f['framework'] for f in compliance.list_frameworks()}
    assert {'gdpr', 'hipaa', 'soc2'} <= frameworks


def test_load_ruleset_unknown_raises():
    with pytest.raises(ValueError):
        compliance.load_ruleset('not-a-framework')


def test_each_rule_has_required_fields():
    for fw in ('gdpr', 'hipaa', 'soc2'):
        for rule in compliance.load_ruleset(fw)['rules']:
            assert {'id', 'title', 'requirement', 'severity'} <= rule.keys()
            assert rule['severity'] in compliance.VALID_SEVERITY


# ─── JSON extraction ──────────────────────────────────────────────────────

def test_extract_json_array_handles_fences_and_prose():
    text = 'Here is the result:\n```json\n[{"rule_id": "x"}]\n```\nDone.'
    assert compliance._extract_json_array(text) == [{'rule_id': 'x'}]


def test_extract_json_array_handles_bare_array():
    assert compliance._extract_json_array('[{"a": 1}]') == [{'a': 1}]


# ─── audit + normalization ────────────────────────────────────────────────

def test_run_audit_returns_one_finding_per_rule(stub_router):
    ruleset = compliance.load_ruleset('gdpr')
    result = compliance.run_audit('Some privacy policy text.', framework='gdpr')
    assert len(result['findings']) == len(ruleset['rules'])
    assert result['provider_used'] == 'groq'
    # Order matches the ruleset.
    assert [f['rule_id'] for f in result['findings']] == [r['id'] for r in ruleset['rules']]


def test_run_audit_normalizes_bad_values(stub_router):
    result = compliance.run_audit('text', framework='gdpr')
    by_id = {f['rule_id']: f for f in result['findings']}
    # Invalid severity falls back to the rule's defined severity.
    assert by_id['gdpr-consent']['severity'] in compliance.VALID_SEVERITY
    # An invalid status is not an answer.
    assert by_id['gdpr-data-subject-rights']['status'] == 'not_checked'
    # Neither is a rule the model left out.
    assert by_id['gdpr-dpo-contact']['status'] == 'not_checked'
    assert result['summary']['not_checked'] == 4


def test_run_audit_requires_document(stub_router):
    with pytest.raises(ValueError):
        compliance.run_audit('   ', framework='gdpr')


def test_summary_risk_score_in_range(stub_router):
    result = compliance.run_audit('text', framework='gdpr')
    summary = result['summary']
    assert 0 <= summary['risk_score'] <= 100
    assert summary['risk_level'] in {'Critical', 'High', 'Medium', 'Low', 'Minimal'}
    assert summary['total_rules'] == len(result['findings'])
    # The critical non-compliant breach rule must register as an issue.
    assert summary['issues'] >= 1


# ─── report rendering ─────────────────────────────────────────────────────

def test_render_report_contains_key_sections(stub_router):
    result = compliance.run_audit('text', framework='gdpr')
    md = compliance.render_report(result, document_name='Acme DPA')
    assert '# Compliance Audit — Acme DPA' in md
    assert 'Overall risk:' in md
    assert 'Findings' in md
    assert '72-hour breach notification'.lower() in md.lower() or 'breach' in md.lower()


def test_render_report_amd_provider_shows_privacy_line():
    audit = {
        'framework': 'gdpr', 'framework_name': 'GDPR', 'provider_used': 'amd',
        'model_used': 'llama-3.1-8b', 'summary': {'risk_score': 0, 'risk_level': 'Minimal',
        'issues': 0, 'total_rules': 0, 'status_counts': {}}, 'findings': [],
    }
    md = compliance.render_report(audit)
    assert 'AMD Instinct GPUs (private)' in md


# ─── registry wiring ──────────────────────────────────────────────────────

def test_compliance_tools_registered():
    # Importing agents.compliance (done at top) registers the tools.
    for name in ('audit_document_compliance', 'compliance_report', 'list_compliance_frameworks'):
        assert registry.get(name) is not None


# ─── workflow integration (YAML → runner → report) ─────────────────────────

@pytest.mark.django_db
def test_compliance_audit_workflow_end_to_end(monkeypatch):
    """The shipped compliance_audit.yaml chains audit -> report correctly."""
    from pathlib import Path

    from django.contrib.auth import get_user_model

    from agents.models import Workflow, WorkflowRun
    from agents.services.workflow_runner import WorkflowRunner, load_workflow_yaml

    monkeypatch.setattr(compliance, 'get_router', lambda: _StubRouter(_CANNED))

    spec_path = Path(compliance.__file__).resolve().parent / 'workflows' / 'compliance_audit.yaml'
    spec = load_workflow_yaml(spec_path)
    wf = Workflow.objects.create(slug=spec['slug'], name=spec['name'], spec=spec, is_builtin=True)

    user = get_user_model().objects.create_user(email='audit@example.com', password='pw12345!')
    events = list(WorkflowRunner().run(
        workflow=wf, user=user,
        inputs={'document_text': 'Acme privacy policy text.', 'framework': 'gdpr',
                'document_name': 'Acme Policy'},
    ))

    assert events[-1]['data']['status'] == 'completed'
    report = events[-1]['data']['output']
    assert isinstance(report, str)
    assert '# Compliance Audit — Acme Policy' in report
    assert 'Framework:' in report

    run = WorkflowRun.objects.get(workflow=wf)
    assert run.status == 'completed'
    # The intermediate audit step produced the structured dict the report consumed.
    assert run.outputs['state']['steps']['audit']['output']['framework'] == 'gdpr'


# ─── unusable answers ─────────────────────────────────────────────────────

class _FakeProvider:
    def __init__(self, name, content):
        self.name, self.content, self.calls = name, content, 0

    def is_configured(self):
        return True

    def chat(self, **kwargs):
        self.calls += 1
        return LLMResponse(content=self.content, provider=self.name, model='m')


def _router_with(monkeypatch, *providers):
    router = LLMRouter(chain=[p.name for p in providers])
    router._cache = {p.name: p for p in providers}
    monkeypatch.setattr(compliance, 'get_router', lambda: router)


@pytest.mark.parametrize('bad', [
    '',
    'Sorry, I cannot help with that.',
    '[{"rule_id": "gdpr-lawful-basis", "status": "comp',
    '[]',
    '{"status": "ok"}',
    '[{"rule_id": "made-up-rule", "status": "compliant"}]',
])
def test_unusable_answer_moves_to_next_provider(monkeypatch, bad):
    first, second = _FakeProvider('groq', bad), _FakeProvider('openrouter-free', _CANNED)
    _router_with(monkeypatch, first, second)
    result = compliance.run_audit('Some privacy policy text.', framework='gdpr')
    assert result['provider_used'] == 'openrouter-free'
    assert (first.calls, second.calls) == (1, 1)


def test_audit_fails_clearly_when_every_answer_is_unusable(monkeypatch):
    _router_with(monkeypatch, _FakeProvider('groq', 'no'), _FakeProvider('openrouter-free', '[]'))
    with pytest.raises(LLMError):
        compliance.run_audit('Some privacy policy text.', framework='gdpr')


# ─── quote checking ───────────────────────────────────────────────────────

_DOC = 'We keep data only while your account is active.\nWe notify the regulator within\n72 hours of a breach.'


def _answer(**statuses):
    """A model answer for GDPR: rule suffix -> (status, evidence)."""
    return json.dumps([
        {'rule_id': 'gdpr-' + rule.replace('_', '-'), 'status': status, 'severity': 'high', 'evidence': evidence}
        for rule, (status, evidence) in statuses.items()
    ])


def _audit(monkeypatch, text, *answers):
    """Run an audit where part N of the document gets answer N (an exception fails that part)."""
    queue = list(answers)

    class Router:
        def chat(self, **kwargs):
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return LLMResponse(content=item, provider='groq', model='m')

    monkeypatch.setattr(compliance, 'get_router', lambda: Router())
    result = compliance.run_audit(text, framework='gdpr')
    return result, {f['rule_id']: f for f in result['findings']}


@pytest.mark.parametrize('quote,expected', [
    ('We notify the regulator within 72 hours of a breach.', True),
    ('“we notify the REGULATOR ... 72 hours of a breach”', True),
    ('We notify the regulator within 24 hours of a breach.', False),
    ('We encrypt everything.', False),
    ('72 hours', False),  # too short to prove anything
])
def test_quotes_are_compared_with_the_document(monkeypatch, quote, expected):
    result, by_id = _audit(monkeypatch, _DOC, _answer(breach_notification=('compliant', quote)))
    assert by_id['gdpr-breach-notification']['evidence_verified'] is expected
    assert result['summary']['unverified_quotes'] == (0 if expected else 1)
    assert ('not found in the document' in compliance.render_report(result)) is not expected


def test_not_found_is_not_treated_as_a_quote(monkeypatch):
    _, by_id = _audit(monkeypatch, _DOC, _answer(consent=('not_addressed', 'Not found in document')))
    assert by_id['gdpr-consent']['evidence'] == ''
    assert by_id['gdpr-consent']['evidence_verified'] is None


def test_unchecked_rules_do_not_move_the_score(monkeypatch):
    result, _ = _audit(monkeypatch, _DOC, _answer(breach_notification=('compliant', 'within 72 hours of a breach')))
    assert result['summary']['risk_score'] == 0
    assert result['summary']['issues'] == 0
    assert '## Not checked' in compliance.render_report(result)


# ─── long documents ───────────────────────────────────────────────────────

_FILLER = 'This paragraph is about something else entirely.\n\n'
_LONG_DOC = _FILLER * 400 + 'We notify the regulator within 72 hours of a breach.'  # 2 parts


def _silent():
    rules = compliance.load_ruleset('gdpr')['rules']
    return json.dumps([{'rule_id': r['id'], 'status': 'not_addressed', 'evidence': ''} for r in rules])


def test_split_covers_the_whole_document():
    text = ''.join(f'Sentence number {i}. ' for i in range(4000))
    parts = compliance._split_document(text)
    assert len(parts) > 1
    assert all(len(p) <= compliance.PART_CHARS for p in parts)
    rebuilt = parts[0]
    for part in parts[1:]:
        rebuilt += part[compliance.PART_OVERLAP:]
    assert rebuilt == text


def test_a_clause_near_the_end_is_found(monkeypatch):
    late = json.loads(_silent())
    for item in late:
        if item['rule_id'] == 'gdpr-breach-notification':
            item.update(status='compliant', evidence='We notify the regulator within 72 hours of a breach.')
    result, by_id = _audit(monkeypatch, _LONG_DOC, _silent(), json.dumps(late))
    assert by_id['gdpr-breach-notification']['status'] == 'compliant'
    assert by_id['gdpr-consent']['status'] == 'not_addressed'
    assert result['coverage'] == {'complete': True, 'parts': 2, 'parts_read': 2}


def test_one_part_cannot_call_a_rule_broken_without_a_quote(monkeypatch):
    claims = json.loads(_silent())
    claims[0]['status'] = 'non_compliant'
    _, by_id = _audit(monkeypatch, _LONG_DOC, json.dumps(claims), _silent())
    assert by_id[claims[0]['rule_id']]['status'] == 'not_addressed'


def test_unread_parts_are_reported_not_hidden(monkeypatch):
    monkeypatch.setattr(compliance, 'LONG_AUDIT_SECONDS', 0)
    result, by_id = _audit(monkeypatch, _LONG_DOC, _silent(), LLMError('busy'))
    assert result['coverage'] == {'complete': False, 'parts': 2, 'parts_read': 1}
    assert {f['status'] for f in result['findings']} == {'not_checked'}
    assert result['summary']['risk_level'] == 'Unknown'
    assert 'Incomplete audit' in compliance.render_report(result)


def test_a_busy_provider_is_retried_for_long_documents(monkeypatch):
    waits = []
    monkeypatch.setattr(compliance.time, 'sleep', waits.append)
    result, _ = _audit(monkeypatch, _LONG_DOC, _silent(), LLMError('busy'), _silent())
    assert result['coverage']['complete'] is True
    assert waits == [compliance.RETRY_WAIT_SECONDS]


# ─── REST API ──────────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_compliance_api_audit_and_frameworks(monkeypatch):
    from django.contrib.auth import get_user_model
    from rest_framework.test import APIClient

    # The request names a provider, so stub the lookup itself: CI has no AI key.
    monkeypatch.setattr(compliance, '_router_for', lambda provider: _StubRouter(_CANNED))

    user = get_user_model().objects.create_user(email='api@example.com', password='pw12345!')
    client = APIClient()
    client.force_authenticate(user=user)

    # frameworks list
    res = client.get('/api/agents/compliance/frameworks/')
    assert res.status_code == 200
    frameworks = {f['framework'] for f in res.json()['frameworks']}
    assert {'gdpr', 'hipaa', 'soc2'} <= frameworks

    # audit
    res = client.post('/api/agents/compliance/audit/', {
        'document_text': 'Acme privacy policy text.',
        'framework': 'gdpr',
        'provider': 'groq',
        'document_name': 'Acme Policy',
    }, format='json')
    assert res.status_code == 200, res.content
    body = res.json()
    assert body['framework'] == 'gdpr'
    assert body['provider_used'] == 'groq'
    assert len(body['findings']) == len(compliance.load_ruleset('gdpr')['rules'])
    assert '# Compliance Audit — Acme Policy' in body['report_markdown']


@pytest.mark.django_db
def test_compliance_api_rejects_bad_input(monkeypatch):
    from django.contrib.auth import get_user_model
    from rest_framework.test import APIClient

    monkeypatch.setattr(compliance, 'get_router', lambda: _StubRouter(_CANNED))
    user = get_user_model().objects.create_user(email='api2@example.com', password='pw12345!')
    client = APIClient()
    client.force_authenticate(user=user)

    # empty document -> 400
    assert client.post('/api/agents/compliance/audit/',
                       {'document_text': '   '}, format='json').status_code == 400
    # bad provider -> 400
    assert client.post('/api/agents/compliance/audit/',
                       {'document_text': 'x', 'provider': 'hackercloud'}, format='json').status_code == 400
    # unknown framework -> 400
    assert client.post('/api/agents/compliance/audit/',
                       {'document_text': 'x', 'framework': 'nope'}, format='json').status_code == 400


def test_compliance_api_requires_auth():
    from rest_framework.test import APIClient
    assert APIClient().get('/api/agents/compliance/frameworks/').status_code in (401, 403)
