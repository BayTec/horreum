from django.contrib import admin

from .models import Location


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "code", "parent", "row", "column", "sort_order")
    list_filter = ("kind",)
    search_fields = ("name", "code", "notes")
    ordering = ("sort_order", "row", "column", "name")
