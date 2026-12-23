from django.contrib import admin

from .models import Category, Product, StockEvent, StockLot


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "sort_order", "created_at")
    search_fields = ("name",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "unit", "min_quantity", "default_location", "default_shelf_life_days")
    list_filter = ("category", "unit")
    search_fields = ("name", "barcode", "notes")
    autocomplete_fields = ("category",)


@admin.register(StockLot)
class StockLotAdmin(admin.ModelAdmin):
    list_display = ("product", "location", "quantity", "expires_at", "updated_at")
    list_filter = ("expires_at",)
    search_fields = ("product__name", "location__name", "location__code", "notes")


@admin.register(StockEvent)
class StockEventAdmin(admin.ModelAdmin):
    list_display = ("action", "product", "delta", "location", "user", "undone_at", "created_at")
    list_filter = ("action", "undone_at")
    search_fields = ("product__name", "location__name", "user__username")
    readonly_fields = ("undo_payload", "created_at")
