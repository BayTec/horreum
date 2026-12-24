from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone, translation

from .services import get_effective_timezone_name, resolve_request_language

EXEMPT_PREFIXES = (
    "/setup/",
    "/static/",
    "/health/",
    "/manifest.webmanifest",
    "/sw.js",
    "/favicon.ico",
    "/language/",
)

REQUEST_CONTEXT_EXEMPT_PREFIXES = (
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
                if path.startswith("/api/"):
                    return JsonResponse(
                        {"detail": "Initial household setup is required."},
                        status=503,
                    )
                return redirect(reverse("core:setup"))
        return self.get_response(request)


class HouseholdTimezoneMiddleware:
    """Activate the household's configured display timezone for each request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith(REQUEST_CONTEXT_EXEMPT_PREFIXES):
            return self.get_response(request)

        tz_name = get_effective_timezone_name()
        timezone.activate(ZoneInfo(tz_name))
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()


class HorreumLanguageMiddleware:
    """Activate the effective UI language (user override, household default, cookie, browser)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith(REQUEST_CONTEXT_EXEMPT_PREFIXES):
            return self.get_response(request)

        lang_code = resolve_request_language(request)
        translation.activate(lang_code)
        request.LANGUAGE_CODE = lang_code
        try:
            response = self.get_response(request)
        finally:
            translation.deactivate()

        response.headers.setdefault("Content-Language", lang_code)
        return response
