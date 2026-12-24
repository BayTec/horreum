import json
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
from django.utils import timezone, translation
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.http import require_GET, require_POST

from horreum import __version__
from inventory.services import get_dashboard_summary

from .ai_services import (
    add_missing_ingredients_to_shopping,
    build_pantry_context,
    delete_saved_recipe,
    get_effective_ai_config,
    save_recipe,
    suggest_meals,
    test_ai_connection,
    update_ai_settings,
)
from .api_tokens import create_api_token, revoke_api_token
from .forms import (
    AiSettingsForm,
    ApiTokenCreateForm,
    CurrencySettingsForm,
    HouseholdLanguageForm,
    HouseholdUserCreateForm,
    LoginForm,
    MealSuggestionForm,
    NotificationSettingsForm,
    SetupForm,
    TimezoneSettingsForm,
    UserLanguageForm,
)
from .models import ApiToken, NotificationDispatch, SavedRecipe
from .notifications import (
    get_effective_smtp_config,
    run_expiration_notifications,
    send_test_notification,
    update_notification_settings,
)
from .services import (
    get_currency_symbol,
    get_effective_currency_code,
    get_effective_household_language_code,
    get_effective_timezone_name,
    get_household_settings,
    get_language_label,
    get_supported_languages,
    get_timezone_offset_label,
    get_user_language_code,
    is_valid_language,
    normalize_language_code,
    update_household_currency,
    update_household_language,
    update_household_timezone,
    update_user_language,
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

    active_lang = translation.get_language() or settings.LANGUAGE_CODE
    if request.method == "POST":
        form = SetupForm(request.POST)
        if form.is_valid():
            chosen_lang = form.cleaned_data.get("language") or ""
            if chosen_lang:
                update_household_language(chosen_lang)
                translation.activate(chosen_lang)
            user = User.objects.create_superuser(
                username=form.cleaned_data["username"],
                email=form.cleaned_data["email"],
                password=form.cleaned_data["password"],
            )
            login(request, user)
            messages.success(request, _("Welcome to Horreum! Your household account is ready."))
            return redirect("core:dashboard")
    else:
        form = SetupForm(initial={"language": normalize_language_code(active_lang) or "en"})

    return render(request, "core/setup.html", {"form": form})


class HorreumLoginView(LoginView):
    template_name = "core/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


class HorreumLogoutView(LogoutView):
    http_method_names = ["post", "options"]


@require_POST
def set_language_cookie_view(request):
    raw_lang = request.POST.get("language", "").strip()
    next_url = request.POST.get("next", "").strip()
    fallback = "core:dashboard" if request.user.is_authenticated else "core:login"

    if next_url and url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        response = redirect(next_url)
    else:
        response = redirect(fallback)

    if is_valid_language(raw_lang):
        lang_code = normalize_language_code(raw_lang)
        cookie_name = getattr(settings, "LANGUAGE_COOKIE_NAME", "horreum_lang")
        response.set_cookie(
            cookie_name,
            lang_code,
            max_age=365 * 24 * 60 * 60,
            samesite="Lax",
        )
    return response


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

    household_language = get_effective_household_language_code()
    household_language_label = get_language_label(household_language)
    user_language = get_user_language_code(request.user)
    effective_language = normalize_language_code(translation.get_language()) or household_language
    effective_language_label = get_language_label(effective_language)
    household_language_form = HouseholdLanguageForm(initial={"language": household_language})
    user_language_form = UserLanguageForm(
        initial={"language": user_language},
        household_language_label=household_language_label,
    )

    household_settings = get_household_settings()
    can_manage_users = request.user.is_staff or request.user.is_superuser
    api_tokens = (
        ApiToken.objects.select_related("user").all()
        if can_manage_users
        else ApiToken.objects.select_related("user").filter(user=request.user)
    )
    new_api_token = request.session.pop("new_api_token", None)
    base_url_origin = (settings.HORREUM_BASE_URL or request.build_absolute_uri("/").rstrip("/")).rstrip("/")
    api_base_url = f"{base_url_origin}/api/v1"

    ai_form = AiSettingsForm(
        initial={
            "ai_provider": household_settings.ai_provider,
            "ai_base_url": household_settings.ai_base_url,
            "ai_model": household_settings.ai_model,
            "ai_dietary_notes": household_settings.ai_dietary_notes,
        }
    )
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
        "household_language": household_language,
        "household_language_label": household_language_label,
        "user_language": user_language,
        "effective_language": effective_language,
        "effective_language_label": effective_language_label,
        "household_language_form": household_language_form,
        "user_language_form": user_language_form,
        "supported_languages": get_supported_languages(),
        "notif_form": notif_form,
        "household_settings": household_settings,
        "effective_smtp": get_effective_smtp_config(household_settings),
        "recent_dispatches": list(NotificationDispatch.objects.all()[:10]),
        "api_tokens": api_tokens,
        "api_token_form": ApiTokenCreateForm(),
        "new_api_token": new_api_token,
        "api_base_url": api_base_url,
        "ai_form": ai_form,
        "effective_ai": get_effective_ai_config(household_settings),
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
            "language": f"{effective_language_label} ({effective_language})",
            "base_url": settings.HORREUM_BASE_URL or _("Auto (from request)"),
        },
    }
    context.update(_household_context(request))
    return render(request, "core/settings.html", context)


@login_required
@require_POST
def user_language_update_view(request):
    household_language = get_effective_household_language_code()
    household_language_label = get_language_label(household_language)
    form = UserLanguageForm(request.POST, household_language_label=household_language_label)
    if form.is_valid():
        lang_code = form.cleaned_data["language"]
        try:
            update_user_language(request.user, lang_code)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            effective = lang_code or household_language
            translation.activate(effective)
            if lang_code:
                messages.success(
                    request,
                    _("Your language is set to %(language)s.")
                    % {"language": get_language_label(lang_code)},
                )
            else:
                messages.success(
                    request,
                    _("Your language now follows the household default (%(language)s).")
                    % {"language": household_language_label},
                )
        return redirect("core:settings")

    for field_errors in form.errors.values():
        for error in field_errors:
            messages.error(request, error)
    return redirect("core:settings")


@login_required
@require_POST
def household_language_update_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

    form = HouseholdLanguageForm(request.POST)
    if form.is_valid():
        lang_code = form.cleaned_data["language"]
        try:
            update_household_language(lang_code)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            if not get_user_language_code(request.user):
                translation.activate(lang_code)
            messages.success(
                request,
                _("Household default language set to %(language)s.")
                % {"language": get_language_label(lang_code)},
            )
        return redirect("core:settings")

    for field_errors in form.errors.values():
        for error in field_errors:
            messages.error(request, error)
    return redirect("core:settings")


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
            messages.success(
                request,
                _("Display timezone set to %(timezone)s.") % {"timezone": tz_name},
            )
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
            messages.success(
                request,
                _("Display currency set to %(currency)s.") % {"currency": currency_code},
            )
        return redirect("core:settings")

    for field_errors in form.errors.values():
        for error in field_errors:
            messages.error(request, error)
    return redirect("core:settings")


@login_required
@require_POST
def notifications_update_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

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
        messages.success(request, _("Saved barcode lookup and notification settings."))
    return redirect("core:settings")


@login_required
@require_POST
def notifications_test_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

    channel = request.POST.get("channel", "").strip().lower()
    try:
        dispatch = send_test_notification(channel)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("core:settings")

    if dispatch.status == NotificationDispatch.Status.SENT:
        messages.success(
            request,
            _("Sent test notification via %(channel)s.") % {"channel": dispatch.get_channel_display()},
        )
    else:
        messages.error(
            request,
            _("Test notification via %(channel)s failed: %(error)s")
            % {"channel": dispatch.get_channel_display(), "error": dispatch.error_message},
        )
    return redirect("core:settings")


@login_required
@require_POST
def notifications_run_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

    outcome = run_expiration_notifications(force=True)
    if outcome["skipped"]:
        if outcome["reason"] == "no_channels":
            messages.warning(request, _("Enable at least one notification channel first."))
        else:
            messages.info(
                request,
                _("Expiration check skipped (%(reason)s).") % {"reason": outcome["reason"]},
            )
        return redirect("core:settings")

    sent = sum(1 for r in outcome["results"] if r["status"] == "sent")
    failed = sum(1 for r in outcome["results"] if r["status"] == "failed")
    skipped = sum(1 for r in outcome["results"] if r["status"] == "skipped")

    if sent and not failed:
        messages.success(
            request,
            ngettext(
                "Expiration check sent via %(count)d channel.",
                "Expiration check sent via %(count)d channels.",
                sent,
            )
            % {"count": sent},
        )
    elif failed:
        messages.warning(
            request,
            _("Expiration check finished: %(sent)d sent, %(failed)d failed. Check the log below.")
            % {"sent": sent, "failed": failed},
        )
    elif skipped:
        messages.info(request, _("No expiring or expired stock lots found to notify."))
    return redirect("core:settings")


@login_required
@require_POST
def api_token_create_view(request):
    form = ApiTokenCreateForm(request.POST)
    if not form.is_valid():
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)
        return redirect("core:settings")

    try:
        token, raw_token = create_api_token(
            user=request.user,
            name=form.cleaned_data["name"],
            scope=form.cleaned_data["scope"],
            expires_in_days=form.cleaned_data["expires_in_days"],
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("core:settings")

    request.session["new_api_token"] = {
        "name": token.name,
        "value": raw_token,
        "scope": token.get_scope_display(),
    }
    messages.success(
        request,
        _("Created API token '%(name)s'. Copy it now — it will not be shown again.") % {"name": token.name},
    )
    return redirect("core:settings")


@login_required
@require_POST
def api_token_revoke_view(request, token_id: int):
    token = get_object_or_404(ApiToken, pk=token_id)
    can_manage = request.user.is_staff or request.user.is_superuser
    if token.user_id != request.user.pk and not can_manage:
        return HttpResponse(_("Forbidden"), status=403)
    name = token.name
    revoke_api_token(token=token)
    messages.success(request, _("Revoked API token '%(name)s'.") % {"name": name})
    return redirect("core:settings")


@login_required
@require_POST
def ai_settings_update_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

    form = AiSettingsForm(request.POST)
    if not form.is_valid():
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)
        return redirect("core:settings")

    try:
        update_ai_settings(form.cleaned_data)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Saved AI meal suggestion settings."))
    return redirect("core:settings")


@login_required
@require_POST
def ai_settings_test_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

    try:
        res = test_ai_connection()
    except ValueError as exc:
        messages.error(request, _("AI connection test failed: %(error)s") % {"error": str(exc)})
    else:
        messages.success(
            request,
            _("AI connection succeeded (%(model)s): %(reply)s")
            % {"model": res["model"], "reply": res["reply"] or "OK"},
        )
    return redirect("core:settings")


def _meals_page_context(*, form=None, results=None, error=None, expiring_days=7):
    cfg = get_household_settings()
    pantry = build_pantry_context(expiring_days=expiring_days)
    if form is None:
        form = MealSuggestionForm(
            initial={
                "dietary_preferences": cfg.ai_dietary_notes,
                "expiring_days": expiring_days,
            }
        )
    return {
        "active_nav": "meals",
        "form": form,
        "pantry": pantry,
        "effective_ai": get_effective_ai_config(cfg),
        "results": results,
        "suggestion_error": error,
        "saved_recipes": list(SavedRecipe.objects.all()),
    }


def _enrich_recipes_with_json(results: dict | None) -> dict | None:
    if not results:
        return results
    for recipe in results.get("recipes", []):
        recipe["payload_json"] = json.dumps(
            {
                "title": recipe["title"],
                "description": recipe["description"],
                "meal_type": recipe["meal_type"],
                "prep_minutes": recipe["prep_minutes"],
                "servings": recipe["servings"],
                "ingredients_have": recipe["ingredients_have"],
                "ingredients_missing": recipe["ingredients_missing"],
                "expiring_used": recipe["expiring_used"],
                "steps": recipe["steps"],
            },
            ensure_ascii=False,
        )
        recipe["missing_json"] = json.dumps(recipe["ingredients_missing"], ensure_ascii=False)
    return results


@login_required
def meals_view(request):
    return render(request, "core/meals.html", _meals_page_context())


@login_required
@require_POST
def meals_suggest_view(request):
    form = MealSuggestionForm(request.POST)
    results = None
    error = None
    expiring_days = 7

    if form.is_valid():
        cd = form.cleaned_data
        expiring_days = cd["expiring_days"]
        try:
            results = suggest_meals(
                meal_type=cd["meal_type"],
                max_prep_minutes=cd["max_prep_minutes"],
                servings=cd["servings"],
                dietary_preferences=cd["dietary_preferences"],
                focus_expiring=cd["focus_expiring"],
                include_missing_ingredients=cd["include_missing_ingredients"],
                count=cd["count"],
                custom_prompt=cd["custom_prompt"],
                expiring_days=expiring_days,
                mode=cd["mode"],
            )
            results = _enrich_recipes_with_json(results)
        except ValueError as exc:
            error = str(exc)
    else:
        error = _("Please check your meal suggestion options and try again.")

    if _is_htmx(request):
        return render(
            request,
            "core/partials/meal_results.html",
            {
                "results": results,
                "suggestion_error": error,
            },
        )
    return render(
        request,
        "core/meals.html",
        _meals_page_context(form=form, results=results, error=error, expiring_days=expiring_days),
    )


@login_required
@require_POST
def meals_add_missing_view(request):
    recipe_title = request.POST.get("recipe_title", "").strip()
    ingredients_json = request.POST.get("ingredients_json", "").strip()
    single_name = request.POST.get("name", "").strip()
    ingredients: list[dict] = []

    if ingredients_json:
        try:
            parsed = json.loads(ingredients_json)
            if isinstance(parsed, list):
                ingredients = parsed
        except json.JSONDecodeError:
            ingredients = []
    elif single_name:
        ingredients = [
            {
                "name": single_name,
                "quantity": request.POST.get("quantity", "1").strip() or "1",
                "unit": request.POST.get("unit", "").strip(),
            }
        ]

    try:
        added = add_missing_ingredients_to_shopping(
            ingredients=ingredients,
            recipe_title=recipe_title,
            user=request.user,
        )
    except ValueError as exc:
        msg = str(exc)
        if _is_htmx(request):
            return render(
                request,
                "partials/toast_oob.html",
                {"toast_message": msg, "toast_level": "error"},
                status=400,
            )
        messages.error(request, msg)
        return redirect("core:meals")

    if len(added) == 1:
        msg = _("Added '%(name)s' to the shopping list.") % {"name": added[0].display_name}
    else:
        msg = ngettext(
            "Added %(count)d missing ingredient to the shopping list.",
            "Added %(count)d missing ingredients to the shopping list.",
            len(added),
        ) % {"count": len(added)}

    if _is_htmx(request):
        return render(
            request,
            "partials/toast_oob.html",
            {"toast_message": msg, "toast_level": "success"},
        )
    messages.success(request, msg)
    return redirect("core:meals")


@login_required
@require_POST
def saved_recipe_add_view(request):
    raw = request.POST.get("recipe_json", "").strip()
    source_label = request.POST.get("source_label", "").strip()
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(_("Invalid recipe payload."))
        recipe = save_recipe(recipe_data=data, source_label=source_label, user=request.user)
    except (json.JSONDecodeError, ValueError) as exc:
        msg = str(exc)
        if _is_htmx(request):
            return render(
                request,
                "partials/toast_oob.html",
                {"toast_message": msg, "toast_level": "error"},
                status=400,
            )
        messages.error(request, msg)
        return redirect("core:meals")

    msg = _("Saved recipe '%(title)s'.") % {"title": recipe.title}
    if _is_htmx(request):
        html_panel = render(
            request,
            "core/partials/saved_recipes.html",
            {"saved_recipes": list(SavedRecipe.objects.all())},
        ).content.decode("utf-8")
        html_toast = render(
            request,
            "partials/toast_oob.html",
            {"toast_message": msg, "toast_level": "success"},
        ).content.decode("utf-8")
        return HttpResponse(html_panel + html_toast)

    messages.success(request, msg)
    return redirect("core:meals")


@login_required
@require_POST
def saved_recipe_delete_view(request, recipe_id: int):
    recipe = get_object_or_404(SavedRecipe, pk=recipe_id)
    title = recipe.title
    delete_saved_recipe(recipe=recipe)
    msg = _("Removed saved recipe '%(title)s'.") % {"title": title}
    if _is_htmx(request):
        html_panel = render(
            request,
            "core/partials/saved_recipes.html",
            {"saved_recipes": list(SavedRecipe.objects.all())},
        ).content.decode("utf-8")
        html_toast = render(
            request,
            "partials/toast_oob.html",
            {"toast_message": msg, "toast_level": "info"},
        ).content.decode("utf-8")
        return HttpResponse(html_panel + html_toast)

    messages.success(request, msg)
    return redirect("core:meals")


@login_required
@require_POST
def user_add_view(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponse(_("Forbidden"), status=403)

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
        messages.success(
            request,
            _("Added household member '%(username)s'.") % {"username": user.username},
        )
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
        return HttpResponse(_("Forbidden"), status=403)

    target = get_object_or_404(User, pk=user_id)
    error = None

    if target.pk == request.user.pk:
        error = _("You cannot remove your own account while signed in.")
    elif target.is_superuser and User.objects.filter(is_superuser=True).count() <= 1:
        error = _("Cannot remove the last remaining superuser.")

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
    messages.success(
        request,
        _("Removed household member '%(username)s'.") % {"username": username},
    )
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
