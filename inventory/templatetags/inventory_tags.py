from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django import template
from django.utils import timezone
from django.utils.formats import date_format, get_format
from django.utils.translation import gettext as _, ngettext

from core.services import (
    format_localized_quantity,
    format_price,
    format_unit_price,
    get_currency_symbol,
)
from inventory.models import EXPIRING_SOON_DAYS, Product
from inventory.services import format_quantity

register = template.Library()


def _extract_date(value) -> date | None:
    if value is None:
        return None
    if hasattr(value, "expires_at"):
        return value.expires_at
    if isinstance(value, date):
        return value
    return None


@register.filter(name="fmt_qty")
def fmt_qty(value) -> str:
    return format_localized_quantity(value)


@register.filter(name="fmt_input_qty")
def fmt_input_qty(value) -> str:
    """Canonical dot-decimal quantity for HTML number/hidden inputs and JS."""
    return format_quantity(value)


@register.filter(name="fmt_date")
def fmt_date(value) -> str:
    if not value:
        return ""
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    return date_format(value, "SHORT_DATE_FORMAT", use_l10n=True)


@register.filter(name="fmt_datetime")
def fmt_datetime(value) -> str:
    if not value:
        return ""
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    return date_format(value, "SHORT_DATETIME_FORMAT", use_l10n=True)


@register.filter(name="fmt_event_time")
def fmt_event_time(value) -> str:
    if not value:
        return ""
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    md_fmt = get_format("MONTH_DAY_FORMAT", use_l10n=True)
    return date_format(value, f"{md_fmt}, H:i", use_l10n=True)


@register.filter(name="unit_display")
def unit_display(unit_code) -> str:
    if not unit_code:
        return ""
    code = str(unit_code)
    try:
        return str(Product.Unit(code).label)
    except ValueError:
        return code


@register.filter(name="expiry_badge_class")
def expiry_badge_class(lot_or_date) -> str:
    exp = _extract_date(lot_or_date)
    if exp is None:
        return "badge-neutral"
    days = (exp - timezone.localdate()).days
    if days < 0:
        return "badge-danger"
    if days <= EXPIRING_SOON_DAYS:
        return "badge-warning"
    return "badge-ok"


@register.filter(name="expiry_label")
def expiry_label(lot_or_date) -> str:
    exp = _extract_date(lot_or_date)
    if exp is None:
        return _("No expiry")
    days = (exp - timezone.localdate()).days
    if days < -1:
        abs_d = abs(days)
        return ngettext(
            "Expired %(days)dd ago",
            "Expired %(days)dd ago",
            abs_d,
        ) % {"days": abs_d}
    if days == -1:
        return _("Expired yesterday")
    if days == 0:
        return _("Expires today")
    if days == 1:
        return _("Expires tomorrow")
    if days <= EXPIRING_SOON_DAYS:
        return ngettext(
            "In %(days)d day",
            "In %(days)d days",
            days,
        ) % {"days": days}
    return date_format(exp, "DATE_FORMAT", use_l10n=True)


@register.filter(name="get_item")
def get_item(mapping, key):
    if isinstance(mapping, dict):
        return mapping.get(key)
    return None


@register.filter(name="fmt_price")
def fmt_price(value, currency_code=None) -> str:
    return format_price(value, currency_code=currency_code or None)


@register.filter(name="fmt_unit_price")
def fmt_unit_price(value, currency_code=None) -> str:
    return format_unit_price(value, currency_code=currency_code or None)


@register.filter(name="fmt_pct")
def fmt_pct(value) -> str:
    if value is None or value == "":
        return "—"
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    dec = dec.quantize(Decimal("0.1"))
    if dec > 0:
        return f"+{format_localized_quantity(dec)}%"
    if dec < 0:
        return f"{format_localized_quantity(dec)}%"
    return "0%"


@register.simple_tag(name="currency_symbol")
def currency_symbol_tag(currency_code=None) -> str:
    return get_currency_symbol(currency_code or None)
