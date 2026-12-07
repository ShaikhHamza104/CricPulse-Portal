import os
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db.models import Q


class Command(BaseCommand):
    help = "Non-interactively creates or updates the administrator superuser for production and staging."

    def handle(self, *args, **options):
        User = get_user_model()
        username = os.environ.get("DJANGO_SUPERUSER_USERNAME", "cricpulse@admin.com").strip()
        email = os.environ.get("DJANGO_SUPERUSER_EMAIL", "kmohdhamza10@gmail.com").strip()
        env_password = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "").strip()

        if not env_password and not settings.DEBUG:
            self.stdout.write(
                self.style.WARNING(
                    "DJANGO_SUPERUSER_PASSWORD must be set when DEBUG is False; skipping superuser provisioning."
                )
            )
            return

        password = env_password or "root@123"
        if not username or not password:
            self.stdout.write(
                self.style.WARNING("Missing superuser credentials in environment; skipping.")
            )
            return

        user = User.objects.filter(Q(username__iexact=username) | Q(email__iexact=email)).first()

        if user:
            user.username = username
            user.email = email
            if env_password:
                user.set_password(env_password)
            user.is_staff = True
            user.is_superuser = True
            user.is_active = True
            user.save()
            self.stdout.write(self.style.SUCCESS(f"Superuser '{username}' successfully verified."))
        else:
            User.objects.create_superuser(
                username=username,
                email=email,
                password=password,
            )
            self.stdout.write(self.style.SUCCESS(f"Superuser '{username}' successfully created."))
