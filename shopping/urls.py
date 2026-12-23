from django.urls import path

from . import views

app_name = "shopping"

urlpatterns = [
    path("", views.shopping_list, name="list"),
    path("add/", views.item_add, name="item_add"),
    path("items/<int:pk>/toggle/", views.item_toggle, name="item_toggle"),
    path("items/<int:pk>/quantity/", views.item_quantity, name="item_quantity"),
    path("items/<int:pk>/delete/", views.item_delete, name="item_delete"),
    path("suggestions/add/<int:product_id>/", views.suggestion_add, name="suggestion_add"),
    path("suggestions/add-all/", views.suggestions_add_all, name="suggestions_add_all"),
    path("checked/clear/", views.clear_checked, name="clear_checked"),
    path("put-away/", views.put_away, name="put_away"),
]
