"""ASGI config for Horreum."""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "horreum.settings")

application = get_asgi_application()
