from datetime import date

from django import template
from django.utils import timezone

from inventory.models import EXPIRING_SOON_DAYS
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
    return format_quantity(value)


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
        return "No expiry"
    days = (exp - timezone.localdate()).days
    if days < -1:
        return f"Expired {abs(days)}d ago"
    if days == -1:
        return "Expired yesterday"
    if days == 0:
        return "Expires today"
    if days == 1:
        return "Expires tomorrow"
    if days <= EXPIRING_SOON_DAYS:
        return f"In {days} days"
    return exp.strftime("%b %d, %Y")


@register.filter(name="get_item")
def get_item(mapping, key):
    if isinstance(mapping, dict):
        return mapping.get(key)
    return None
