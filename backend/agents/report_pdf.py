"""Render a compliance audit as a PDF."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict, List
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .compliance import ISSUE_STATUSES, NOT_CHECKED, _SEVERITY_ORDER

_FONT_DIR = Path('/usr/share/fonts/truetype/dejavu')
_LABELS = {
    'non_compliant': 'Non-compliant',
    'partial': 'Partial',
    'not_addressed': 'Not addressed',
    'compliant': 'Compliant',
    NOT_CHECKED: 'Not checked',
}
_COLORS = {
    'non_compliant': '#b91c1c',
    'partial': '#b45309',
    'not_addressed': '#4b5563',
    'compliant': '#15803d',
    NOT_CHECKED: '#1d4ed8',
}


def _fonts() -> tuple:
    """DejaVu covers most alphabets; the built-in Helvetica is Western only."""
    if 'DejaVu' in pdfmetrics.getRegisteredFontNames():
        return 'DejaVu', 'DejaVu-Bold'
    regular, bold = _FONT_DIR / 'DejaVuSans.ttf', _FONT_DIR / 'DejaVuSans-Bold.ttf'
    if regular.exists() and bold.exists():
        pdfmetrics.registerFont(TTFont('DejaVu', str(regular)))
        pdfmetrics.registerFont(TTFont('DejaVu-Bold', str(bold)))
        return 'DejaVu', 'DejaVu-Bold'
    return 'Helvetica', 'Helvetica-Bold'


def render_pdf(audit: Dict[str, Any], document_name: str, date: str = '') -> bytes:
    regular, bold = _fonts()
    body = ParagraphStyle('body', fontName=regular, fontSize=9.5, leading=14, textColor=colors.HexColor('#1f2937'))
    small = ParagraphStyle('small', parent=body, fontSize=8.5, leading=12, textColor=colors.HexColor('#4b5563'))
    title = ParagraphStyle('title', parent=body, fontName=bold, fontSize=18, leading=23, spaceAfter=6)
    heading = ParagraphStyle('heading', parent=body, fontName=bold, fontSize=13, leading=17, spaceBefore=14, spaceAfter=6)
    rule = ParagraphStyle('rule', parent=body, fontName=bold, fontSize=10.5, leading=14)
    notice = ParagraphStyle(
        'notice', parent=body, backColor=colors.HexColor('#fffbeb'), borderColor=colors.HexColor('#f59e0b'),
        borderWidth=0.7, borderPadding=6, spaceBefore=16, spaceAfter=16,
    )

    def text(value: Any, style: ParagraphStyle = body) -> Paragraph:
        return Paragraph(escape(str(value)).replace('\n', '<br/>'), style)

    def labelled(label: str, value: str) -> Paragraph:
        return Paragraph(f'<font name="{bold}">{label}:</font> {escape(value)}', body)

    summary = audit.get('summary', {})
    findings = audit.get('findings', [])
    on_amd = audit.get('provider_used') == 'amd'
    ran_on = 'your own AMD GPUs' if on_amd else audit.get('provider_used', '')

    story: List[Any] = [
        text(f'Compliance audit: {document_name}', title),
        labelled('Framework', str(audit.get('framework_name', ''))),
        labelled('Overall risk', f'{summary.get("risk_level", "Unknown")} ({summary.get("risk_score", 0)}/100)'),
        labelled('Result', f'{summary.get("issues", 0)} of {summary.get("total_rules", 0)} checks raised a gap'),
        labelled('Audited on', f'{ran_on} ({audit.get("model_used", "")})'),
    ]
    if date:
        story.append(labelled('Date', date))

    coverage = audit.get('coverage') or {}
    if coverage and not coverage.get('complete'):
        story.append(text(
            f'Incomplete audit: only {coverage.get("parts_read")} of {coverage.get("parts")} parts of this '
            f'document could be read.', notice))
    if summary.get('unverified_quotes'):
        story.append(text(
            f'Check these yourself: {summary["unverified_quotes"]} quote(s) could not be found word for word '
            f'in the document.', notice))

    counts = summary.get('status_counts', {})
    table = Table(
        [[text(label, small), text(counts.get(status, 0), small)] for status, label in _LABELS.items()],
        colWidths=[45 * mm, 20 * mm], hAlign='LEFT',
    )
    table.setStyle(TableStyle([
        ('LINEBELOW', (0, 0), (-1, -1), 0.4, colors.HexColor('#d1d5db')),
        ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    story += [Spacer(1, 10), table]

    def section(name: str, items: List[Dict[str, Any]]) -> None:
        if not items:
            return
        story.append(text(name, heading))
        for f in items:
            status = f['status']
            tag = _LABELS.get(status, status)
            if status in ISSUE_STATUSES:
                tag += f', {f.get("severity", "")} severity'
            block = [
                text(f['title'], rule),
                Paragraph(
                    f'<font color="{_COLORS.get(status, "#4b5563")}">{escape(tag)}</font>'
                    f' &nbsp; {escape(f.get("reference", ""))}', small),
            ]
            if f.get('evidence'):
                block.append(labelled('Quote', f'"{f["evidence"]}"'))
                if f.get('evidence_verified') is False:
                    block.append(text('This quote was not found in the document.', small))
            if f.get('issue'):
                block.append(labelled('Issue', f['issue']))
            if f.get('recommendation'):
                block.append(labelled('Fix', f['recommendation']))
            block.append(Spacer(1, 9))
            story.append(KeepTogether(block))

    gaps = [f for f in findings if f['status'] in ISSUE_STATUSES]
    gaps.sort(key=lambda f: _SEVERITY_ORDER.index(f['severity']) if f['severity'] in _SEVERITY_ORDER else 99)
    section('Gaps', gaps)
    section('Not checked', [f for f in findings if f['status'] == NOT_CHECKED])
    section('Satisfied checks', [f for f in findings if f['status'] == 'compliant'])

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(regular, 7.5)
        canvas.setFillColor(colors.HexColor('#6b7280'))
        canvas.drawString(20 * mm, 12 * mm, 'Generated by AI with Sovereign. Not legal advice.')
        canvas.drawRightString(A4[0] - 20 * mm, 12 * mm, f'Page {doc.page}')
        canvas.restoreState()

    out = io.BytesIO()
    SimpleDocTemplate(
        out, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=20 * mm,
        title=f'Compliance audit: {document_name}', author='Sovereign',
    ).build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
