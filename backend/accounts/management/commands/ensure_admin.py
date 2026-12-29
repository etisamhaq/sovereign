"""Create the site's admin account from environment variables.

Runs at startup. ``ADMIN_PASSWORD_HASH`` is a Django password hash, so the
password itself never has to be stored on the host.
"""
import os

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import identify_hasher
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Create the admin account named in ADMIN_EMAIL, if there is none yet.'

    def handle(self, *args, **options):
        email = os.getenv('ADMIN_EMAIL', '').strip()
        password_hash = os.getenv('ADMIN_PASSWORD_HASH', '').strip()
        if not email or not password_hash:
            return
        try:
            identify_hasher(password_hash)
        except ValueError:
            self.stderr.write('ADMIN_PASSWORD_HASH is not a valid password hash. No admin was created.')
            return

        User = get_user_model()
        user = User.objects.filter(email__iexact=email).first()
        if user is not None and user.is_superuser:
            return  # already set up: never undo a later password change
        if user is None:
            user = User(email=User.objects.normalize_email(email))
        # Anyone could have signed up with this address before, so an existing
        # account gets the new password as well.
        user.password = password_hash
        user.is_active = user.is_staff = user.is_superuser = user.is_verified = True
        user.save()
        self.stdout.write('Admin account is ready.')
