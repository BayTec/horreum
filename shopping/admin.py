from django.contrib import admin

from .models import ShoppingListItem


@admin.register(ShoppingListItem)
class ShoppingListItemAdmin(admin.ModelAdmin):
    list_display = ("display_name", "quantity", "display_unit", "source", "checked", "added_by", "created_at")
    list_filter = ("checked", "source")
    search_fields = ("name", "product__name", "notes")
