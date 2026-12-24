from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, available_timezones

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.utils import timezone

from .models import HouseholdSettings

CURRENCY_CONFIG: dict[str, tuple[str, str]] = {
    "EUR": ("€", "prefix"),
    "USD": ("$", "prefix"),
    "GBP": ("£", "prefix"),
    "CHF": ("CHF ", "prefix"),
    "CAD": ("CA$", "prefix"),
    "AUD": ("A$", "prefix"),
    "JPY": ("¥", "prefix"),
    "SEK": ("kr", "suffix"),
    "NOK": ("kr", "suffix"),
    "DKK": ("kr", "suffix"),
    "PLN": ("zł", "suffix"),
    "CZK": ("Kč", "suffix"),
}

CURRENCY_CHOICES: list[tuple[str, str]] = [
    (code, f"{code} ({sym.strip()})") for code, (sym, _) in CURRENCY_CONFIG.items()
]

CANONICAL_TZ_PREFIXES = (
    "Africa/",
    "America/",
    "Antarctica/",
    "Arctic/",
    "Asia/",
    "Atlantic/",
    "Australia/",
    "Europe/",
    "Indian/",
    "Pacific/",
)


def is_valid_timezone(tz_name: str) -> bool:
    clean = (tz_name or "").strip()
    if not clean or clean not in available_timezones():
        return False
    try:
        ZoneInfo(clean)
    except Exception:
        return False
    return True


def get_fallback_timezone_name() -> str:
    env_tz = (getattr(settings, "TIME_ZONE", "") or "").strip()
    if is_valid_timezone(env_tz):
        return env_tz
    return "UTC"


def get_household_settings() -> HouseholdSettings:
    obj, _ = HouseholdSettings.objects.get_or_create(pk=1)
    return obj


def get_effective_timezone_name() -> str:
    try:
        stored = HouseholdSettings.objects.filter(pk=1).values_list("timezone", flat=True).first()
    except (OperationalError, ProgrammingError):
        return get_fallback_timezone_name()
    if stored and is_valid_timezone(stored):
        return stored.strip()
    return get_fallback_timezone_name()


def update_household_timezone(tz_name: str) -> HouseholdSettings:
    clean = (tz_name or "").strip()
    if not is_valid_timezone(clean):
        raise ValueError("Select a valid timezone.")
    obj = get_household_settings()
    obj.timezone = clean
    obj.save(update_fields=["timezone", "updated_at"])
    return obj


def get_timezone_offset_label(tz_name: str, at=None) -> str:
    ref = at or timezone.now()
    tz = ZoneInfo(tz_name if is_valid_timezone(tz_name) else "UTC")
    offset = ref.astimezone(tz).utcoffset()
    if offset is None:
        return "UTC+00:00"
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    abs_minutes = abs(total_minutes)
    hours, minutes = divmod(abs_minutes, 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def get_timezone_choices(current_tz: str | None = None) -> list[tuple[str, list[tuple[str, str]]]]:
    now = timezone.now()
    all_zones = sorted(available_timezones())
    seen: set[str] = set()

    groups: list[tuple[str, list[tuple[str, str]]]] = [
        ("UTC", [("UTC", "UTC (UTC+00:00)")]),
    ]
    seen.add("UTC")

    region_buckets: dict[str, list[tuple[str, str]]] = {
        prefix.rstrip("/"): [] for prefix in CANONICAL_TZ_PREFIXES
    }
    for name in all_zones:
        for prefix in CANONICAL_TZ_PREFIXES:
            if name.startswith(prefix):
                label = f"{name} ({get_timezone_offset_label(name, at=now)})"
                region_buckets[prefix.rstrip("/")].append((name, label))
                seen.add(name)
                break

    for prefix in CANONICAL_TZ_PREFIXES:
        region = prefix.rstrip("/")
        if region_buckets[region]:
            groups.append((region, region_buckets[region]))

    clean_current = (current_tz or "").strip()
    if clean_current and clean_current not in seen and is_valid_timezone(clean_current):
        label = f"{clean_current} ({get_timezone_offset_label(clean_current, at=now)})"
        groups.append(("Other", [(clean_current, label)]))

    return groups


def is_valid_currency(code: str) -> bool:
    clean = (code or "").strip().upper()
    return clean in CURRENCY_CONFIG


def get_effective_currency_code() -> str:
    try:
        stored = HouseholdSettings.objects.filter(pk=1).values_list("currency_code", flat=True).first()
    except (OperationalError, ProgrammingError):
        return "EUR"
    if stored and is_valid_currency(stored):
        return stored.strip().upper()
    return "EUR"


def get_currency_symbol(currency_code: str | None = None) -> str:
    code = (currency_code or get_effective_currency_code()).strip().upper()
    symbol, _ = CURRENCY_CONFIG.get(code, CURRENCY_CONFIG["EUR"])
    return symbol.strip()


def format_price(amount, currency_code: str | None = None, *, decimals: int = 2) -> str:
    """Format a monetary amount using the household's configured currency."""
    if amount is None or amount == "":
        return "—"
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return str(amount)

    code = (currency_code or get_effective_currency_code()).strip().upper()
    symbol, position = CURRENCY_CONFIG.get(code, CURRENCY_CONFIG["EUR"])
    quant = Decimal("1").scaleb(-decimals)
    formatted = format(value.quantize(quant), f",.{decimals}f")
    if position == "suffix":
        return f"{formatted} {symbol}"
    return f"{symbol}{formatted}"


def format_unit_price(amount, currency_code: str | None = None) -> str:
    """Format a per-base-unit price, showing 4 decimals for small sub-cent values."""
    if amount is None or amount == "":
        return "—"
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return str(amount)

    decimals = 4 if Decimal("0") < abs(value) < Decimal("0.01") else 2
    return format_price(value, currency_code=currency_code, decimals=decimals)


def update_household_currency(currency_code: str) -> HouseholdSettings:
    clean = (currency_code or "").strip().upper()
    if not is_valid_currency(clean):
        raise ValueError("Select a valid currency.")
    obj = get_household_settings()
    obj.currency_code = clean
    obj.save(update_fields=["currency_code", "updated_at"])
    return obj
