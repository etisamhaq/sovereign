"""Tests for document upload, audit history, PDF reports and the admin command."""
import io
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from docx import Document
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas
from rest_framework.test import APIClient

from agents.documents import DocumentError, extract_text
from agents.models import ComplianceAudit
from agents.report_pdf import render_pdf

RESULT = {
    'framework': 'gdpr', 'framework_name': 'GDPR', 'provider_used': 'groq', 'model_used': 'test-model',
    'coverage': {'complete': False, 'parts': 3, 'parts_read': 2},
    'summary': {
        'risk_level': 'High', 'risk_score': 60, 'issues': 1, 'total_rules': 2, 'not_checked': 1,
        'unverified_quotes': 1,
        'status_counts': {'non_compliant': 1, 'partial': 0, 'not_addressed': 0, 'compliant': 0, 'not_checked': 1},
    },
    'findings': [
        {'rule_id': 'a', 'title': 'Breach <b>notice', 'reference': 'Art. 33', 'status': 'non_compliant',
         'requirement': 'Tell the authority', 'severity': 'high', 'evidence': 'we & they', 'evidence_verified': False, 'issue': 'None given',
         'recommendation': 'Add one'},
        {'rule_id': 'b', 'title': 'Consent', 'reference': 'Art. 7', 'status': 'not_checked', 'requirement': 'Ask first', 'severity': 'low',
         'evidence': '', 'evidence_verified': None, 'issue': '', 'recommendation': ''},
    ],
}


def _pdf(text='Breach notice within 72 hours'):
    out = io.BytesIO()
    page = canvas.Canvas(out)
    page.drawString(72, 700, text)
    page.save()
    return out.getvalue()


def _docx():
    doc = Document()
    doc.add_paragraph('First paragraph')
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = 'Retention', '30 days'
    doc.add_paragraph('Last paragraph')
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def test_reads_pdf_word_and_text():
    assert 'within 72 hours' in extract_text(_pdf(), 'a.pdf')
    word = extract_text(_docx(), 'A.DOCX')
    assert word.index('First') < word.index('Retention | 30 days') < word.index('Last')
    assert extract_text('caf\u00e9'.encode(), 'a.txt') == 'caf\u00e9'


@pytest.mark.parametrize('data,name,message', [
    (b'x', 'a.exe', 'Upload a PDF'),
    (b'x', 'a.doc', 'old Word format'),
    (b'%PDF-1.4 broken', 'a.pdf', 'could not be read'),
    (b'PK broken', 'a.docx', 'could not be read'),
    (_pdf(''), 'scan.pdf', 'No text'),
    (b'x' * (10 * 1024 * 1024 + 1), 'a.txt', 'larger than 10 MB'),
])
def test_unusable_files_are_explained(data, name, message):
    with pytest.raises(DocumentError, match=message):
        extract_text(data, name)


def test_password_protected_pdf_is_refused():
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(_pdf())))
    writer.encrypt('secret', algorithm='RC4-128')
    out = io.BytesIO()
    writer.write(out)
    with pytest.raises(DocumentError, match='password-protected'):
        extract_text(out.getvalue(), 'a.pdf')


def test_pdf_report_carries_the_warnings():
    text = ''.join(p.extract_text() for p in PdfReader(io.BytesIO(render_pdf(RESULT, 'A & B <policy>'))).pages)
    for expected in ('A & B <policy>', 'Incomplete audit', 'Check these yourself', 'Not checked', 'Breach <b>notice'):
        assert expected in text


@pytest.fixture
def people(db):
    User = get_user_model()
    clients = []
    for name in ('owner', 'other'):
        client = APIClient()
        client.user = User.objects.create_user(email=f'{name}@example.com', password='pw-12345-x')
        client.force_authenticate(client.user)
        clients.append(client)
    return clients


def _run(client, **changes):
    with patch('agents.compliance_views.run_audit', return_value=RESULT):
        return client.post('/api/agents/compliance/audit/', {
            'document_text': 'SECRET FULL DOCUMENT', 'framework': 'gdpr', 'document_name': 'Policy', **changes,
        }, format='json')


def test_upload_endpoint(people):
    url = '/api/agents/compliance/extract/'
    ok = people[0].post(url, {'file': SimpleUploadedFile('p.pdf', _pdf())}, format='multipart')
    assert ok.status_code == 200 and '72 hours' in ok.data['text']
    assert people[0].post(url, {}, format='multipart').status_code == 400
    assert APIClient().post(url, {}, format='multipart').status_code == 401


def test_history_is_saved_private_and_deletable(people):
    owner, other = people
    audit_id = _run(owner).data['id']
    assert 'SECRET FULL DOCUMENT' not in str(ComplianceAudit.objects.values().get())

    base = '/api/agents/compliance/audits/'
    assert [str(a['id']) for a in owner.get(base).data['audits']] == [audit_id]
    assert other.get(base).data['audits'] == []
    detail = f'{base}{audit_id}/'
    assert owner.get(detail).data['report_markdown']
    pdf = owner.get(f'{detail}pdf/')
    assert pdf.content.startswith(b'%PDF-') and 'policy-gdpr-audit.pdf' in pdf['Content-Disposition']

    for call in (other.get(detail), other.get(f'{detail}pdf/'), other.delete(detail)):
        assert call.status_code == 404
    assert owner.delete(detail).status_code == 204
    assert owner.get(base).data['audits'] == []


def test_overlong_name_is_rejected(people):
    assert _run(people[0], document_name='x' * 256).status_code == 400


def test_ensure_admin(db, monkeypatch):
    User = get_user_model()
    User.objects.create_user(email='boss@example.com', password='someone-elses')
    monkeypatch.setenv('ADMIN_EMAIL', 'boss@example.com')
    monkeypatch.setenv('ADMIN_PASSWORD_HASH', 'plain-text')
    call_command('ensure_admin')
    assert not User.objects.get().is_superuser

    monkeypatch.setenv('ADMIN_PASSWORD_HASH', make_password('first'))
    call_command('ensure_admin')
    boss = User.objects.get()
    assert boss.is_superuser and boss.is_staff and boss.check_password('first')

    boss.set_password('changed')
    boss.save()
    call_command('ensure_admin')
    assert User.objects.get().check_password('changed')
