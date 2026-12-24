from django.contrib import admin

from .models import HouseholdSettings, NotificationDispatch, NotifiedLotState


@admin.register(HouseholdSettings)
class HouseholdSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "timezone",
        "currency_code",
        "openfoodfacts_enabled",
        "notifications_enabled",
        "ntfy_enabled",
        "webhook_enabled",
        "email_enabled",
        "last_expiry_check_date",
        "updated_at",
    )


@admin.register(NotificationDispatch)
class NotificationDispatchAdmin(admin.ModelAdmin):
    list_display = ("channel", "status", "is_test", "lot_count", "summary", "created_at")
    list_filter = ("channel", "status", "is_test")
    search_fields = ("summary", "error_message")
    readonly_fields = ("created_at",)


@admin.register(NotifiedLotState)
class NotifiedLotStateAdmin(admin.ModelAdmin):
    list_display = ("lot", "channel", "alert_stage", "expires_at", "last_notified_at")
    list_filter = ("channel", "alert_stage")
