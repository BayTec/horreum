from django.contrib import admin

from .models import Category, PriceRecord, Product, ProductUnit, ProductVariation, StockEvent, StockLot


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "parent", "sort_order", "created_at")
    search_fields = ("name",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "unit", "min_quantity", "default_location", "default_shelf_life_days")
    list_filter = ("category", "unit")
    search_fields = ("name", "barcode", "notes")
    autocomplete_fields = ("category",)


@admin.register(ProductVariation)
class ProductVariationAdmin(admin.ModelAdmin):
    list_display = ("name", "product", "barcode", "created_at")
    search_fields = ("name", "product__name", "barcode")


@admin.register(ProductUnit)
class ProductUnitAdmin(admin.ModelAdmin):
    list_display = ("name", "product", "conversion_factor", "is_default_purchase", "created_at")
    list_filter = ("is_default_purchase",)
    search_fields = ("name", "product__name")


@admin.register(StockLot)
class StockLotAdmin(admin.ModelAdmin):
    list_display = ("product", "variation", "location", "quantity", "unit_price", "expires_at", "updated_at")
    list_filter = ("expires_at",)
    search_fields = ("product__name", "variation__name", "location__name", "location__code", "notes")


@admin.register(StockEvent)
class StockEventAdmin(admin.ModelAdmin):
    list_display = ("action", "product", "variation", "delta", "location", "user", "undone_at", "created_at")
    list_filter = ("action", "undone_at")
    search_fields = ("product__name", "variation__name", "location__name", "user__username")
    readonly_fields = ("undo_payload", "created_at")


@admin.register(PriceRecord)
class PriceRecordAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "variation",
        "price",
        "unit_label",
        "base_unit_price",
        "quantity",
        "store",
        "recorded_at",
    )
    list_filter = ("recorded_at", "store")
    search_fields = ("product__name", "variation__name", "store", "notes")
