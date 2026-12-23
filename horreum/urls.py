"""Root URL configuration for Horreum."""
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("locations/", include("locations.urls")),
    path("inventory/", include("inventory.urls")),
    path("shopping/", include("shopping.urls")),
    path("", include("core.urls")),
]
