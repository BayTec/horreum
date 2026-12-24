import hashlib
import hmac
import html
import json
import re
import urllib.error
import urllib.request
from datetime import date, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.validators import validate_email
from django.utils import timezone, translation
from django.utils.formats import date_format
from django.utils.translation import gettext as _, ngettext

from inventory.models import StockLot
from inventory.services import format_quantity

from .models import HouseholdSettings, NotificationDispatch, NotifiedLotState
from .services import (
    format_localized_quantity,
    get_effective_household_language_code,
    get_effective_timezone_name,
    get_household_settings,
)

RECIPIENT_SPLIT_RE = re.compile(r"[,;\s]+")


def validate_http_url(url: str) -> str:
    """Validate an http:// or https:// URL allowing LAN and Docker hostnames."""
    clean = (url or "").strip()
    if not clean:
        raise ValueError(_("URL is required."))
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError(_("Enter a valid http:// or https:// URL."))
    return clean


def parse_email_recipients(raw: str) -> list[str]:
    """Split comma/semicolon/newline-separated recipient addresses and validate each."""
    items = [part.strip() for part in RECIPIENT_SPLIT_RE.split((raw or "").strip()) if part.strip()]
    seen: set[str] = set()
    valid: list[str] = []
    for addr in items:
        try:
            validate_email(addr)
        except ValidationError as exc:
            raise ValueError(_("Invalid email address: '%(address)s'.") % {"address": addr}) from exc
        lower = addr.lower()
        if lower not in seen:
            seen.add(lower)
            valid.append(addr)
    return valid


def get_effective_smtp_config(cfg: HouseholdSettings) -> dict:
    """Resolve SMTP settings from HouseholdSettings with Django/env fallbacks."""
    host = (cfg.smtp_host or "").strip() or (getattr(settings, "EMAIL_HOST", "") or "").strip()
    if (cfg.smtp_host or "").strip():
        port = cfg.smtp_port or 587
        username = (cfg.smtp_username or "").strip()
        password = cfg.smtp_password or ""
        use_tls = bool(cfg.smtp_use_tls)
        use_ssl = bool(cfg.smtp_use_ssl)
    else:
        port = int(getattr(settings, "EMAIL_PORT", 587) or 587)
        username = (getattr(settings, "EMAIL_HOST_USER", "") or "").strip()
        password = getattr(settings, "EMAIL_HOST_PASSWORD", "") or ""
        use_tls = bool(getattr(settings, "EMAIL_USE_TLS", True))
        use_ssl = bool(getattr(settings, "EMAIL_USE_SSL", False))

    from_email = (
        (cfg.smtp_from_email or "").strip()
        or (getattr(settings, "DEFAULT_FROM_EMAIL", "") or "").strip()
        or "horreum@localhost"
    )
    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "use_tls": use_tls,
        "use_ssl": use_ssl,
        "from_email": from_email,
        "source": "settings" if (cfg.smtp_host or "").strip() else ("env" if host else "none"),
    }


def update_notification_settings(cleaned_data: dict) -> HouseholdSettings:
    """Validate and save OpenFoodFacts + expiration notification settings."""
    cfg = get_household_settings()

    openfoodfacts_enabled = bool(cleaned_data.get("openfoodfacts_enabled", True))
    notifications_enabled = bool(cleaned_data.get("notifications_enabled", False))
    notify_days_before = int(cleaned_data.get("notify_days_before", 7))
    notify_include_expired = bool(cleaned_data.get("notify_include_expired", True))
    notify_check_hour = int(cleaned_data.get("notify_check_hour", 8))
    notify_cooldown_days = int(cleaned_data.get("notify_cooldown_days", 3))

    if not (0 <= notify_days_before <= 365):
        raise ValueError(_("Lead time must be between 0 and 365 days."))
    if not (0 <= notify_check_hour <= 23):
        raise ValueError(_("Daily check hour must be between 0 and 23."))
    if not (1 <= notify_cooldown_days <= 30):
        raise ValueError(_("Reminder cooldown must be between 1 and 30 days."))

    ntfy_enabled = bool(cleaned_data.get("ntfy_enabled", False))
    ntfy_url = (cleaned_data.get("ntfy_url") or "").strip()
    ntfy_priority = (cleaned_data.get("ntfy_priority") or HouseholdSettings.NtfyPriority.DEFAULT).strip()
    if ntfy_url:
        ntfy_url = validate_http_url(ntfy_url)
    if ntfy_enabled and not ntfy_url:
        raise ValueError(_("Enter an ntfy topic URL before enabling ntfy alerts."))

    valid_priorities = {val for val, _ in HouseholdSettings.NtfyPriority.choices}
    if ntfy_priority not in valid_priorities:
        ntfy_priority = HouseholdSettings.NtfyPriority.DEFAULT

    ntfy_token = cfg.ntfy_token
    if cleaned_data.get("clear_ntfy_token"):
        ntfy_token = ""
    elif (cleaned_data.get("ntfy_token") or "").strip():
        ntfy_token = cleaned_data["ntfy_token"].strip()

    webhook_enabled = bool(cleaned_data.get("webhook_enabled", False))
    webhook_url = (cleaned_data.get("webhook_url") or "").strip()
    if webhook_url:
        webhook_url = validate_http_url(webhook_url)
    if webhook_enabled and not webhook_url:
        raise ValueError(_("Enter a webhook URL before enabling webhook alerts."))

    webhook_secret = cfg.webhook_secret
    if cleaned_data.get("clear_webhook_secret"):
        webhook_secret = ""
    elif (cleaned_data.get("webhook_secret") or "").strip():
        webhook_secret = cleaned_data["webhook_secret"].strip()

    email_enabled = bool(cleaned_data.get("email_enabled", False))
    recipients_raw = (cleaned_data.get("email_recipients") or "").strip()
    recipients = parse_email_recipients(recipients_raw) if recipients_raw else []
    smtp_host = (cleaned_data.get("smtp_host") or "").strip()
    smtp_port = int(cleaned_data.get("smtp_port") or 587)
    smtp_username = (cleaned_data.get("smtp_username") or "").strip()
    smtp_use_tls = bool(cleaned_data.get("smtp_use_tls", True))
    smtp_use_ssl = bool(cleaned_data.get("smtp_use_ssl", False))
    smtp_from_email = (cleaned_data.get("smtp_from_email") or "").strip()

    if smtp_use_tls and smtp_use_ssl:
        raise ValueError(_("Enable either STARTTLS or SSL/TLS for SMTP, not both."))
    if not (1 <= smtp_port <= 65535):
        raise ValueError(_("SMTP port must be between 1 and 65535."))
    if smtp_from_email:
        try:
            validate_email(smtp_from_email)
        except ValidationError as exc:
            raise ValueError(_("Invalid sender email address: '%(address)s'.") % {"address": smtp_from_email}) from exc

    smtp_password = cfg.smtp_password
    if cleaned_data.get("clear_smtp_password"):
        smtp_password = ""
    elif cleaned_data.get("smtp_password"):
        smtp_password = cleaned_data["smtp_password"]

    effective_host = smtp_host or (getattr(settings, "EMAIL_HOST", "") or "").strip()
    if email_enabled:
        if not recipients:
            raise ValueError(_("Add at least one recipient email address before enabling email alerts."))
        if not effective_host:
            raise ValueError(_("Configure an SMTP host (here or via EMAIL_HOST) before enabling email alerts."))

    cfg.openfoodfacts_enabled = openfoodfacts_enabled
    cfg.notifications_enabled = notifications_enabled
    cfg.notify_days_before = notify_days_before
    cfg.notify_include_expired = notify_include_expired
    cfg.notify_check_hour = notify_check_hour
    cfg.notify_cooldown_days = notify_cooldown_days

    cfg.ntfy_enabled = ntfy_enabled
    cfg.ntfy_url = ntfy_url
    cfg.ntfy_token = ntfy_token
    cfg.ntfy_priority = ntfy_priority

    cfg.webhook_enabled = webhook_enabled
    cfg.webhook_url = webhook_url
    cfg.webhook_secret = webhook_secret

    cfg.email_enabled = email_enabled
    cfg.email_recipients = ", ".join(recipients)
    cfg.smtp_host = smtp_host
    cfg.smtp_port = smtp_port
    cfg.smtp_username = smtp_username
    cfg.smtp_password = smtp_password
    cfg.smtp_use_tls = smtp_use_tls
    cfg.smtp_use_ssl = smtp_use_ssl
    cfg.smtp_from_email = smtp_from_email
    cfg.save()
    return cfg


def collect_alertable_lots(cfg: HouseholdSettings, *, today: date) -> list[dict]:
    """Fetch stock lots that are expiring soon or expired according to HouseholdSettings."""
    horizon = today + timedelta(days=cfg.notify_days_before)
    qs = StockLot.objects.filter(
        expires_at__isnull=False,
        expires_at__lte=horizon,
    ).select_related("product", "variation", "location")

    if not cfg.notify_include_expired:
        qs = qs.filter(expires_at__gte=today)

    entries: list[dict] = []
    for lot in qs.order_by("expires_at", "product__name", "id"):
        days_until = (lot.expires_at - today).days
        stage = (
            NotifiedLotState.AlertStage.EXPIRED
            if days_until < 0
            else NotifiedLotState.AlertStage.EXPIRING
        )
        entries.append(
            {
                "lot": lot,
                "days_until_expiry": days_until,
                "stage": stage,
            }
        )
    return entries


def filter_lots_for_channel(
    entries: list[dict],
    *,
    channel: str,
    cooldown_days: int,
    now,
    force: bool = False,
) -> list[dict]:
    """Return lots due for notification on a given channel, respecting cooldown & escalations."""
    if force or not entries:
        return list(entries)

    lot_ids = [e["lot"].pk for e in entries]
    existing_map = {
        state.lot_id: state
        for state in NotifiedLotState.objects.filter(lot_id__in=lot_ids, channel=channel)
    }
    cooldown = timedelta(days=max(1, cooldown_days))
    due: list[dict] = []
    for entry in entries:
        lot = entry["lot"]
        state = existing_map.get(lot.pk)
        if state is None:
            due.append(entry)
            continue
        if state.expires_at != lot.expires_at:
            due.append(entry)
            continue
        if state.alert_stage != entry["stage"]:
            due.append(entry)
            continue
        if now - state.last_notified_at >= cooldown:
            due.append(entry)
    return due


def _format_days_label(days: int) -> str:
    if days < 0:
        abs_d = abs(days)
        return ngettext(
            "expired %(days)d day ago",
            "expired %(days)d days ago",
            abs_d,
        ) % {"days": abs_d}
    if days == 0:
        return _("expires today")
    if days == 1:
        return _("expires tomorrow")
    return ngettext(
        "in %(days)d day",
        "in %(days)d days",
        days,
    ) % {"days": days}


def build_expiration_digest(entries: list[dict], *, tz_name: str, now) -> dict:
    """Build plain-text, HTML, and webhook JSON payloads for expiration alerts."""
    expired = [e for e in entries if e["stage"] == NotifiedLotState.AlertStage.EXPIRED]
    expiring = [e for e in entries if e["stage"] == NotifiedLotState.AlertStage.EXPIRING]
    total = len(entries)

    parts = []
    if expired:
        parts.append(_("%(count)d expired") % {"count": len(expired)})
    if expiring:
        parts.append(_("%(count)d expiring soon") % {"count": len(expiring)})
    title = (
        _("Horreum: %(summary)s") % {"summary": ", ".join(parts)}
        if parts
        else _("Horreum: Expiration alert")
    )

    lines: list[str] = []
    html_sections: list[str] = []
    lots_payload: list[dict] = []

    def append_section(heading: str, group: list[dict]):
        if not group:
            return
        if lines:
            lines.append("")
        lines.append(f"{heading} ({len(group)}):")
        items_html = []
        for entry in group:
            lot = entry["lot"]
            days = entry["days_until_expiry"]
            var_label = f" ({lot.variation.name})" if lot.variation_id else ""
            qty_label = f"{format_localized_quantity(lot.quantity)} {lot.product.get_unit_display()}"
            loc_label = (
                f"{lot.location.name} [{lot.location.code}]"
                if lot.location_id
                else _("Unassigned")
            )
            days_label = _format_days_label(days)
            expiry_text = date_format(lot.expires_at, "SHORT_DATE_FORMAT", use_l10n=True)
            lines.append(
                f"- {lot.product.name}{var_label}: {qty_label} @ {loc_label} — {days_label} ({expiry_text})"
            )
            items_html.append(
                f"<li><strong>{html.escape(lot.product.name)}{html.escape(var_label)}</strong>: "
                f"{html.escape(qty_label)} @ {html.escape(loc_label)} — "
                f"{html.escape(days_label)} ({html.escape(expiry_text)})</li>"
            )
            lots_payload.append(
                {
                    "lot_id": lot.pk,
                    "product_id": lot.product_id,
                    "product_name": lot.product.name,
                    "variation": lot.variation.name if lot.variation_id else None,
                    "quantity": format_quantity(lot.quantity),
                    "unit": lot.product.unit,
                    "location": lot.location.name if lot.location_id else None,
                    "location_code": lot.location.code if lot.location_id else None,
                    "expires_at": lot.expires_at.isoformat(),
                    "days_until_expiry": days,
                    "stage": entry["stage"],
                }
            )
        html_sections.append(
            f"<h3>{html.escape(heading)} ({len(group)})</h3><ul>{''.join(items_html)}</ul>"
        )

    append_section(_("Expired"), expired)
    append_section(_("Expiring soon"), expiring)

    base_url = getattr(settings, "HORREUM_BASE_URL", "").strip().rstrip("/")
    if base_url:
        open_label = _("Open Horreum")
        open_link_label = _("Open expiring items in Horreum")
        lines.append("")
        lines.append(f"{open_label}: {base_url}/inventory/?status=expiring")
        html_sections.append(
            f'<p><a href="{html.escape(base_url)}/inventory/?status=expiring">{html.escape(open_link_label)}</a></p>'
        )

    body = "\n".join(lines)
    html_body = (
        f"<div><h2>{html.escape(title)}</h2>"
        f"{''.join(html_sections)}"
        f"</div>"
    )
    webhook_payload = {
        "event": "expiration_alert",
        "title": title,
        "message": body,
        "text": f"{title}\n\n{body}",
        "content": f"**{title}**\n{body}",
        "generated_at": now.isoformat(),
        "timezone": tz_name,
        "summary": {
            "total": total,
            "expired": len(expired),
            "expiring": len(expiring),
        },
        "lots": lots_payload,
    }
    return {
        "title": title,
        "body": body,
        "html_body": html_body,
        "has_expired": bool(expired),
        "expired_count": len(expired),
        "expiring_count": len(expiring),
        "total_count": total,
        "webhook_payload": webhook_payload,
    }


def build_test_digest(*, tz_name: str, now) -> dict:
    """Build a test notification payload."""
    local_dt = now.astimezone(ZoneInfo(tz_name))
    local_ts = date_format(local_dt, "SHORT_DATETIME_FORMAT", use_l10n=True)
    title = _("Horreum: Test Notification")
    intro = _("Your Horreum expiration notifications are configured correctly.")
    sent_line = _("Sent at %(timestamp)s (%(timezone)s).") % {"timestamp": local_ts, "timezone": tz_name}
    body = f"{intro}\n{sent_line}"
    html_body = (
        f"<div><h2>{html.escape(title)}</h2>"
        f"<p>{html.escape(intro)}</p>"
        f"<p>{html.escape(_('Sent at'))} <strong>{html.escape(local_ts)}</strong> ({html.escape(tz_name)}).</p></div>"
    )
    return {
        "title": title,
        "body": body,
        "html_body": html_body,
        "has_expired": False,
        "expired_count": 0,
        "expiring_count": 0,
        "total_count": 0,
        "webhook_payload": {
            "event": "test",
            "title": title,
            "message": body,
            "text": f"{title}\n\n{body}",
            "content": f"**{title}**\n{body}",
            "generated_at": now.isoformat(),
            "timezone": tz_name,
            "summary": {"total": 0, "expired": 0, "expiring": 0},
            "lots": [],
        },
    }


def send_ntfy(cfg: HouseholdSettings, digest: dict, *, timeout: float = 10.0) -> None:
    """Send an alert notification to an ntfy topic URL."""
    url = validate_http_url(cfg.ntfy_url)
    headers = {
        "Title": digest["title"],
        "Priority": cfg.ntfy_priority or HouseholdSettings.NtfyPriority.DEFAULT,
        "Tags": "warning,calendar" if digest["has_expired"] else "calendar",
        "Content-Type": "text/plain; charset=utf-8",
    }
    if (cfg.ntfy_token or "").strip():
        headers["Authorization"] = f"Bearer {cfg.ntfy_token.strip()}"
    base_url = getattr(settings, "HORREUM_BASE_URL", "").strip().rstrip("/")
    if base_url:
        headers["Click"] = f"{base_url}/inventory/?status=expiring"

    req = urllib.request.Request(
        url,
        data=digest["body"].encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"ntfy returned HTTP {resp.status}.")


def send_webhook(cfg: HouseholdSettings, digest: dict, *, timeout: float = 10.0) -> None:
    """Send a JSON alert payload to a webhook endpoint with optional HMAC-SHA256 signature."""
    url = validate_http_url(cfg.webhook_url)
    payload_bytes = json.dumps(digest["webhook_payload"]).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Horreum-Alerts/1.0",
    }
    secret = (cfg.webhook_secret or "").strip()
    if secret:
        sig = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
        headers["X-Horreum-Signature"] = f"sha256={sig}"

    req = urllib.request.Request(
        url,
        data=payload_bytes,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"Webhook returned HTTP {resp.status}.")


def send_email_alert(cfg: HouseholdSettings, digest: dict, *, timeout: float = 10.0) -> None:
    """Send a multipart plain-text + HTML expiration alert email."""
    recipients = parse_email_recipients(cfg.email_recipients)
    if not recipients:
        raise ValueError(_("No email recipients configured."))
    smtp = get_effective_smtp_config(cfg)
    if not smtp["host"] and settings.EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend":
        raise ValueError(_("No SMTP host configured."))

    connection = get_connection(
        host=smtp["host"],
        port=smtp["port"],
        username=smtp["username"],
        password=smtp["password"],
        use_tls=smtp["use_tls"],
        use_ssl=smtp["use_ssl"],
        timeout=timeout,
    )
    message = EmailMultiAlternatives(
        subject=digest["title"],
        body=digest["body"],
        from_email=smtp["from_email"],
        to=recipients,
        connection=connection,
    )
    message.attach_alternative(digest["html_body"], "text/html")
    message.send(fail_silently=False)


CHANNEL_SENDERS = {
    NotificationDispatch.Channel.NTFY: send_ntfy,
    NotificationDispatch.Channel.WEBHOOK: send_webhook,
    NotificationDispatch.Channel.EMAIL: send_email_alert,
}


def _enabled_channels(cfg: HouseholdSettings, requested: list[str] | None = None) -> list[str]:
    available = []
    if cfg.ntfy_enabled:
        available.append(NotificationDispatch.Channel.NTFY)
    if cfg.webhook_enabled:
        available.append(NotificationDispatch.Channel.WEBHOOK)
    if cfg.email_enabled:
        available.append(NotificationDispatch.Channel.EMAIL)
    if not requested:
        return available
    req_set = {ch.strip().lower() for ch in requested if ch.strip()}
    return [ch for ch in available if ch in req_set]


def _update_notified_states(entries: list[dict], *, channel: str, now) -> None:
    for entry in entries:
        lot = entry["lot"]
        NotifiedLotState.objects.update_or_create(
            lot=lot,
            channel=channel,
            defaults={
                "alert_stage": entry["stage"],
                "expires_at": lot.expires_at,
                "last_notified_at": now,
            },
        )


def run_expiration_notifications(
    *,
    force: bool = False,
    dry_run: bool = False,
    channels: list[str] | None = None,
    now=None,
) -> dict:
    """Evaluate expiring/expired lots and dispatch alerts to enabled channels."""
    ref_now = now or timezone.now()
    tz_name = get_effective_timezone_name()
    local_dt = ref_now.astimezone(ZoneInfo(tz_name))
    local_today = local_dt.date()

    cfg = get_household_settings()
    if not force and not cfg.notifications_enabled:
        return {
            "skipped": True,
            "reason": "disabled",
            "results": [],
            "local_date": local_today.isoformat(),
            "timezone": tz_name,
        }

    active_channels = _enabled_channels(cfg, requested=channels)
    if not active_channels:
        return {
            "skipped": True,
            "reason": "no_channels",
            "results": [],
            "local_date": local_today.isoformat(),
            "timezone": tz_name,
        }

    if not force:
        if local_dt.hour < cfg.notify_check_hour:
            return {
                "skipped": True,
                "reason": "before_check_hour",
                "results": [],
                "local_date": local_today.isoformat(),
                "timezone": tz_name,
            }
        if cfg.last_expiry_check_date == local_today:
            return {
                "skipped": True,
                "reason": "already_checked_today",
                "results": [],
                "local_date": local_today.isoformat(),
                "timezone": tz_name,
            }

    household_lang = get_effective_household_language_code()
    with translation.override(household_lang):
        alertable = collect_alertable_lots(cfg, today=local_today)
        results: list[dict] = []
        any_sent = False
        any_failed = False

        for channel in active_channels:
            due_entries = filter_lots_for_channel(
                alertable,
                channel=channel,
                cooldown_days=cfg.notify_cooldown_days,
                now=ref_now,
                force=force,
            )
            if not due_entries:
                results.append(
                    {
                        "channel": channel,
                        "status": "skipped",
                        "lot_count": 0,
                        "summary": _("No new lots due for notification."),
                    }
                )
                continue

            digest = build_expiration_digest(due_entries, tz_name=tz_name, now=ref_now)
            if dry_run:
                results.append(
                    {
                        "channel": channel,
                        "status": "dry_run",
                        "lot_count": digest["total_count"],
                        "summary": digest["title"],
                    }
                )
                continue

            sender = CHANNEL_SENDERS[channel]
            try:
                sender(cfg, digest)
            except Exception as exc:
                any_failed = True
                err_text = str(exc)[:500]
                NotificationDispatch.objects.create(
                    channel=channel,
                    status=NotificationDispatch.Status.FAILED,
                    is_test=False,
                    lot_count=digest["total_count"],
                    summary=digest["title"][:240],
                    error_message=err_text,
                )
                results.append(
                    {
                        "channel": channel,
                        "status": "failed",
                        "lot_count": digest["total_count"],
                        "summary": digest["title"],
                        "error": err_text,
                    }
                )
            else:
                any_sent = True
                _update_notified_states(due_entries, channel=channel, now=ref_now)
                NotificationDispatch.objects.create(
                    channel=channel,
                    status=NotificationDispatch.Status.SENT,
                    is_test=False,
                    lot_count=digest["total_count"],
                    summary=digest["title"][:240],
                )
                results.append(
                    {
                        "channel": channel,
                        "status": "sent",
                        "lot_count": digest["total_count"],
                        "summary": digest["title"],
                    }
                )

    if not dry_run and not force and (any_sent or not any_failed):
        cfg.last_expiry_check_date = local_today
        cfg.save(update_fields=["last_expiry_check_date", "updated_at"])

    return {
        "skipped": False,
        "reason": "",
        "results": results,
        "local_date": local_today.isoformat(),
        "timezone": tz_name,
    }


def send_test_notification(channel: str) -> NotificationDispatch:
    """Send a test notification to a single configured channel and record dispatch history."""
    clean_channel = (channel or "").strip().lower()
    if clean_channel not in CHANNEL_SENDERS:
        raise ValueError(_("Choose a valid notification channel (ntfy, webhook, or email)."))

    cfg = get_household_settings()
    if clean_channel == NotificationDispatch.Channel.NTFY and not (cfg.ntfy_url or "").strip():
        raise ValueError(_("Save an ntfy topic URL before sending a test."))
    if clean_channel == NotificationDispatch.Channel.WEBHOOK and not (cfg.webhook_url or "").strip():
        raise ValueError(_("Save a webhook URL before sending a test."))
    if clean_channel == NotificationDispatch.Channel.EMAIL:
        if not (cfg.email_recipients or "").strip():
            raise ValueError(_("Save at least one email recipient before sending a test."))
        smtp = get_effective_smtp_config(cfg)
        if not smtp["host"] and settings.EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend":
            raise ValueError(_("Save an SMTP host before sending a test."))

    tz_name = get_effective_timezone_name()
    now = timezone.now()
    household_lang = get_effective_household_language_code()
    with translation.override(household_lang):
        digest = build_test_digest(tz_name=tz_name, now=now)

    try:
        CHANNEL_SENDERS[clean_channel](cfg, digest)
    except Exception as exc:
        return NotificationDispatch.objects.create(
            channel=clean_channel,
            status=NotificationDispatch.Status.FAILED,
            is_test=True,
            lot_count=0,
            summary=digest["title"][:240],
            error_message=str(exc)[:500],
        )

    return NotificationDispatch.objects.create(
        channel=clean_channel,
        status=NotificationDispatch.Status.SENT,
        is_test=True,
        lot_count=0,
        summary=digest["title"][:240],
    )
