from zoneinfo import ZoneInfo, available_timezones

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.utils import timezone

from .models import HouseholdSettings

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
