from django.contrib import admin

from .models import (
    ApiToken,
    HouseholdSettings,
    NotificationDispatch,
    NotifiedLotState,
    SavedRecipe,
    UserPreference,
)


@admin.register(HouseholdSettings)
class HouseholdSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "timezone",
        "currency_code",
        "language",
        "openfoodfacts_enabled",
        "notifications_enabled",
        "ntfy_enabled",
        "webhook_enabled",
        "email_enabled",
        "ai_provider",
        "last_expiry_check_date",
        "updated_at",
    )


@admin.register(UserPreference)
class UserPreferenceAdmin(admin.ModelAdmin):
    list_display = ("user", "language", "updated_at")
    search_fields = ("user__username",)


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


@admin.register(ApiToken)
class ApiTokenAdmin(admin.ModelAdmin):
    list_display = ("name", "prefix", "user", "scope", "is_active", "last_used_at", "expires_at", "created_at")
    list_filter = ("scope", "is_active")
    search_fields = ("name", "prefix", "user__username")
    readonly_fields = ("prefix", "token_hash", "last_used_at", "created_at")


@admin.register(SavedRecipe)
class SavedRecipeAdmin(admin.ModelAdmin):
    list_display = ("title", "meal_type", "prep_minutes", "servings", "source_label", "created_by", "created_at")
    list_filter = ("meal_type",)
    search_fields = ("title", "description", "source_label")
    readonly_fields = ("created_at",)
