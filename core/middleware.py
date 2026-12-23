from django.contrib.auth import get_user_model
from django.shortcuts import redirect
from django.urls import reverse

EXEMPT_PREFIXES = (
    "/setup/",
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
