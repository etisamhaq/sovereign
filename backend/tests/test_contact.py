"""Tests for the contact form."""
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from accounts.models import ContactMessage

pytestmark = pytest.mark.django_db

DATA = {'name': 'Sam', 'email': 'sam@example.com', 'subject': 'Hello', 'message': 'I have a question about audits.'}


def _send(**changes):
    return APIClient().post('/api/contact/', {**DATA, **changes}, format='json')


def test_message_is_saved_without_an_inbox(settings, mailoutbox):
    settings.CONTACT_FORM_EMAIL = ''
    assert _send().status_code == 200
    saved = ContactMessage.objects.get()
    assert (saved.name, saved.email, saved.subject, saved.message) == tuple(DATA.values())
    assert mailoutbox == []


def test_copy_is_emailed_when_an_inbox_is_set(settings, mailoutbox):
    settings.CONTACT_FORM_EMAIL = 'inbox@example.com'
    _send()
    assert mailoutbox[0].to == ['inbox@example.com']


def test_message_survives_a_mail_failure(settings):
    settings.CONTACT_FORM_EMAIL = 'inbox@example.com'
    with patch('api.views.send_mail', side_effect=OSError('no mail server')):
        assert _send().status_code == 200
    assert ContactMessage.objects.count() == 1


@pytest.mark.parametrize('changes', [{'email': 'nope'}, {'message': 'short'}, {'message': 'x' * 5001}, {'name': ''}])
def test_invalid_messages_are_rejected(changes):
    assert _send(**changes).status_code == 400
    assert ContactMessage.objects.count() == 0
