from django.urls import path

from . import views

app_name = "locations"

urlpatterns = [
    path("", views.location_list, name="list"),
    path("create/", views.location_create, name="create"),
    path("labels/", views.label_sheet, name="labels"),
    path("scan/", views.scan_qr, name="scan"),
    path("scan/resolve/", views.scan_resolve, name="scan_resolve"),
    path("<str:code>/edit/", views.location_edit, name="edit"),
    path("<str:code>/delete/", views.location_delete, name="delete"),
    path("<str:code>/bulk-grid/", views.location_bulk_grid, name="bulk_grid"),
    path("<str:code>/qr.svg", views.location_qr_svg, name="qr_svg"),
]
