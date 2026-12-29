"""REST API for the Sovereign compliance-audit capability.

Endpoints, mounted under ``/api/agents/compliance/``:

- ``GET  frameworks/`` — list the available regulatory frameworks.
- ``POST audit/``      — audit a document and return structured findings + a
  Markdown risk report. The ``provider`` field is the demo centerpiece: send
  ``"amd"`` to prefer your own AMD Instinct GPUs, or ``"groq"`` for the fast
  managed path. If the choice is unavailable, the default order takes over.
- ``POST extract/``     — read the text out of a PDF, Word or text file.
- ``GET  audits/``      — the user's saved audits, newest first.
- ``GET|DELETE audits/<id>/`` and ``GET audits/<id>/pdf/`` — one saved audit.
"""

from __future__ import annotations

import logging

from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.text import slugify
from rest_framework import permissions, serializers, status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .compliance import list_frameworks, render_report, run_audit
from .documents import MAX_FILE_BYTES, DocumentError, extract_text
from .llm import LLMError
from .models import ComplianceAudit
from .report_pdf import render_pdf

logger = logging.getLogger(__name__)

# Providers a client is allowed to request. Empty string = configured default
# chain (amd -> groq -> cloudflare -> openrouter-free).
ALLOWED_PROVIDERS = {'', 'amd', 'groq', 'cloudflare', 'openrouter', 'openrouter-free', 'openai', 'anthropic', 'ollama'}

MAX_DOCUMENT_CHARS = 100_000


class ComplianceFrameworksView(APIView):
    """List the regulatory frameworks available for an audit."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({'frameworks': list_frameworks()})


class _AuditRequestSerializer(serializers.Serializer):
    document_text = serializers.CharField(trim_whitespace=False, max_length=MAX_DOCUMENT_CHARS)
    framework = serializers.CharField(required=False, default='gdpr')
    provider = serializers.CharField(required=False, allow_blank=True, default='')
    document_name = serializers.CharField(required=False, allow_blank=True, default='Document', max_length=255)

    def validate_document_text(self, value):
        if not value.strip():
            raise serializers.ValidationError('Document text must not be empty.')
        return value

    def validate_provider(self, value):
        value = (value or '').strip().lower()
        if value not in ALLOWED_PROVIDERS:
            raise serializers.ValidationError(
                f'Unsupported provider. Choose one of: {sorted(p for p in ALLOWED_PROVIDERS if p)}.'
            )
        return value

    def validate_framework(self, value):
        return (value or 'gdpr').strip().lower()


class ComplianceAuditView(APIView):
    """Audit a document against a framework; return findings + Markdown report."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = _AuditRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            audit = run_audit(
                document_text=data['document_text'],
                framework=data['framework'],
                provider=data['provider'] or None,
            )
        except ValueError as exc:
            # Unknown framework / empty document.
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except LLMError as exc:
            logger.warning('Compliance audit LLM failure: %s', exc)
            return Response(
                {'detail': f'The audit model was unavailable: {exc}'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        document_name = data['document_name'] or 'Document'
        try:
            saved = ComplianceAudit.objects.create(
                user=request.user,
                document_name=document_name,
                framework=audit['framework'],
                risk_score=audit['summary']['risk_score'],
                risk_level=audit['summary']['risk_level'],
                issues=audit['summary']['issues'],
                result=audit,
            )
        except DatabaseError:
            # The audit already ran, so still show it.
            logger.exception('Could not save a compliance audit')
            saved = ComplianceAudit(id=None, document_name=document_name, result=audit)
        return Response(_audit_body(saved))


def _audit_body(saved: ComplianceAudit) -> dict:
    return {
        **saved.result,
        'id': str(saved.id) if saved.id else None,
        'created_at': saved.created_at,
        'document_name': saved.document_name,
        'report_markdown': render_report(saved.result, document_name=saved.document_name),
    }


class ComplianceExtractView(APIView):
    """Return the text of an uploaded document. The file is not stored."""

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser]

    def post(self, request):
        upload = request.FILES.get('file')
        if upload is None:
            return Response({'detail': 'Choose a file to upload.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            # One byte over the limit is enough for extract_text to refuse it.
            text = extract_text(upload.read(MAX_FILE_BYTES + 1), upload.name)
        except DocumentError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'name': upload.name, 'text': text})


class ComplianceAuditListView(APIView):
    """The signed-in user's saved audits, newest first."""

    permission_classes = [permissions.IsAuthenticated]
    MAX_LISTED = 100

    def get(self, request):
        fields = ('id', 'document_name', 'framework', 'risk_score', 'risk_level', 'issues', 'created_at')
        audits = ComplianceAudit.objects.filter(user=request.user).values(*fields)[:self.MAX_LISTED]
        return Response({'audits': list(audits)})


class ComplianceAuditDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, audit_id):
        return Response(_audit_body(get_object_or_404(ComplianceAudit, id=audit_id, user=request.user)))

    def delete(self, request, audit_id):
        get_object_or_404(ComplianceAudit, id=audit_id, user=request.user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ComplianceAuditPdfView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, audit_id):
        audit = get_object_or_404(ComplianceAudit, id=audit_id, user=request.user)
        pdf = render_pdf(audit.result, audit.document_name, audit.created_at.strftime('%d %B %Y'))
        name = slugify(audit.document_name) or 'document'
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{name}-{audit.framework}-audit.pdf"'
        return response
