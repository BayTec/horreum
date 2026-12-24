from django.contrib import admin

from .models import HouseholdSettings


@admin.register(HouseholdSettings)
class HouseholdSettingsAdmin(admin.ModelAdmin):
    list_display = ("id", "timezone", "updated_at")
