from ninja.errors import HttpError
from ninja.security import HttpBearer, django_auth

from core.api_tokens import authenticate_api_token
from core.models import ApiToken

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class ApiTokenAuth(HttpBearer):
    """Bearer token authentication backed by hashed ApiToken records."""

    def authenticate(self, request, token: str):
        api_token = authenticate_api_token(token)
        if api_token is None:
            return None
        if request.method not in SAFE_METHODS and api_token.scope != ApiToken.Scope.READ_WRITE:
            raise HttpError(403, "This API token has read-only scope.")
        request.user = api_token.user
        request.api_token = api_token
        return api_token.user


API_AUTH = [ApiTokenAuth(), django_auth]
