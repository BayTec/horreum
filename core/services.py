from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, available_timezones

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.utils import timezone, translation
from django.utils.formats import number_format
from django.utils.translation import gettext as _

from .models import HouseholdSettings, UserPreference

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
    obj, _created = HouseholdSettings.objects.get_or_create(pk=1)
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
        raise ValueError(_("Select a valid timezone."))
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


def get_supported_languages() -> list[tuple[str, str]]:
    return [(code, label) for code, label in getattr(settings, "LANGUAGES", [("en", "English")])]


def normalize_language_code(code: str | None) -> str:
    clean = (code or "").strip().lower().replace("_", "-")
    if not clean:
        return ""
    supported = {lang.lower(): lang for lang, _ in get_supported_languages()}
    if clean in supported:
        return supported[clean]
    base = clean.split("-", 1)[0]
    if base in supported:
        return supported[base]
    return ""


def is_valid_language(code: str | None) -> bool:
    return bool(normalize_language_code(code))


def get_language_label(code: str | None) -> str:
    normalized = normalize_language_code(code) or normalize_language_code(settings.LANGUAGE_CODE) or "en"
    for lang, label in get_supported_languages():
        if lang == normalized:
            return label
    return normalized


def get_household_language_code() -> str:
    try:
        stored = HouseholdSettings.objects.filter(pk=1).values_list("language", flat=True).first()
    except (OperationalError, ProgrammingError):
        return ""
    return normalize_language_code(stored)


def get_effective_household_language_code() -> str:
    return get_household_language_code() or normalize_language_code(settings.LANGUAGE_CODE) or "en"


def get_user_language_code(user) -> str:
    if user is None or not getattr(user, "is_authenticated", False):
        return ""
    try:
        stored = (
            UserPreference.objects.filter(user_id=user.pk)
            .values_list("language", flat=True)
            .first()
        )
    except (OperationalError, ProgrammingError):
        return ""
    return normalize_language_code(stored)


def _get_browser_language(request) -> str:
    raw = translation.get_language_from_request(request, check_path=False)
    return normalize_language_code(raw)


def resolve_request_language(request) -> str:
    cookie_name = getattr(settings, "LANGUAGE_COOKIE_NAME", "horreum_lang")
    cookie_lang = normalize_language_code(request.COOKIES.get(cookie_name, ""))
    household_lang = get_household_language_code()
    browser_lang = _get_browser_language(request)
    fallback_lang = normalize_language_code(settings.LANGUAGE_CODE) or "en"

    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        user_lang = get_user_language_code(user)
        return user_lang or household_lang or cookie_lang or browser_lang or fallback_lang

    return cookie_lang or household_lang or browser_lang or fallback_lang


def update_household_language(lang_code: str) -> HouseholdSettings:
    clean = normalize_language_code(lang_code)
    if not clean:
        raise ValueError(_("Select a valid language."))
    obj = get_household_settings()
    obj.language = clean
    obj.save(update_fields=["language", "updated_at"])
    return obj


def update_user_language(user, lang_code: str) -> UserPreference:
    raw = (lang_code or "").strip()
    if raw == "":
        clean = ""
    else:
        clean = normalize_language_code(raw)
        if not clean:
            raise ValueError(_("Select a valid language."))
    pref, _created = UserPreference.objects.update_or_create(
        user=user,
        defaults={"language": clean},
    )
    return pref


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
    symbol, _pos = CURRENCY_CONFIG.get(code, CURRENCY_CONFIG["EUR"])
    return symbol.strip()


def format_price(amount, currency_code: str | None = None, *, decimals: int = 2) -> str:
    """Format a monetary amount using the household's configured currency and active locale."""
    if amount is None or amount == "":
        return "—"
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return str(amount)

    code = (currency_code or get_effective_currency_code()).strip().upper()
    symbol, position = CURRENCY_CONFIG.get(code, CURRENCY_CONFIG["EUR"])
    quant = Decimal("1").scaleb(-decimals)
    formatted = number_format(
        value.quantize(quant),
        decimal_pos=decimals,
        use_l10n=True,
        force_grouping=True,
    )
    active_lang = (translation.get_language() or "").lower()
    if code == "EUR" and active_lang.startswith("de"):
        return f"{formatted} €"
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


def format_localized_quantity(value) -> str:
    """Format a Decimal quantity without trailing fractional zeros using the active locale."""
    if value is None:
        return "0"
    if not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return str(value)
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    decimal_pos = len(text.split(".", 1)[1]) if "." in text else 0
    return number_format(Decimal(text), decimal_pos=decimal_pos, use_l10n=True)


def update_household_currency(currency_code: str) -> HouseholdSettings:
    clean = (currency_code or "").strip().upper()
    if not is_valid_currency(clean):
        raise ValueError(_("Select a valid currency."))
    obj = get_household_settings()
    obj.currency_code = clean
    obj.save(update_fields=["currency_code", "updated_at"])
    return obj
