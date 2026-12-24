from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Count, DecimalField, Exists, F, Min, OuterRef, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext as _

from core.services import format_localized_quantity
from locations.models import Location
from locations.services import get_descendant_ids

from .models import (
    EXPIRING_SOON_DAYS,
    Category,
    PriceRecord,
    Product,
    ProductUnit,
    ProductVariation,
    StockEvent,
    StockLot,
)

_UNSET = object()


def format_quantity(value) -> str:
    """Format a Decimal quantity without trailing fractional zeros."""
    if value is None:
        return "0"
    if not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return str(value)
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def parse_positive_decimal(raw, default: Decimal | None = None) -> Decimal:
    """Parse a positive Decimal from form/request input."""
    text = ("" if raw is None else str(raw)).strip().replace(",", ".")
    if not text:
        if default is not None:
            return default
        raise ValueError(_("Please enter a quantity greater than zero."))
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(_("Please enter a valid number.")) from exc
    if value <= 0:
        raise ValueError(_("Quantity must be greater than zero."))
    return value.quantize(Decimal("0.01"))


def parse_non_negative_decimal(raw) -> Decimal:
    """Parse a non-negative Decimal from form/request input."""
    text = ("" if raw is None else str(raw)).strip().replace(",", ".")
    if not text:
        raise ValueError(_("Please enter a quantity of 0 or more."))
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(_("Please enter a valid number.")) from exc
    if value < 0:
        raise ValueError(_("Quantity cannot be negative."))
    return value.quantize(Decimal("0.01"))


def parse_price(raw) -> Decimal:
    """Parse a positive monetary price (2 decimal places)."""
    text = ("" if raw is None else str(raw)).strip().replace(",", ".")
    if not text:
        raise ValueError(_("Please enter a price."))
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(_("Please enter a valid price.")) from exc
    if value <= 0:
        raise ValueError(_("Price must be greater than zero."))
    return value.quantize(Decimal("0.01"))


def parse_optional_price(raw) -> Decimal | None:
    """Parse an optional positive monetary price (blank -> None)."""
    text = ("" if raw is None else str(raw)).strip()
    if not text:
        return None
    return parse_price(text)


def parse_optional_unit_price(raw) -> Decimal | None:
    """Parse an optional non-negative per-base-unit price (4 decimal places, blank -> None)."""
    text = ("" if raw is None else str(raw)).strip().replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(_("Please enter a valid price.")) from exc
    if value < 0:
        raise ValueError(_("Price cannot be negative."))
    return value.quantize(Decimal("0.0001"))


def _parse_stored_unit_price(raw) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw)).quantize(Decimal("0.0001"))
    except (InvalidOperation, ValueError):
        return None


def _weighted_avg_unit_price(
    qty_a: Decimal,
    price_a: Decimal | None,
    qty_b: Decimal,
    price_b: Decimal | None,
) -> Decimal | None:
    if price_b is None:
        return price_a
    if price_a is None:
        return price_b
    total_qty = qty_a + qty_b
    if total_qty <= 0:
        return price_b
    return ((qty_a * price_a + qty_b * price_b) / total_qty).quantize(Decimal("0.0001"))


@transaction.atomic
def record_price(
    *,
    product: Product,
    price,
    purchase_unit: ProductUnit | None = None,
    variation: ProductVariation | None = None,
    variation_name: str = "",
    quantity=None,
    store: str = "",
    notes: str = "",
    recorded_at: date | None = None,
    lot: StockLot | None = None,
    stock_event: StockEvent | None = None,
    base_unit_price_override: Decimal | None = None,
    user=None,
) -> PriceRecord:
    """Record a purchase price observation for a product (optionally per pack unit and variation)."""
    parsed_price = parse_price(price)

    if purchase_unit is not None and purchase_unit.product_id != product.pk:
        raise ValueError(_("Selected purchase unit does not belong to this product."))

    if variation is not None:
        if variation.product_id != product.pk:
            raise ValueError(_("Selected variation does not belong to this product."))
        resolved_variation = variation
    else:
        resolved_variation = resolve_product_variation(product, variation_name)

    parsed_qty = None
    if quantity not in (None, ""):
        parsed_qty = parse_positive_decimal(quantity)

    factor = purchase_unit.conversion_factor if purchase_unit is not None else Decimal("1.00")
    unit_label = purchase_unit.name if purchase_unit is not None else product.unit
    if base_unit_price_override is not None:
        base_unit_price = base_unit_price_override.quantize(Decimal("0.0001"))
    else:
        base_unit_price = (parsed_price / factor).quantize(Decimal("0.0001"))

    return PriceRecord.objects.create(
        product=product,
        variation=resolved_variation,
        purchase_unit=purchase_unit,
        unit_label=unit_label[:40],
        conversion_factor=factor,
        price=parsed_price,
        base_unit_price=base_unit_price,
        quantity=parsed_qty,
        store=(store or "").strip()[:120],
        notes=(notes or "").strip()[:240],
        recorded_at=recorded_at or timezone.localdate(),
        lot=lot,
        stock_event=stock_event,
        user=user,
    )


@transaction.atomic
def delete_price_record(*, price_record: PriceRecord) -> None:
    """Delete a recorded price entry."""
    price_record.delete()


def _date_to_iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso_to_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value)


def _resolve_location_id(location_id: int | None) -> int | None:
    if location_id and Location.objects.filter(pk=location_id).exists():
        return location_id
    return None


def _resolve_variation_id(variation_id: int | None) -> int | None:
    if variation_id and ProductVariation.objects.filter(pk=variation_id).exists():
        return variation_id
    return None


def build_category_tree(categories: list[Category] | None = None) -> list[dict]:
    """Build a nested category tree from a single query, ordered by sort_order then name."""
    items = list(categories) if categories is not None else list(Category.objects.all())
    children_by_parent: dict[int | None, list[Category]] = {}
    by_id = {cat.pk: cat for cat in items}

    for cat in items:
        parent_key = cat.parent_id if cat.parent_id in by_id else None
        children_by_parent.setdefault(parent_key, []).append(cat)

    def build_node(cat: Category, depth: int, visited: set[int]) -> dict:
        visited.add(cat.pk)
        child_nodes = []
        descendant_count = 0
        for child in children_by_parent.get(cat.pk, []):
            if child.pk in visited:
                continue
            node = build_node(child, depth + 1, visited)
            child_nodes.append(node)
            descendant_count += 1 + node["descendant_count"]
        visited.discard(cat.pk)
        return {
            "category": cat,
            "children": child_nodes,
            "depth": depth,
            "descendant_count": descendant_count,
        }

    roots = []
    for root_cat in children_by_parent.get(None, []):
        roots.append(build_node(root_cat, 0, set()))
    return roots


def flatten_category_tree(tree_nodes: list[dict]) -> list[dict]:
    """Flatten nested category tree nodes into depth-annotated rows."""
    rows: list[dict] = []

    def walk(nodes: list[dict]):
        for node in nodes:
            rows.append(
                {
                    "category": node["category"],
                    "depth": node["depth"],
                    "descendant_count": node["descendant_count"],
                    "has_children": bool(node["children"]),
                }
            )
            walk(node["children"])

    walk(tree_nodes)
    return rows


def get_category_descendants(category: Category, include_self: bool = True) -> list[Category]:
    """Return descendants of a category in tree display order using one query."""
    all_categories = list(Category.objects.all())
    children_by_parent: dict[int | None, list[Category]] = {}
    for cat in all_categories:
        children_by_parent.setdefault(cat.parent_id, []).append(cat)

    result: list[Category] = []
    visited: set[int] = set()

    def walk(node: Category):
        if node.pk in visited:
            return
        visited.add(node.pk)
        for child in children_by_parent.get(node.pk, []):
            result.append(child)
            walk(child)

    if include_self:
        result.append(category)
    walk(category)
    return result


def get_category_descendant_ids(category: Category, include_self: bool = True) -> set[int]:
    return {cat.pk for cat in get_category_descendants(category, include_self=include_self)}


def resolve_product_variation(
    product: Product,
    variation_name: str | None,
    barcode: str = "",
) -> ProductVariation | None:
    """Return an existing case-insensitive variation for product, or create it if non-empty."""
    clean = (variation_name or "").strip()
    if not clean:
        return None
    clean_barcode = "".join(ch for ch in (barcode or "").strip() if ch not in (" ", "-"))[:64]
    existing = ProductVariation.objects.filter(product=product, name__iexact=clean).first()
    if existing is not None:
        if clean_barcode and not existing.barcode:
            existing.barcode = clean_barcode
            existing.save(update_fields=["barcode"])
        return existing
    return ProductVariation.objects.create(product=product, name=clean[:120], barcode=clean_barcode)


@transaction.atomic
def create_product_unit(
    *,
    product: Product,
    name: str,
    conversion_factor,
    is_default_purchase: bool = False,
) -> ProductUnit:
    """Create a purchase/pack unit for a product converting to its base tracking unit."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError(_("Enter a unit name (e.g. box, crate, 6-pack)."))
    if len(clean_name) > 40:
        raise ValueError(_("Unit name must be 40 characters or fewer."))
    if clean_name.lower() == product.unit.lower():
        raise ValueError(_("'%(name)s' is already this product's base unit.") % {"name": clean_name})
    if ProductUnit.objects.filter(product=product, name__iexact=clean_name).exists():
        raise ValueError(
            _("Purchase unit '%(unit)s' already exists for %(product)s.")
            % {"unit": clean_name, "product": product.name}
        )

    factor = parse_positive_decimal(conversion_factor)
    if is_default_purchase:
        ProductUnit.objects.filter(product=product, is_default_purchase=True).update(
            is_default_purchase=False
        )
    return ProductUnit.objects.create(
        product=product,
        name=clean_name,
        conversion_factor=factor,
        is_default_purchase=bool(is_default_purchase),
    )


@transaction.atomic
def set_default_product_unit(*, product_unit: ProductUnit) -> ProductUnit:
    """Mark one purchase unit as the default purchase unit for its product."""
    locked = ProductUnit.objects.select_for_update().select_related("product").get(pk=product_unit.pk)
    ProductUnit.objects.filter(product=locked.product, is_default_purchase=True).exclude(
        pk=locked.pk
    ).update(is_default_purchase=False)
    if not locked.is_default_purchase:
        locked.is_default_purchase = True
        locked.save(update_fields=["is_default_purchase"])
    return locked


def convert_to_base_quantity(
    *,
    product: Product,
    quantity,
    purchase_unit: ProductUnit | None = None,
) -> Decimal:
    """Convert an entered quantity (optionally in a purchase unit) into the product's base unit."""
    qty = parse_positive_decimal(quantity)
    if purchase_unit is None:
        return qty
    if purchase_unit.product_id != product.pk:
        raise ValueError(_("Selected purchase unit does not belong to this product."))
    return (qty * purchase_unit.conversion_factor).quantize(Decimal("0.01"))


@transaction.atomic
def place_stock(
    *,
    product: Product,
    quantity: Decimal,
    location: Location | None = None,
    expires_at: date | None = None,
    notes: str = "",
    variation: ProductVariation | None = None,
    variation_name: str = "",
    purchase_unit: ProductUnit | None = None,
    price=None,
    price_mode: str = "unit",
    store: str = "",
    price_recorded_at: date | None = None,
    user=None,
    merge_existing: bool = True,
) -> tuple[StockLot, StockEvent]:
    """Place stock for a product into a location, optionally merging matching lots."""
    entered_qty = parse_positive_decimal(quantity)
    base_qty = convert_to_base_quantity(
        product=product,
        quantity=entered_qty,
        purchase_unit=purchase_unit,
    )
    clean_price_mode = (price_mode or "unit").strip().lower()
    if clean_price_mode not in ("unit", "total"):
        raise ValueError(_("Invalid price mode."))
    parsed_price = parse_optional_price(price)
    factor = purchase_unit.conversion_factor if purchase_unit is not None else Decimal("1.00")
    base_unit_price: Decimal | None = None
    recorded_unit_price: Decimal | None = None
    if parsed_price is not None:
        if clean_price_mode == "total":
            base_unit_price = (parsed_price / base_qty).quantize(Decimal("0.0001"))
            recorded_unit_price = max(
                Decimal("0.01"),
                (parsed_price / entered_qty).quantize(Decimal("0.01")),
            )
        else:
            base_unit_price = (parsed_price / factor).quantize(Decimal("0.0001"))
            recorded_unit_price = parsed_price
    clean_notes = (notes or "").strip()

    if variation is not None:
        if variation.product_id != product.pk:
            raise ValueError(_("Selected variation does not belong to this product."))
        resolved_variation = variation
    else:
        resolved_variation = resolve_product_variation(product, variation_name)

    lot = None
    created = True
    prev_unit_price: Decimal | None = None
    if merge_existing:
        lot = (
            StockLot.objects.select_for_update()
            .filter(
                product=product,
                location=location,
                variation=resolved_variation,
                expires_at=expires_at,
                notes=clean_notes,
            )
            .first()
        )
        if lot is not None:
            prev_qty = lot.quantity
            prev_unit_price = lot.unit_price
            lot.quantity = (prev_qty + base_qty).quantize(Decimal("0.01"))
            update_fields = ["quantity", "updated_at"]
            if base_unit_price is not None:
                lot.unit_price = _weighted_avg_unit_price(
                    prev_qty, prev_unit_price, base_qty, base_unit_price
                )
                update_fields.append("unit_price")
            lot.save(update_fields=update_fields)
            created = False

    if lot is None:
        lot = StockLot.objects.create(
            product=product,
            variation=resolved_variation,
            location=location,
            quantity=base_qty,
            unit_price=base_unit_price,
            expires_at=expires_at,
            notes=clean_notes,
        )

    undo_payload = {
        "lot_id": lot.pk,
        "created": created,
        "added_qty": str(base_qty),
        "entered_qty": str(entered_qty),
        "purchase_unit_name": purchase_unit.name if purchase_unit is not None else "",
        "variation_id": resolved_variation.pk if resolved_variation is not None else None,
        "location_id": location.pk if location else None,
        "expires_at": _date_to_iso(expires_at),
        "notes": clean_notes,
        "prev_unit_price": str(prev_unit_price) if prev_unit_price is not None else None,
    }
    event = StockEvent.objects.create(
        product=product,
        variation=resolved_variation,
        location=location,
        lot=lot,
        action=StockEvent.Action.ADD,
        delta=base_qty,
        user=user,
        undo_payload=undo_payload,
    )

    if parsed_price is not None:
        price_rec = record_price(
            product=product,
            price=recorded_unit_price,
            purchase_unit=purchase_unit,
            variation=resolved_variation,
            quantity=base_qty,
            store=store,
            notes=clean_notes,
            recorded_at=price_recorded_at,
            lot=lot,
            stock_event=event,
            base_unit_price_override=base_unit_price,
            user=user,
        )
        event.undo_payload["price_record_id"] = price_rec.pk
        event.save(update_fields=["undo_payload"])

    return lot, event


@transaction.atomic
def take_stock(
    *,
    lot: StockLot,
    quantity: Decimal = Decimal("1"),
    user=None,
) -> tuple[StockLot | None, StockEvent]:
    """Take quantity from a stock lot, deleting the lot if depleted."""
    req_qty = parse_positive_decimal(quantity)
    locked = (
        StockLot.objects.select_for_update()
        .select_related("product", "location", "variation")
        .get(pk=lot.pk)
    )

    prev_qty = locked.quantity
    actual = min(prev_qty, req_qty).quantize(Decimal("0.01"))
    location = locked.location
    product = locked.product
    variation = locked.variation
    variation_id = locked.variation_id
    expires_at_iso = _date_to_iso(locked.expires_at)
    notes = locked.notes
    unit_price = locked.unit_price
    lot_id = locked.pk

    if actual >= prev_qty:
        locked.delete()
        remaining_lot = None
        deleted = True
    else:
        locked.quantity = (prev_qty - actual).quantize(Decimal("0.01"))
        locked.save(update_fields=["quantity", "updated_at"])
        remaining_lot = locked
        deleted = False

    event = StockEvent.objects.create(
        product=product,
        variation=variation,
        location=location,
        lot=remaining_lot,
        action=StockEvent.Action.TAKE,
        delta=-actual,
        user=user,
        undo_payload={
            "lot_id": lot_id,
            "deleted": deleted,
            "prev_qty": str(prev_qty),
            "taken_qty": str(actual),
            "variation_id": variation_id,
            "location_id": location.pk if location else None,
            "expires_at": expires_at_iso,
            "notes": notes,
            "unit_price": str(unit_price) if unit_price is not None else None,
        },
    )
    return remaining_lot, event


@transaction.atomic
def move_lot(
    *,
    lot: StockLot,
    target_location: Location | None,
    quantity: Decimal | None = None,
    user=None,
) -> tuple[StockLot, StockEvent]:
    """Move all or part of a stock lot to another location (or unassigned)."""
    source = (
        StockLot.objects.select_for_update()
        .select_related("product", "location", "variation")
        .get(pk=lot.pk)
    )
    target_id = target_location.pk if target_location is not None else None
    source_loc_id = source.location_id

    if target_id == source_loc_id:
        raise ValueError(_("Choose a different destination location."))

    if quantity is None:
        move_qty = source.quantity
    else:
        req_qty = parse_positive_decimal(quantity)
        move_qty = min(source.quantity, req_qty).quantize(Decimal("0.01"))

    if move_qty <= 0:
        raise ValueError(_("Move quantity must be greater than zero."))

    old_location = source.location
    product = source.product
    variation = source.variation
    variation_id = source.variation_id
    expires_at = source.expires_at
    expires_at_iso = _date_to_iso(expires_at)
    notes = source.notes
    source_unit_price = source.unit_price
    source_lot_id = source.pk
    is_full_move = move_qty >= source.quantity

    existing_target = (
        StockLot.objects.select_for_update()
        .filter(
            product=product,
            location=target_location,
            variation=variation,
            expires_at=expires_at,
            notes=notes,
        )
        .exclude(pk=source.pk)
        .first()
    )

    if is_full_move and existing_target is None:
        source.location = target_location
        source.save(update_fields=["location", "updated_at"])
        dest_lot = source
        undo_payload = {
            "mode": "relocate",
            "lot_id": source_lot_id,
            "qty": str(move_qty),
            "variation_id": variation_id,
            "from_location_id": source_loc_id,
            "to_location_id": target_id,
            "expires_at": expires_at_iso,
            "notes": notes,
            "unit_price": str(source_unit_price) if source_unit_price is not None else None,
        }
    else:
        if is_full_move:
            source.delete()
            source_deleted = True
        else:
            source.quantity = (source.quantity - move_qty).quantize(Decimal("0.01"))
            source.save(update_fields=["quantity", "updated_at"])
            source_deleted = False

        prev_target_unit_price: Decimal | None = None
        if existing_target is not None:
            prev_target_qty = existing_target.quantity
            prev_target_unit_price = existing_target.unit_price
            existing_target.quantity = (prev_target_qty + move_qty).quantize(Decimal("0.01"))
            update_fields = ["quantity", "updated_at"]
            if source_unit_price is not None:
                existing_target.unit_price = _weighted_avg_unit_price(
                    prev_target_qty, prev_target_unit_price, move_qty, source_unit_price
                )
                update_fields.append("unit_price")
            existing_target.save(update_fields=update_fields)
            dest_lot = existing_target
            target_created = False
        else:
            dest_lot = StockLot.objects.create(
                product=product,
                variation=variation,
                location=target_location,
                quantity=move_qty,
                unit_price=source_unit_price,
                expires_at=expires_at,
                notes=notes,
            )
            target_created = True

        undo_payload = {
            "mode": "split_or_merge",
            "source_lot_id": source_lot_id,
            "source_deleted": source_deleted,
            "target_lot_id": dest_lot.pk,
            "target_created": target_created,
            "qty": str(move_qty),
            "variation_id": variation_id,
            "from_location_id": source_loc_id,
            "to_location_id": target_id,
            "expires_at": expires_at_iso,
            "notes": notes,
            "unit_price": str(source_unit_price) if source_unit_price is not None else None,
            "prev_target_unit_price": (
                str(prev_target_unit_price) if prev_target_unit_price is not None else None
            ),
        }

    event = StockEvent.objects.create(
        product=product,
        variation=variation,
        location=target_location,
        from_location=old_location,
        lot=dest_lot,
        action=StockEvent.Action.MOVE,
        delta=move_qty,
        user=user,
        undo_payload=undo_payload,
    )
    return dest_lot, event


@transaction.atomic
def adjust_lot(
    *,
    lot: StockLot,
    new_quantity: Decimal,
    expires_at=_UNSET,
    notes=_UNSET,
    variation=_UNSET,
    variation_name=_UNSET,
    unit_price=_UNSET,
    user=None,
) -> tuple[StockLot | None, StockEvent]:
    """Adjust a stock lot's quantity, optional expiry date, variation, unit price, and notes."""
    qty = parse_non_negative_decimal(new_quantity)
    locked = (
        StockLot.objects.select_for_update()
        .select_related("product", "location", "variation")
        .get(pk=lot.pk)
    )

    prev_qty = locked.quantity
    prev_expires_at = locked.expires_at
    prev_notes = locked.notes
    prev_variation = locked.variation
    prev_variation_id = locked.variation_id
    prev_unit_price = locked.unit_price
    location = locked.location
    product = locked.product
    lot_id = locked.pk

    next_expires = prev_expires_at if expires_at is _UNSET else expires_at
    next_notes = prev_notes if notes is _UNSET else (notes or "").strip()
    if unit_price is _UNSET:
        next_unit_price = prev_unit_price
    else:
        next_unit_price = parse_optional_unit_price(unit_price)

    if variation_name is not _UNSET:
        next_variation = resolve_product_variation(product, variation_name)
    elif variation is not _UNSET:
        if variation is not None and variation.product_id != product.pk:
            raise ValueError(_("Selected variation does not belong to this product."))
        next_variation = variation
    else:
        next_variation = prev_variation

    if qty == 0:
        locked.delete()
        remaining = None
        deleted = True
    else:
        locked.quantity = qty
        locked.expires_at = next_expires
        locked.notes = next_notes
        locked.variation = next_variation
        locked.unit_price = next_unit_price
        locked.save(
            update_fields=["quantity", "expires_at", "notes", "variation", "unit_price", "updated_at"]
        )
        remaining = locked
        deleted = False

    event = StockEvent.objects.create(
        product=product,
        variation=next_variation,
        location=location,
        lot=remaining,
        action=StockEvent.Action.ADJUST,
        delta=(qty - prev_qty).quantize(Decimal("0.01")),
        user=user,
        undo_payload={
            "lot_id": lot_id,
            "deleted": deleted,
            "prev_qty": str(prev_qty),
            "new_qty": str(qty),
            "prev_expires_at": _date_to_iso(prev_expires_at),
            "prev_notes": prev_notes,
            "prev_variation_id": prev_variation_id,
            "prev_unit_price": str(prev_unit_price) if prev_unit_price is not None else None,
            "location_id": location.pk if location else None,
        },
    )
    return remaining, event


@transaction.atomic
def undo_event(*, event: StockEvent, user=None) -> str:
    """Undo a previously recorded StockEvent."""
    locked = StockEvent.objects.select_for_update().select_related("product").get(pk=event.pk)
    if locked.undone_at is not None:
        raise ValueError(_("This action has already been undone."))

    payload = locked.undo_payload or {}
    product = locked.product
    unit = product.get_unit_display()

    if locked.action == StockEvent.Action.ADD:
        lot_id = payload.get("lot_id")
        added_qty = Decimal(str(payload.get("added_qty", locked.delta)))
        created = bool(payload.get("created", False))
        price_record_id = payload.get("price_record_id")
        if price_record_id:
            PriceRecord.objects.filter(pk=price_record_id).delete()
        lot = StockLot.objects.select_for_update().filter(pk=lot_id).first() if lot_id else None
        if lot is not None:
            if created and lot.quantity <= added_qty:
                if locked.lot_id == lot.pk:
                    locked.lot = None
                lot.delete()
            else:
                new_qty = (lot.quantity - added_qty).quantize(Decimal("0.01"))
                if new_qty <= 0:
                    if locked.lot_id == lot.pk:
                        locked.lot = None
                    lot.delete()
                else:
                    lot.quantity = new_qty
                    update_fields = ["quantity", "updated_at"]
                    if "prev_unit_price" in payload:
                        lot.unit_price = _parse_stored_unit_price(payload.get("prev_unit_price"))
                        update_fields.append("unit_price")
                    lot.save(update_fields=update_fields)
        msg = _("Undid adding %(qty)s %(unit)s of %(product)s.") % {
            "qty": format_localized_quantity(added_qty),
            "unit": unit,
            "product": product.name,
        }

    elif locked.action == StockEvent.Action.TAKE:
        lot_id = payload.get("lot_id")
        taken_qty = Decimal(str(payload.get("taken_qty", abs(locked.delta))))
        prev_qty = Decimal(str(payload.get("prev_qty", taken_qty)))
        loc_id = _resolve_location_id(payload.get("location_id"))
        variation_id = _resolve_variation_id(payload.get("variation_id"))
        expires_at = _iso_to_date(payload.get("expires_at"))
        notes = payload.get("notes", "")
        unit_price = _parse_stored_unit_price(payload.get("unit_price"))
        deleted = bool(payload.get("deleted", False))

        lot = (
            StockLot.objects.select_for_update().filter(pk=lot_id).first()
            if (lot_id and not deleted)
            else None
        )
        if lot is not None:
            lot.quantity = (lot.quantity + taken_qty).quantize(Decimal("0.01"))
            lot.save(update_fields=["quantity", "updated_at"])
        else:
            restore_qty = prev_qty if deleted else taken_qty
            restored = StockLot.objects.create(
                product=product,
                variation_id=variation_id,
                location_id=loc_id,
                quantity=restore_qty,
                unit_price=unit_price,
                expires_at=expires_at,
                notes=notes,
            )
            locked.lot = restored
        msg = _("Restored %(qty)s %(unit)s of %(product)s.") % {
            "qty": format_localized_quantity(taken_qty),
            "unit": unit,
            "product": product.name,
        }

    elif locked.action == StockEvent.Action.MOVE:
        mode = payload.get("mode", "relocate")
        qty = Decimal(str(payload.get("qty", locked.delta)))
        from_loc_id = _resolve_location_id(payload.get("from_location_id"))
        expires_at = _iso_to_date(payload.get("expires_at"))
        notes = payload.get("notes", "")
        source_unit_price = _parse_stored_unit_price(payload.get("unit_price"))

        if mode == "relocate":
            lot_id = payload.get("lot_id") or locked.lot_id
            lot = StockLot.objects.select_for_update().filter(pk=lot_id).first() if lot_id else None
            if lot is not None:
                lot.location_id = from_loc_id
                lot.save(update_fields=["location_id", "updated_at"])
        else:
            target_lot_id = payload.get("target_lot_id")
            target_created = bool(payload.get("target_created", False))
            source_lot_id = payload.get("source_lot_id")
            source_deleted = bool(payload.get("source_deleted", False))

            target_lot = (
                StockLot.objects.select_for_update().filter(pk=target_lot_id).first()
                if target_lot_id
                else None
            )
            if target_lot is not None:
                if target_created and target_lot.quantity <= qty:
                    if locked.lot_id == target_lot.pk:
                        locked.lot = None
                    target_lot.delete()
                else:
                    remaining = (target_lot.quantity - qty).quantize(Decimal("0.01"))
                    if remaining <= 0:
                        if locked.lot_id == target_lot.pk:
                            locked.lot = None
                        target_lot.delete()
                    else:
                        target_lot.quantity = remaining
                        update_fields = ["quantity", "updated_at"]
                        if "prev_target_unit_price" in payload:
                            target_lot.unit_price = _parse_stored_unit_price(
                                payload.get("prev_target_unit_price")
                            )
                            update_fields.append("unit_price")
                        target_lot.save(update_fields=update_fields)

            source_lot = (
                StockLot.objects.select_for_update().filter(pk=source_lot_id).first()
                if (source_lot_id and not source_deleted)
                else None
            )
            if source_lot is not None:
                source_lot.quantity = (source_lot.quantity + qty).quantize(Decimal("0.01"))
                source_lot.save(update_fields=["quantity", "updated_at"])
                locked.lot = source_lot
            else:
                variation_id = _resolve_variation_id(payload.get("variation_id"))
                restored_source = StockLot.objects.create(
                    product=product,
                    variation_id=variation_id,
                    location_id=from_loc_id,
                    quantity=qty,
                    unit_price=source_unit_price,
                    expires_at=expires_at,
                    notes=notes,
                )
                locked.lot = restored_source
        msg = _("Undid moving %(qty)s %(unit)s of %(product)s.") % {
            "qty": format_localized_quantity(qty),
            "unit": unit,
            "product": product.name,
        }

    elif locked.action == StockEvent.Action.ADJUST:
        lot_id = payload.get("lot_id")
        prev_qty = Decimal(str(payload.get("prev_qty", "0")))
        prev_expires_at = _iso_to_date(payload.get("prev_expires_at"))
        prev_notes = payload.get("prev_notes", "")
        prev_variation_id = _resolve_variation_id(payload.get("prev_variation_id"))
        prev_unit_price = _parse_stored_unit_price(payload.get("prev_unit_price"))
        loc_id = _resolve_location_id(payload.get("location_id"))
        deleted = bool(payload.get("deleted", False))

        lot = (
            StockLot.objects.select_for_update().filter(pk=lot_id).first()
            if (lot_id and not deleted)
            else None
        )
        if lot is not None:
            lot.quantity = prev_qty
            lot.expires_at = prev_expires_at
            lot.notes = prev_notes
            lot.variation_id = prev_variation_id
            lot.unit_price = prev_unit_price
            lot.save(
                update_fields=["quantity", "expires_at", "notes", "variation", "unit_price", "updated_at"]
            )
        elif prev_qty > 0:
            restored = StockLot.objects.create(
                product=product,
                variation_id=prev_variation_id,
                location_id=loc_id,
                quantity=prev_qty,
                unit_price=prev_unit_price,
                expires_at=prev_expires_at,
                notes=prev_notes,
            )
            locked.lot = restored
        msg = _("Restored %(product)s to %(qty)s %(unit)s.") % {
            "product": product.name,
            "qty": format_localized_quantity(prev_qty),
            "unit": unit,
        }

    else:
        raise ValueError(_("Unsupported stock event action."))

    locked.undone_at = timezone.now()
    locked.save(update_fields=["undone_at", "lot"])
    return msg


def annotate_products(queryset=None):
    """Annotate products with total quantity, lot count, and nearest expiry."""
    qs = queryset if queryset is not None else Product.objects.all()
    qty_field = DecimalField(max_digits=12, decimal_places=2)
    return qs.annotate(
        total_quantity=Coalesce(Sum("lots__quantity"), Value(Decimal("0.00")), output_field=qty_field),
        lot_count=Count("lots", distinct=True),
        next_expiry=Min("lots__expires_at"),
    )


def filter_products(
    *,
    search: str = "",
    category_id: int | None = None,
    location_id: int | None = None,
    status: str = "",
):
    """Filter products cleanly using Exists subqueries so quantity sums stay exact."""
    qs = annotate_products(
        Product.objects.select_related("category", "category__parent", "default_location")
    )
    today = timezone.localdate()
    soon_limit = today + timedelta(days=EXPIRING_SOON_DAYS)

    query = (search or "").strip()
    if query:
        qs = qs.filter(
            Q(name__icontains=query)
            | Q(barcode__icontains=query)
            | Q(notes__icontains=query)
            | Q(category__name__icontains=query)
            | Q(category__parent__name__icontains=query)
            | Exists(
                StockLot.objects.filter(
                    product=OuterRef("pk"),
                    variation__name__icontains=query,
                )
            )
            | Exists(
                ProductVariation.objects.filter(
                    Q(name__icontains=query) | Q(barcode__icontains=query),
                    product=OuterRef("pk"),
                )
            )
        )

    if category_id:
        cat = Category.objects.filter(pk=category_id).first()
        if cat is not None:
            cat_ids = get_category_descendant_ids(cat, include_self=True)
            qs = qs.filter(category_id__in=cat_ids)
        else:
            qs = qs.none()

    if location_id:
        loc = Location.objects.filter(pk=location_id).first()
        if loc is not None:
            loc_ids = get_descendant_ids(loc, include_self=True)
            qs = qs.filter(
                Exists(StockLot.objects.filter(product=OuterRef("pk"), location_id__in=loc_ids))
            )
        else:
            qs = qs.none()

    status_key = (status or "").strip().lower()
    if status_key == "low":
        qs = qs.filter(min_quantity__gt=0, total_quantity__lt=F("min_quantity"))
    elif status_key == "expiring":
        qs = qs.filter(
            Exists(
                StockLot.objects.filter(
                    product=OuterRef("pk"),
                    expires_at__gte=today,
                    expires_at__lte=soon_limit,
                )
            )
        )
    elif status_key == "expired":
        qs = qs.filter(
            Exists(
                StockLot.objects.filter(
                    product=OuterRef("pk"),
                    expires_at__lt=today,
                )
            )
        )
    elif status_key == "out":
        qs = qs.filter(total_quantity__lte=0)

    return qs.order_by("name")


def get_spot_stock(location: Location) -> dict:
    """Fetch direct lots, nested descendant lots, and per-child lot counts for a location."""
    direct_lots = list(
        StockLot.objects.filter(location=location)
        .select_related("product", "product__category", "product__category__parent", "variation")
    )

    all_locations = list(Location.objects.only("id", "parent_id"))
    children_map: dict[int | None, list[int]] = {}
    parent_map: dict[int, int | None] = {}
    for loc in all_locations:
        parent_map[loc.pk] = loc.parent_id
        children_map.setdefault(loc.parent_id, []).append(loc.pk)

    descendant_ids: set[int] = set()
    stack = list(children_map.get(location.pk, []))
    while stack:
        node_id = stack.pop()
        if node_id in descendant_ids:
            continue
        descendant_ids.add(node_id)
        stack.extend(children_map.get(node_id, []))

    nested_lots = []
    child_lot_counts: dict[int, int] = {}
    direct_child_ids = set(children_map.get(location.pk, []))

    if descendant_ids:
        nested_lots = list(
            StockLot.objects.filter(location_id__in=descendant_ids)
            .select_related("product", "product__category", "product__category__parent", "location", "variation")
        )
        for lot in nested_lots:
            curr_id = lot.location_id
            seen: set[int] = set()
            while curr_id is not None and curr_id not in seen:
                seen.add(curr_id)
                if curr_id in direct_child_ids:
                    child_lot_counts[curr_id] = child_lot_counts.get(curr_id, 0) + 1
                    break
                curr_id = parent_map.get(curr_id)

    return {
        "direct_lots": direct_lots,
        "nested_lots": nested_lots,
        "child_lot_counts": child_lot_counts,
    }


def get_dashboard_summary(expiring_days: int = EXPIRING_SOON_DAYS) -> dict:
    """Aggregate live inventory statistics and attention lists for the dashboard."""
    today = timezone.localdate()
    soon_limit = today + timedelta(days=expiring_days)

    expired_qs = (
        StockLot.objects.filter(expires_at__lt=today)
        .select_related("product", "variation", "location")
        .order_by("expires_at", "product__name")
    )
    expiring_soon_qs = (
        StockLot.objects.filter(expires_at__gte=today, expires_at__lte=soon_limit)
        .select_related("product", "variation", "location")
        .order_by("expires_at", "product__name")
    )
    attention_qs = (
        StockLot.objects.filter(expires_at__lte=soon_limit)
        .select_related("product", "variation", "location")
        .order_by("expires_at", "product__name")
    )

    expired_count = expired_qs.count()
    expiring_soon_count = expiring_soon_qs.count()

    low_stock_qs = (
        annotate_products(Product.objects.select_related("category", "default_location"))
        .filter(min_quantity__gt=0, total_quantity__lt=F("min_quantity"))
        .order_by("name")
    )
    low_stock_count = low_stock_qs.count()

    recent_events = list(
        StockEvent.objects.filter(undone_at__isnull=True)
        .select_related("product", "variation", "location", "from_location", "user")[:6]
    )

    from shopping.models import ShoppingListItem

    since_30d_date = today - timedelta(days=30)
    since_30d_dt = timezone.now() - timedelta(days=30)
    consumed_30d_events = StockEvent.objects.filter(
        action=StockEvent.Action.TAKE,
        undone_at__isnull=True,
        created_at__gte=since_30d_dt,
    ).count()
    spend_30d = Decimal("0.00")
    for rec in PriceRecord.objects.filter(
        recorded_at__gte=since_30d_date,
        quantity__isnull=False,
    ).only("base_unit_price", "quantity"):
        spend_30d += rec.base_unit_price * rec.quantity
    spend_30d = spend_30d.quantize(Decimal("0.01"))
    priced_products_count = PriceRecord.objects.values("product_id").distinct().count()

    return {
        "expired_lots": list(expired_qs[:6]),
        "expired_count": expired_count,
        "expiring_soon_lots": list(expiring_soon_qs[:6]),
        "expiring_soon_count": expiring_soon_count,
        "expiring_attention_lots": list(attention_qs[:8]),
        "expiring_soon": expired_count + expiring_soon_count,
        "low_stock_products": list(low_stock_qs[:8]),
        "low_stock": low_stock_count,
        "total_items": StockLot.objects.count(),
        "total_products": Product.objects.count(),
        "locations": Location.objects.count(),
        "shopping_open": ShoppingListItem.objects.filter(checked=False).count(),
        "recent_events": recent_events,
        "consumed_30d_events": consumed_30d_events,
        "spend_30d": spend_30d,
        "priced_products_count": priced_products_count,
    }
