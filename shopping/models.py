from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _


class ShoppingListItem(models.Model):
    class Source(models.TextChoices):
        MANUAL = "manual", _("Manual")
        LOW_STOCK = "low_stock", _("Low stock")
        EXPIRING = "expiring", _("Expiring")

    product = models.ForeignKey(
        "inventory.Product",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="shopping_items",
    )
    purchase_unit = models.ForeignKey(
        "inventory.ProductUnit",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="shopping_items",
    )
    name = models.CharField(max_length=160)
    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("1"),
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    unit = models.CharField(max_length=20, blank=True, default="")
    source = models.CharField(
        max_length=16,
        choices=Source.choices,
        default=Source.MANUAL,
    )
    checked = models.BooleanField(default=False, db_index=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    notes = models.CharField(max_length=240, blank=True, default="")
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="shopping_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["checked", "-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.display_name} ({self.quantity})"

    @property
    def display_name(self) -> str:
        return self.product.name if self.product_id else self.name

    @property
    def display_unit(self) -> str:
        if self.purchase_unit_id:
            return self.purchase_unit.name
        return self.product.get_unit_display() if self.product_id else self.unit
