from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class HouseholdSettings(models.Model):
    class NtfyPriority(models.TextChoices):
        MIN = "min", _("Min")
        LOW = "low", _("Low")
        DEFAULT = "default", _("Default")
        HIGH = "high", _("High")
        URGENT = "urgent", _("Urgent")

    class AiProvider(models.TextChoices):
        DISABLED = "disabled", _("Disabled (local matcher only)")
        OPENAI_COMPATIBLE = "openai_compatible", _("OpenAI-compatible (OpenAI, Ollama, OpenRouter)")
        ANTHROPIC = "anthropic", _("Anthropic Claude")

    timezone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=_("IANA timezone name for displaying dates and times."),
    )
    currency_code = models.CharField(
        max_length=8,
        blank=True,
        default="EUR",
        help_text=_("ISO currency code for displaying recorded prices."),
    )
    language = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text=_("Default UI language for the household."),
    )
    openfoodfacts_enabled = models.BooleanField(default=True)

    # Expiration notification schedule & rules
    notifications_enabled = models.BooleanField(default=False)
    notify_days_before = models.PositiveIntegerField(
        default=7,
        validators=[MinValueValidator(0), MaxValueValidator(365)],
    )
    notify_include_expired = models.BooleanField(default=True)
    notify_check_hour = models.PositiveSmallIntegerField(
        default=8,
        validators=[MinValueValidator(0), MaxValueValidator(23)],
    )
    notify_cooldown_days = models.PositiveIntegerField(
        default=3,
        validators=[MinValueValidator(1), MaxValueValidator(30)],
    )
    last_expiry_check_date = models.DateField(null=True, blank=True)

    # ntfy
    ntfy_enabled = models.BooleanField(default=False)
    ntfy_url = models.CharField(max_length=500, blank=True, default="")
    ntfy_token = models.CharField(max_length=255, blank=True, default="")
    ntfy_priority = models.CharField(
        max_length=16,
        choices=NtfyPriority.choices,
        default=NtfyPriority.DEFAULT,
    )

    # Webhook
    webhook_enabled = models.BooleanField(default=False)
    webhook_url = models.CharField(max_length=500, blank=True, default="")
    webhook_secret = models.CharField(max_length=255, blank=True, default="")

    # Email / SMTP
    email_enabled = models.BooleanField(default=False)
    email_recipients = models.CharField(max_length=500, blank=True, default="")
    smtp_host = models.CharField(max_length=255, blank=True, default="")
    smtp_port = models.PositiveIntegerField(
        default=587,
        validators=[MinValueValidator(1), MaxValueValidator(65535)],
    )
    smtp_username = models.CharField(max_length=255, blank=True, default="")
    smtp_password = models.CharField(max_length=255, blank=True, default="")
    smtp_use_tls = models.BooleanField(default=True)
    smtp_use_ssl = models.BooleanField(default=False)
    smtp_from_email = models.CharField(max_length=255, blank=True, default="")

    # AI meal suggestion provider
    ai_provider = models.CharField(
        max_length=32,
        choices=AiProvider.choices,
        default=AiProvider.DISABLED,
    )
    ai_base_url = models.CharField(max_length=500, blank=True, default="")
    ai_api_key = models.CharField(max_length=255, blank=True, default="")
    ai_model = models.CharField(max_length=120, blank=True, default="")
    ai_dietary_notes = models.CharField(max_length=300, blank=True, default="")

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Household settings")
        verbose_name_plural = _("Household settings")

    def __str__(self) -> str:
        return self.timezone or "Default"


class UserPreference(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="horreum_preference",
    )
    language = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text=_("Optional personal UI language override. Leave blank to use the household default."),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("User preference")
        verbose_name_plural = _("User preferences")

    def __str__(self) -> str:
        return f"{self.user} ({self.language or 'default'})"


class NotificationDispatch(models.Model):
    class Channel(models.TextChoices):
        NTFY = "ntfy", "ntfy"
        WEBHOOK = "webhook", _("Webhook")
        EMAIL = "email", _("Email")

    class Status(models.TextChoices):
        SENT = "sent", _("Sent")
        FAILED = "failed", _("Failed")

    channel = models.CharField(max_length=16, choices=Channel.choices)
    status = models.CharField(max_length=16, choices=Status.choices)
    is_test = models.BooleanField(default=False)
    lot_count = models.PositiveIntegerField(default=0)
    summary = models.CharField(max_length=240, blank=True, default="")
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        label = "Test " if self.is_test else ""
        return f"{label}{self.get_channel_display()} · {self.get_status_display()}"


class NotifiedLotState(models.Model):
    class AlertStage(models.TextChoices):
        EXPIRING = "expiring", _("Expiring")
        EXPIRED = "expired", _("Expired")

    lot = models.ForeignKey(
        "inventory.StockLot",
        on_delete=models.CASCADE,
        related_name="notification_states",
    )
    channel = models.CharField(max_length=16, choices=NotificationDispatch.Channel.choices)
    alert_stage = models.CharField(max_length=16, choices=AlertStage.choices)
    expires_at = models.DateField()
    last_notified_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["lot", "channel"],
                name="unique_notified_lot_channel",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.lot_id} · {self.channel} ({self.alert_stage})"


class ApiToken(models.Model):
    class Scope(models.TextChoices):
        READ = "read", _("Read only")
        READ_WRITE = "read_write", _("Read & write")

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_tokens",
    )
    name = models.CharField(max_length=100)
    prefix = models.CharField(max_length=16, db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)
    scope = models.CharField(
        max_length=16,
        choices=Scope.choices,
        default=Scope.READ_WRITE,
    )
    is_active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = _("API token")
        verbose_name_plural = _("API tokens")

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}…)"

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= timezone.now()

    @property
    def is_usable(self) -> bool:
        return self.is_active and not self.is_expired


class SavedRecipe(models.Model):
    title = models.CharField(max_length=160)
    description = models.TextField(blank=True, default="")
    meal_type = models.CharField(max_length=32, blank=True, default="")
    prep_minutes = models.PositiveIntegerField(null=True, blank=True)
    servings = models.PositiveSmallIntegerField(default=2)
    ingredients_have = models.JSONField(default=list, blank=True)
    ingredients_missing = models.JSONField(default=list, blank=True)
    expiring_used = models.JSONField(default=list, blank=True)
    steps = models.JSONField(default=list, blank=True)
    source_label = models.CharField(max_length=120, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="saved_recipes",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = _("Saved recipe")
        verbose_name_plural = _("Saved recipes")

    def __str__(self) -> str:
        return self.title
