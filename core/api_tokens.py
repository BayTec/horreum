import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone
from django.utils.translation import gettext as _

from .models import ApiToken

TOKEN_PREFIX = "hrm_"
LAST_USED_UPDATE_INTERVAL = timedelta(seconds=60)


def hash_api_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest for a raw API token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_api_token(
    *,
    user,
    name: str,
    scope: str = ApiToken.Scope.READ_WRITE,
    expires_in_days: int | None = None,
) -> tuple[ApiToken, str]:
    """Create a hashed API token and return (token_obj, raw_token_shown_once)."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError(_("Enter a token name."))
    if len(clean_name) > 100:
        raise ValueError(_("Token name must be 100 characters or fewer."))

    valid_scopes = {val for val, _ in ApiToken.Scope.choices}
    clean_scope = (scope or ApiToken.Scope.READ_WRITE).strip()
    if clean_scope not in valid_scopes:
        raise ValueError(_("Select a valid token scope."))

    expires_at = None
    if expires_in_days not in (None, "", 0, "0"):
        try:
            days = int(expires_in_days)
        except (TypeError, ValueError) as exc:
            raise ValueError(_("Expiration must be a whole number of days.")) from exc
        if not (1 <= days <= 3650):
            raise ValueError(_("Expiration must be between 1 and 3650 days."))
        expires_at = timezone.now() + timedelta(days=days)

    raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    token = ApiToken.objects.create(
        user=user,
        name=clean_name,
        prefix=raw_token[:12],
        token_hash=hash_api_token(raw_token),
        scope=clean_scope,
        expires_at=expires_at,
    )
    return token, raw_token


def authenticate_api_token(raw_token: str) -> ApiToken | None:
    """Validate a raw Bearer token and return its ApiToken record if active and valid."""
    clean = (raw_token or "").strip()
    if not clean or not clean.startswith(TOKEN_PREFIX):
        return None

    digest = hash_api_token(clean)
    token = (
        ApiToken.objects.select_related("user")
        .filter(token_hash=digest, is_active=True)
        .first()
    )
    if token is None:
        return None
    if token.is_expired:
        return None
    if not token.user.is_active:
        return None

    now = timezone.now()
    if token.last_used_at is None or (now - token.last_used_at) >= LAST_USED_UPDATE_INTERVAL:
        ApiToken.objects.filter(pk=token.pk).update(last_used_at=now)
        token.last_used_at = now
    return token


def revoke_api_token(*, token: ApiToken) -> None:
    """Permanently revoke (delete) an API token."""
    token.delete()
