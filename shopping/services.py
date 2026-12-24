from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _, ngettext

from core.services import format_localized_quantity
from inventory.models import EXPIRING_SOON_DAYS, Product, ProductUnit, StockLot
from inventory.services import (
    annotate_products,
    parse_positive_decimal,
    place_stock,
)

from .models import ShoppingListItem

VALID_PRODUCT_UNITS = {choice[0] for choice in Product.Unit.choices}


@transaction.atomic
def add_shopping_item(
    *,
    name: str = "",
    product: Product | None = None,
    purchase_unit: ProductUnit | None = None,
    quantity: Decimal = Decimal("1"),
    unit: str = "",
    source: str = ShoppingListItem.Source.MANUAL,
    notes: str = "",
    user=None,
    merge_unchecked: bool = True,
) -> tuple[ShoppingListItem, bool]:
    """Add a product or ad-hoc item to the shopping list, optionally merging unchecked matches."""
    qty = parse_positive_decimal(quantity)
    clean_notes = (notes or "").strip()

    if purchase_unit is not None:
        if product is None or purchase_unit.product_id != product.pk:
            raise ValueError(_("Selected purchase unit does not belong to this product."))

    if product is not None:
        if merge_unchecked:
            existing = (
                ShoppingListItem.objects.select_for_update()
                .filter(product=product, purchase_unit=purchase_unit, checked=False)
                .first()
            )
            if existing is not None:
                existing.quantity = (existing.quantity + qty).quantize(Decimal("0.01"))
                if clean_notes and not existing.notes:
                    existing.notes = clean_notes
                existing.save(update_fields=["quantity", "notes", "updated_at"])
                return existing, False

        item = ShoppingListItem.objects.create(
            product=product,
            purchase_unit=purchase_unit,
            name=product.name[:160],
            quantity=qty,
            unit=purchase_unit.name if purchase_unit is not None else product.unit,
            source=source,
            notes=clean_notes,
            added_by=user,
        )
        return item, True

    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError(_("Enter an item name or select a product."))
    clean_unit = (unit or "").strip()[:20]

    if merge_unchecked:
        existing = (
            ShoppingListItem.objects.select_for_update()
            .filter(
                product__isnull=True,
                checked=False,
                name__iexact=clean_name,
                unit=clean_unit,
            )
            .first()
        )
        if existing is not None:
            existing.quantity = (existing.quantity + qty).quantize(Decimal("0.01"))
            if clean_notes and not existing.notes:
                existing.notes = clean_notes
            existing.save(update_fields=["quantity", "notes", "updated_at"])
            return existing, False

    item = ShoppingListItem.objects.create(
        product=None,
        name=clean_name[:160],
        quantity=qty,
        unit=clean_unit,
        source=source,
        notes=clean_notes,
        added_by=user,
    )
    return item, True


@transaction.atomic
def toggle_item_checked(*, item: ShoppingListItem) -> ShoppingListItem:
    """Toggle checked state and update checked_at timestamp."""
    locked = ShoppingListItem.objects.select_for_update().get(pk=item.pk)
    locked.checked = not locked.checked
    locked.checked_at = timezone.now() if locked.checked else None
    locked.save(update_fields=["checked", "checked_at", "updated_at"])
    return locked


@transaction.atomic
def update_item_quantity(*, item: ShoppingListItem, quantity: Decimal) -> ShoppingListItem:
    """Set a shopping list item's quantity to a positive value."""
    qty = parse_positive_decimal(quantity)
    locked = ShoppingListItem.objects.select_for_update().get(pk=item.pk)
    locked.quantity = qty
    locked.save(update_fields=["quantity", "updated_at"])
    return locked


def get_shopping_suggestions(expiring_days: int = EXPIRING_SOON_DAYS) -> list[dict]:
    """Compute live shopping suggestions from low-stock and expiring/expired inventory."""
    existing_product_ids = set(
        ShoppingListItem.objects.filter(checked=False, product_id__isnull=False)
        .values_list("product_id", flat=True)
    )

    today = timezone.localdate()
    soon_limit = today + timedelta(days=expiring_days)

    lot_stats: dict[int, dict] = {}
    for lot in StockLot.objects.only("product_id", "quantity", "expires_at"):
        stats = lot_stats.setdefault(
            lot.product_id,
            {
                "expiring_qty": Decimal("0"),
                "fresh_qty": Decimal("0"),
                "has_expired": False,
                "earliest_expiry": None,
            },
        )
        if lot.expires_at is not None and lot.expires_at <= soon_limit:
            stats["expiring_qty"] += lot.quantity
            if lot.expires_at < today:
                stats["has_expired"] = True
            if stats["earliest_expiry"] is None or lot.expires_at < stats["earliest_expiry"]:
                stats["earliest_expiry"] = lot.expires_at
        else:
            stats["fresh_qty"] += lot.quantity

    suggestions: list[dict] = []
    products = annotate_products(Product.objects.select_related("category", "default_location"))

    for product in products:
        if product.pk in existing_product_ids:
            continue

        stats = lot_stats.get(
            product.pk,
            {
                "expiring_qty": Decimal("0"),
                "fresh_qty": Decimal("0"),
                "has_expired": False,
                "earliest_expiry": None,
            },
        )
        expiring_qty = stats["expiring_qty"]
        fresh_qty = stats["fresh_qty"]
        has_expired = stats["has_expired"]

        if product.min_quantity > 0 and product.total_quantity < product.min_quantity:
            deficit = (product.min_quantity - product.total_quantity).quantize(Decimal("0.01"))
            if product.total_quantity <= 0:
                reason = _("Out of stock (min %(min)s %(unit)s)") % {
                    "min": format_localized_quantity(product.min_quantity),
                    "unit": product.get_unit_display(),
                }
                priority = (0, product.name.lower())
            else:
                reason = _("%(current)s / %(min)s %(unit)s in stock") % {
                    "current": format_localized_quantity(product.total_quantity),
                    "min": format_localized_quantity(product.min_quantity),
                    "unit": product.get_unit_display(),
                }
                priority = (1, product.name.lower())
            if expiring_qty > 0:
                suffix = _("expired batch") if has_expired else _("expiring soon")
                reason = f"{reason} · {suffix}"
            suggestions.append(
                {
                    "product": product,
                    "source": ShoppingListItem.Source.LOW_STOCK,
                    "suggested_quantity": deficit,
                    "reason": reason,
                    "priority": priority,
                }
            )
        elif expiring_qty > 0 and (
            fresh_qty <= 0 or (product.min_quantity > 0 and fresh_qty < product.min_quantity)
        ):
            if product.min_quantity > 0:
                suggested_qty = max(expiring_qty, product.min_quantity - fresh_qty)
            else:
                suggested_qty = expiring_qty
            reason = (
                _("Expired batch")
                if has_expired
                else ngettext(
                    "Expiring within %(days)d day",
                    "Expiring within %(days)d days",
                    expiring_days,
                )
                % {"days": expiring_days}
            )
            suggestions.append(
                {
                    "product": product,
                    "source": ShoppingListItem.Source.EXPIRING,
                    "suggested_quantity": suggested_qty.quantize(Decimal("0.01")),
                    "reason": reason,
                    "priority": (2 if has_expired else 3, product.name.lower()),
                }
            )

    suggestions.sort(key=lambda item: item["priority"])
    return suggestions


@transaction.atomic
def add_all_suggestions(*, user=None) -> list[ShoppingListItem]:
    """Add all currently suggested items to the shopping list."""
    added: list[ShoppingListItem] = []
    for suggestion in get_shopping_suggestions():
        item, _created = add_shopping_item(
            product=suggestion["product"],
            quantity=suggestion["suggested_quantity"],
            source=suggestion["source"],
            user=user,
        )
        added.append(item)
    return added


def clear_checked_items() -> int:
    """Delete all checked items from the shopping list."""
    deleted_count, _details = ShoppingListItem.objects.filter(checked=True).delete()
    return deleted_count


@transaction.atomic
def put_away_checked_items(*, entries: list[dict], user=None) -> dict:
    """Process checked shopping items by placing them into inventory, discarding, or keeping."""
    placed_count = 0
    discarded_count = 0
    created_products = 0

    for entry in entries:
        item: ShoppingListItem = entry["item"]
        action = entry.get("action", "keep")

        if action == "place":
            qty = parse_positive_decimal(entry.get("quantity", item.quantity))
            location = entry.get("location")
            expires_at = entry.get("expires_at")
            notes = (entry.get("notes") or "").strip()

            if item.product_id:
                product = item.product
            else:
                unit_candidate = (entry.get("unit") or item.unit or "").strip().lower()
                unit = unit_candidate if unit_candidate in VALID_PRODUCT_UNITS else Product.Unit.PCS
                product = Product.objects.create(
                    name=item.name[:160],
                    unit=unit,
                    default_location=location,
                )
                created_products += 1

            place_stock(
                product=product,
                quantity=qty,
                location=location,
                expires_at=expires_at,
                notes=notes,
                variation_name=(entry.get("variation_name") or "").strip(),
                purchase_unit=entry.get("purchase_unit"),
                price=entry.get("price"),
                price_mode=(entry.get("price_mode") or "unit"),
                store=(entry.get("store") or "").strip(),
                user=user,
            )
            item.delete()
            placed_count += 1

        elif action == "discard":
            item.delete()
            discarded_count += 1

    return {
        "placed_count": placed_count,
        "discarded_count": discarded_count,
        "created_products": created_products,
    }
