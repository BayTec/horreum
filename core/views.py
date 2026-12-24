import platform

import django
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from horreum import __version__
from inventory.services import get_dashboard_summary

from .forms import (
    CurrencySettingsForm,
    HouseholdUserCreateForm,
    LoginForm,
    NotificationSettingsForm,
    SetupForm,
    TimezoneSettingsForm,
)
from .models import NotificationDispatch
from .notifications import (
    get_effective_smtp_config,
    run_expiration_notifications,
    send_test_notification,
    update_notification_settings,
)
from .services import (
    get_currency_symbol,
    get_effective_currency_code,
    get_effective_timezone_name,
    get_household_settings,
    get_timezone_offset_label,
    update_household_currency,
    update_household_timezone,
)

User = get_user_model()


def _is_htmx(request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _household_context(request, add_user_form=None, user_error=None):
    members = User.objects.all().order_by("-is_superuser", "-is_staff", "username")
    return {
        "members": members,
        "add_user_form": add_user_form if add_user_form is not None else HouseholdUserCreateForm(),
        "user_error": user_error,
        "can_manage_users": request.user.is_staff or request.user.is_superuser,
    }


def setup_view(request):
    if User.objects.exists():
        return redirect("core:dashboard" if request.user.is_authenticated else "core:login")

    if request.method == "POST":
        form = SetupForm(request.POST)
        if form.is_valid():
            user = User.objects.create_superuser(
                username=form.cleaned_data["username"],
                email=form.cleaned_data["email"],
                password=form.cleaned_data["password"],
            )
            login(request, user)
            messages.success(request, "Welcome to Horreum! Your household account is ready.")
            return redirect("core:dashboard")
    else:
        form = SetupForm()

    return render(request, "core/setup.html", {"form": form})


class HorreumLoginView(LoginView):
    template_name = "core/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


class HorreumLogoutView(LogoutView):
    http_method_names = ["post", "options"]


@login_required
def dashboard_view(request):
    summary = get_dashboard_summary()
    return render(
        request,
        "core/dashboard.html",
        {
            "active_nav": "home",
            "summary": summary,
        },
    )


@login_required
def settings_view(request):
    db_engine = connection.vendor
    effective_tz = get_effective_timezone_name()
    effective_currency = get_effective_currency_code()
    currency_symbol = get_currency_symbol(effective_currency)
    tz_offset = get_timezone_offset_label(effective_tz)
    local_now = timezone.localtime(timezone.now())
    tz_form = TimezoneSettingsForm(initial={"timezone": effective_tz}, current_tz=effective_tz)
    currency_form = CurrencySettingsForm(initial={"currency_code": effective_currency})
    household_settings = get_household_settings()
    notif_form = NotificationSettingsForm(
        initial={
            "openfoodfacts_enabled": household_settings.openfoodfacts_enabled,
            "notifications_enabled": household_settings.notifications_enabled,
            "notify_days_before": household_settings.notify_days_before,
            "notify_include_expired": household_settings.notify_include_expired,
            "notify_check_hour": household_settings.notify_check_hour,
            "notify_cooldown_days": household_settings.notify_cooldown_days,
            "ntfy_enabled": household_settings.ntfy_enabled,
            "ntfy_url": household_settings.ntfy_url,
            "ntfy_priority": household_settings.ntfy_priority,
            "webhook_enabled": household_settings.webhook_enabled,
            "webhook_url": household_settings.webhook_url,
            "email_enabled": household_settings.email_enabled,
            "email_recipients": household_settings.email_recipients,
            "smtp_host": household_settings.smtp_host,
            "smtp_port": household_settings.smtp_port,
            "smtp_username": household_settings.smtp_username,
            "smtp_use_tls": household_settings.smtp_use_tls,
            "smtp_use_ssl": household_settings.smtp_use_ssl,
            "smtp_from_email": household_settings.smtp_from_email,
        }
    )

    context = {
        "active_nav": "settings",
        "tz_form": tz_form,
        "currency_form": currency_form,
        "effective_currency": effective_currency,
        "currency_symbol": currency_symbol,
        "notif_form": notif_form,
        "household_settings": household_settings,
        "effective_smtp": get_effective_smtp_config(household_settings),
        "recent_dispatches": list(NotificationDispatch.objects.all()[:10]),
        "effective_tz": effective_tz,
        "tz_offset": tz_offset,
        "local_now": local_now,
        "instance_info": {
            "version": __version__,
            "python_version": platform.python_version(),
            "django_version": django.get_version(),
            "db_engine": "SQLite (WAL)" if db_engine == "sqlite" else db_engine.title(),
            "timezone": f"{effective_tz} ({tz_offset})",
            "currency": f"{effective_currency} ({currency_symbol})",
            "base_url": settings.HORREUM_BASE_URL or "Auto (from request)",
        },
    }
    context.update(_household_context(request))
    return render(request, "core/settings.html", context)


@login_required
@require_POST
def timezone_update_view(request):
    form = TimezoneSettingsForm(request.POST, current_tz=get_effective_timezone_name())
    if form.is_valid():
        tz_name = form.cleaned_data["timezone"]
        try:
            update_household_timezone(tz_name)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Display timezone set to {tz_name}.")
        return redirect("core:settings")

    for field_errors in form.errors.values():
        for error in field_errors:
            messages.error(request, error)
    return redirect("core:settings")


@login_required
@require_POST
def currency_update_view(request):
    form = CurrencySettingsForm(request.POST)
    if form.is_valid():
        currency_code = form.cleaned_data["currency_code"]
        try:
            update_household_currency(currency_code)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Display currency set to {currency_code}.")
        return redirect("core:settings")

    for field_errors in form.errors.values():
        for error in field_errors:
            messages.error(request, error)
    return redirect("core:settings")


@login_required
@require_POST
def notifications_update_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse("Forbidden", status=403)

    form = NotificationSettingsForm(request.POST)
    if not form.is_valid():
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)
        return redirect("core:settings")

    try:
        update_notification_settings(form.cleaned_data)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Saved barcode lookup and notification settings.")
    return redirect("core:settings")


@login_required
@require_POST
def notifications_test_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse("Forbidden", status=403)

    channel = request.POST.get("channel", "").strip().lower()
    try:
        dispatch = send_test_notification(channel)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("core:settings")

    if dispatch.status == NotificationDispatch.Status.SENT:
        messages.success(request, f"Sent test notification via {dispatch.get_channel_display()}.")
    else:
        messages.error(
            request,
            f"Test notification via {dispatch.get_channel_display()} failed: {dispatch.error_message}",
        )
    return redirect("core:settings")


@login_required
@require_POST
def notifications_run_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse("Forbidden", status=403)

    outcome = run_expiration_notifications(force=True)
    if outcome["skipped"]:
        if outcome["reason"] == "no_channels":
            messages.warning(request, "Enable at least one notification channel first.")
        else:
            messages.info(request, f"Expiration check skipped ({outcome['reason']}).")
        return redirect("core:settings")

    sent = sum(1 for r in outcome["results"] if r["status"] == "sent")
    failed = sum(1 for r in outcome["results"] if r["status"] == "failed")
    skipped = sum(1 for r in outcome["results"] if r["status"] == "skipped")

    if sent and not failed:
        messages.success(request, f"Expiration check sent via {sent} channel(s).")
    elif failed:
        messages.warning(
            request,
            f"Expiration check finished: {sent} sent, {failed} failed. Check the log below.",
        )
    elif skipped:
        messages.info(request, "No expiring or expired stock lots found to notify.")
    return redirect("core:settings")


@login_required
@require_POST
def user_add_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse("Forbidden", status=403)

    form = HouseholdUserCreateForm(request.POST)
    if form.is_valid():
        user = User.objects.create_user(
            username=form.cleaned_data["username"],
            password=form.cleaned_data["password"],
        )
        if form.cleaned_data["is_staff"]:
            user.is_staff = True
            user.save(update_fields=["is_staff"])

        if _is_htmx(request):
            return render(
                request,
                "core/partials/user_list.html",
                _household_context(request),
            )
        messages.success(request, f"Added household member '{user.username}'.")
        return redirect("core:settings")

    if _is_htmx(request):
        return render(
            request,
            "core/partials/user_list.html",
            _household_context(request, add_user_form=form),
            status=422,
        )
    for field_errors in form.errors.values():
        for error in field_errors:
            messages.error(request, error)
    return redirect("core:settings")


@login_required
@require_POST
def user_delete_view(request, user_id: int):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse("Forbidden", status=403)

    target = get_object_or_404(User, pk=user_id)
    error = None

    if target.pk == request.user.pk:
        error = "You cannot remove your own account while signed in."
    elif target.is_superuser and User.objects.filter(is_superuser=True).count() <= 1:
        error = "Cannot remove the last remaining superuser."

    if error:
        if _is_htmx(request):
            return render(
                request,
                "core/partials/user_list.html",
                _household_context(request, user_error=error),
                status=400,
            )
        messages.error(request, error)
        return redirect("core:settings")

    username = target.username
    target.delete()

    if _is_htmx(request):
        return render(
            request,
            "core/partials/user_list.html",
            _household_context(request),
        )
    messages.success(request, f"Removed household member '{username}'.")
    return redirect("core:settings")


@require_GET
def health_view(request):
    connection.ensure_connection()
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return JsonResponse({"status": "ok"})


@require_GET
def manifest_view(request):
    manifest = {
        "name": "Horreum",
        "short_name": "Horreum",
        "description": "Self-hosted home inventory manager with QR shelf labels and expiry tracking.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait-primary",
        "background_color": "#f6f7f5",
        "theme_color": "#1f5f4a",
        "icons": [
            {
                "src": static("icons/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": static("icons/icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": static("icons/icon.svg"),
                "sizes": "any",
                "type": "image/svg+xml",
            },
        ],
    }
    return JsonResponse(manifest, content_type="application/manifest+json")


@require_GET
def service_worker_view(request):
    response = render(request, "pwa/sw.js", content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response
