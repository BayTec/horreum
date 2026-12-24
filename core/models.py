from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class HouseholdSettings(models.Model):
    class NtfyPriority(models.TextChoices):
        MIN = "min", "Min"
        LOW = "low", "Low"
        DEFAULT = "default", "Default"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    timezone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="IANA timezone name for displaying dates and times.",
    )
    currency_code = models.CharField(
        max_length=8,
        blank=True,
        default="EUR",
        help_text="ISO currency code for displaying recorded prices.",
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

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Household settings"
        verbose_name_plural = "Household settings"

    def __str__(self) -> str:
        return self.timezone or "Default"


class NotificationDispatch(models.Model):
    class Channel(models.TextChoices):
        NTFY = "ntfy", "ntfy"
        WEBHOOK = "webhook", "Webhook"
        EMAIL = "email", "Email"

    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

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
        EXPIRING = "expiring", "Expiring"
        EXPIRED = "expired", "Expired"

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
