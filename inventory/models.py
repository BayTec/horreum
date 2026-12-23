from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

EXPIRING_SOON_DAYS = 7


class Category(models.Model):
    name = models.CharField(max_length=80, unique=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return self.name


class Product(models.Model):
    class Unit(models.TextChoices):
        PCS = "pcs", "pcs"
        G = "g", "g"
        KG = "kg", "kg"
        ML = "ml", "ml"
        L = "l", "L"
        PACK = "pack", "pack"
        BOTTLE = "bottle", "bottle"
        CAN = "can", "can"
        BOX = "box", "box"
        ROLL = "roll", "roll"
        BAG = "bag", "bag"
        JAR = "jar", "jar"

    name = models.CharField(max_length=160, db_index=True)
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="products",
    )
    unit = models.CharField(
        max_length=20,
        choices=Unit.choices,
        default=Unit.PCS,
    )
    min_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
    )
    default_location = models.ForeignKey(
        "locations.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="default_products",
    )
    default_shelf_life_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Optional. If set, suggests an expiry date when placing new batches.",
    )
    barcode = models.CharField(max_length=64, blank=True, default="", db_index=True)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("inventory:product_detail", kwargs={"pk": self.pk})


class StockLot(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="lots",
    )
    location = models.ForeignKey(
        "locations.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stock_lots",
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    expires_at = models.DateField(null=True, blank=True, db_index=True)
    notes = models.CharField(max_length=240, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [models.F("expires_at").asc(nulls_last=True), "created_at", "id"]

    def __str__(self) -> str:
        loc = self.location.name if self.location_id else "Unassigned"
        return f"{self.product.name} ({self.quantity} {self.product.unit}) @ {loc}"

    @property
    def days_until_expiry(self) -> int | None:
        if self.expires_at is None:
            return None
        return (self.expires_at - timezone.localdate()).days

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and self.expires_at < timezone.localdate()

    @property
    def is_expiring_soon(self) -> bool:
        days = self.days_until_expiry
        return days is not None and 0 <= days <= EXPIRING_SOON_DAYS

    @property
    def expiry_status(self) -> str:
        if self.expires_at is None:
            return "none"
        if self.is_expired:
            return "expired"
        if self.is_expiring_soon:
            return "expiring"
        return "ok"


class StockEvent(models.Model):
    class Action(models.TextChoices):
        ADD = "add", "Placed"
        TAKE = "take", "Taken"
        MOVE = "move", "Moved"
        ADJUST = "adjust", "Adjusted"

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="events",
    )
    location = models.ForeignKey(
        "locations.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stock_events",
    )
    from_location = models.ForeignKey(
        "locations.Location",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stock_events_from",
    )
    lot = models.ForeignKey(
        StockLot,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="events",
    )
    action = models.CharField(max_length=16, choices=Action.choices)
    delta = models.DecimalField(max_digits=10, decimal_places=2)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stock_events",
    )
    undo_payload = models.JSONField(default=dict, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.get_action_display()} {self.delta} {self.product.unit} · {self.product.name}"

    @property
    def is_undone(self) -> bool:
        return self.undone_at is not None
