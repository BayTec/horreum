from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from .services import get_effective_timezone_name

EXEMPT_PREFIXES = (
    "/setup/",
    "/static/",
    "/health/",
    "/manifest.webmanifest",
    "/sw.js",
    "/favicon.ico",
)

TIMEZONE_EXEMPT_PREFIXES = (
    "/static/",
    "/health/",
    "/manifest.webmanifest",
    "/sw.js",
    "/favicon.ico",
)


class FirstRunSetupMiddleware:
    """Redirect all requests to first-run setup until at least one user exists."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info
        if not path.startswith(EXEMPT_PREFIXES):
            User = get_user_model()
            if not User.objects.exists():
                return redirect(reverse("core:setup"))
        return self.get_response(request)


class HouseholdTimezoneMiddleware:
    """Activate the household's configured display timezone for each request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith(TIMEZONE_EXEMPT_PREFIXES):
            return self.get_response(request)

        tz_name = get_effective_timezone_name()
        timezone.activate(ZoneInfo(tz_name))
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
