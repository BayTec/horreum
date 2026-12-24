"""Root URL configuration for Horreum."""
from django.contrib import admin
from django.urls import include, path

from api.v1 import api as api_v1
from locations import views as location_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", api_v1.urls),
    path("q/<str:code>/", location_views.spot_detail, name="qr_spot"),
    path("locations/", include("locations.urls")),
    path("inventory/", include("inventory.urls")),
    path("shopping/", include("shopping.urls")),
    path("", include("core.urls")),
]
