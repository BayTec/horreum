from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy as _lazy

EXPIRING_SOON_DAYS = 7


class Category(models.Model):
    name = models.CharField(max_length=80, db_index=True)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
    )
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name_plural = _lazy("categories")

    def __str__(self) -> str:
        return self.name

    @property
    def full_path(self) -> str:
        parts = [self.name]
        seen: set[int] = set()
        if self.pk is not None:
            seen.add(self.pk)
        curr = self.parent
        while curr is not None:
            if curr.pk is not None:
                if curr.pk in seen:
                    break
                seen.add(curr.pk)
            parts.append(curr.name)
            curr = curr.parent
        return " → ".join(reversed(parts))

    def clean(self):
        super().clean()
        clean_name = (self.name or "").strip()
        if not clean_name:
            raise ValidationError({"name": _("Category name is required.")})
        self.name = clean_name

        # Prevent self-parenting and multi-hop cycles
        if self.pk is not None and self.parent_id is not None:
            if self.parent_id == self.pk:
                raise ValidationError({"parent": _("A category cannot be its own parent.")})
            seen: set[int] = {self.pk}
            curr = self.parent
            while curr is not None:
                if curr.pk in seen:
                    raise ValidationError({"parent": _("This would create a circular category hierarchy.")})
                seen.add(curr.pk)
                curr = curr.parent

        # Enforce case-insensitive sibling uniqueness under the same parent
        siblings = Category.objects.filter(parent_id=self.parent_id, name__iexact=clean_name)
        if self.pk is not None:
            siblings = siblings.exclude(pk=self.pk)
        if siblings.exists():
            raise ValidationError({"name": _("A category with this name already exists at this level.")})


class Product(models.Model):
    class Unit(models.TextChoices):
        PCS = "pcs", _lazy("pcs")
        G = "g", _lazy("g")
        KG = "kg", _lazy("kg")
        ML = "ml", _lazy("ml")
        L = "l", _lazy("L")
        PACK = "pack", _lazy("pack")
        BOTTLE = "bottle", _lazy("bottle")
        CAN = "can", _lazy("can")
        BOX = "box", _lazy("box")
        ROLL = "roll", _lazy("roll")
        BAG = "bag", _lazy("bag")
        JAR = "jar", _lazy("jar")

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
        help_text=_lazy("Optional. If set, suggests an expiry date when placing new batches."),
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


class ProductVariation(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="variations",
    )
    name = models.CharField(max_length=120, db_index=True)
    barcode = models.CharField(max_length=64, blank=True, default="", db_index=True)
    notes = models.CharField(max_length=240, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "name"],
                name="unique_product_variation_name",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def clean(self):
        super().clean()
        clean_name = (self.name or "").strip()
        if not clean_name:
            raise ValidationError({"name": _("Variation name is required.")})
        self.name = clean_name
        if self.product_id is not None:
            qs = ProductVariation.objects.filter(product_id=self.product_id, name__iexact=clean_name)
            if self.pk is not None:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError({"name": _("This variation already exists for this product.")})


class ProductUnit(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="purchase_units",
    )
    name = models.CharField(max_length=40)
    conversion_factor = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    is_default_purchase = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_default_purchase", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "name"],
                name="unique_product_unit_name",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.conversion_factor} {self.product.unit})"

    def clean(self):
        super().clean()
        clean_name = (self.name or "").strip()
        if not clean_name:
            raise ValidationError({"name": _("Unit name is required.")})
        self.name = clean_name
        if self.product_id is not None:
            if clean_name.lower() == self.product.unit.lower():
                raise ValidationError(
                    {"name": _("'%(name)s' is already this product's base unit.") % {"name": clean_name}}
                )
            qs = ProductUnit.objects.filter(product_id=self.product_id, name__iexact=clean_name)
            if self.pk is not None:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError({"name": _("A purchase unit with this name already exists.")})


class StockLot(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="lots",
    )
    variation = models.ForeignKey(
        ProductVariation,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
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
    unit_price = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text=_lazy("Optional purchase price per 1 base unit of the product."),
    )
    expires_at = models.DateField(null=True, blank=True, db_index=True)
    notes = models.CharField(max_length=240, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [models.F("expires_at").asc(nulls_last=True), "created_at", "id"]

    def __str__(self) -> str:
        loc = self.location.name if self.location_id else "Unassigned"
        label = f"{self.product.name} ({self.variation.name})" if self.variation_id else self.product.name
        return f"{label} ({self.quantity} {self.product.unit}) @ {loc}"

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

    @property
    def total_value(self) -> Decimal | None:
        if self.unit_price is None:
            return None
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"))


class StockEvent(models.Model):
    class Action(models.TextChoices):
        ADD = "add", _lazy("Placed")
        TAKE = "take", _lazy("Taken")
        MOVE = "move", _lazy("Moved")
        ADJUST = "adjust", _lazy("Adjusted")

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="events",
    )
    variation = models.ForeignKey(
        ProductVariation,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stock_events",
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


class PriceRecord(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="price_records",
    )
    variation = models.ForeignKey(
        ProductVariation,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="price_records",
    )
    purchase_unit = models.ForeignKey(
        ProductUnit,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="price_records",
    )
    unit_label = models.CharField(max_length=40, blank=True, default="")
    conversion_factor = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("1.00"),
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    base_unit_price = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        validators=[MinValueValidator(Decimal("0"))],
    )
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    store = models.CharField(max_length=120, blank=True, default="")
    notes = models.CharField(max_length=240, blank=True, default="")
    recorded_at = models.DateField(default=timezone.localdate, db_index=True)
    lot = models.ForeignKey(
        StockLot,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="price_records",
    )
    stock_event = models.ForeignKey(
        StockEvent,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="price_records",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="price_records",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-recorded_at", "-created_at", "-id"]

    def __str__(self) -> str:
        label = f"{self.product.name} ({self.variation.name})" if self.variation_id else self.product.name
        unit_text = self.unit_label or self.product.unit
        return f"{label}: {self.price} / {unit_text} ({self.recorded_at})"

    @property
    def total_spend(self) -> Decimal | None:
        if self.quantity is None:
            return None
        return (self.base_unit_price * self.quantity).quantize(Decimal("0.01"))
