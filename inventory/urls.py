from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("", views.inventory_list, name="list"),
    path("stats/", views.inventory_stats, name="stats"),
    path("products/create/", views.product_create, name="product_create"),
    path("products/<int:pk>/", views.product_detail, name="product_detail"),
    path("products/<int:pk>/edit/", views.product_edit, name="product_edit"),
    path("products/<int:pk>/delete/", views.product_delete, name="product_delete"),
    path("products/<int:pk>/prices/add/", views.price_record_add, name="price_record_add"),
    path("products/<int:pk>/prices/<int:price_pk>/delete/", views.price_record_delete, name="price_record_delete"),
    path("products/<int:pk>/units/add/", views.product_unit_add, name="product_unit_add"),
    path("products/<int:pk>/units/<int:unit_pk>/default/", views.product_unit_set_default, name="product_unit_set_default"),
    path("products/<int:pk>/units/<int:unit_pk>/delete/", views.product_unit_delete, name="product_unit_delete"),
    path("products/<int:pk>/variations/add/", views.product_variation_add, name="product_variation_add"),
    path("products/<int:pk>/variations/<int:variation_pk>/delete/", views.product_variation_delete, name="product_variation_delete"),
    path("barcode/lookup/", views.barcode_lookup_api, name="barcode_lookup"),
    path("barcode/<str:code>/", views.barcode_detail, name="barcode_detail"),
    path("barcode/<str:code>/commit/", views.barcode_commit, name="barcode_commit"),
    path("stock/place/", views.stock_place, name="stock_place"),
    path("lots/<int:pk>/take/", views.lot_take, name="lot_take"),
    path("lots/<int:pk>/add/", views.lot_quick_add, name="lot_quick_add"),
    path("lots/<int:pk>/move/", views.lot_move, name="lot_move"),
    path("lots/<int:pk>/adjust/", views.lot_adjust, name="lot_adjust"),
    path("events/<int:pk>/undo/", views.event_undo, name="event_undo"),
    path("categories/", views.category_list, name="category_list"),
    path("categories/create/", views.category_create, name="category_create"),
    path("categories/<int:pk>/edit/", views.category_edit, name="category_edit"),
    path("categories/<int:pk>/delete/", views.category_delete, name="category_delete"),
]
