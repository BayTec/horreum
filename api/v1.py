from django.core.exceptions import ValidationError as DjangoValidationError
from ninja import NinjaAPI

from api.auth import API_AUTH
from api.routers.ai import router as ai_router
from api.routers.inventory import router as inventory_router
from api.routers.locations import router as locations_router
from api.routers.shopping import router as shopping_router
from api.schemas import StatusOut
from core.services import (
    get_effective_currency_code,
    get_effective_household_language_code,
    get_effective_timezone_name,
)
from horreum import __version__
from inventory.services import get_dashboard_summary

api = NinjaAPI(
    title="Horreum API",
    version=__version__,
    description=(
        "REST API for Horreum home inventory management, shopping lists, "
        "location QR lookups, barcode checks, and AI meal suggestions."
    ),
    auth=API_AUTH,
    urls_namespace="api_v1",
)


@api.exception_handler(ValueError)
def handle_value_error(request, exc):
    return api.create_response(request, {"detail": str(exc)}, status=400)


@api.exception_handler(DjangoValidationError)
def handle_django_validation_error(request, exc):
    if hasattr(exc, "message_dict"):
        detail = exc.message_dict
    else:
        detail = exc.messages
    return api.create_response(request, {"detail": detail}, status=422)


@api.get("/status", response=StatusOut, tags=["System"])
def api_status(request):
    summary = get_dashboard_summary()
    return {
        "status": "ok",
        "version": __version__,
        "timezone": get_effective_timezone_name(),
        "currency": get_effective_currency_code(),
        "language": get_effective_household_language_code(),
        "expiring_soon": summary["expiring_soon"],
        "expired_count": summary["expired_count"],
        "low_stock": summary["low_stock"],
        "total_lots": summary["total_items"],
        "total_products": summary["total_products"],
        "locations": summary["locations"],
        "shopping_open": summary["shopping_open"],
    }


api.add_router("/shopping", shopping_router)
api.add_router("/inventory", inventory_router)
api.add_router("/locations", locations_router)
api.add_router("/ai", ai_router)
