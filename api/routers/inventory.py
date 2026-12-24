from datetime import timedelta
from decimal import Decimal
from typing import List, Optional

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router

from api.schemas import (
    BarcodeLookupOut,
    CategoryCreateIn,
    CategoryOut,
    ProductCreateIn,
    ProductDetailOut,
    ProductOut,
    ProductUpdateIn,
    StockAdjustIn,
    StockLotOut,
    StockMoveIn,
    StockMutationOut,
    StockPlaceIn,
    StockTakeIn,
    UndoOut,
)
from core.services import get_household_settings
from inventory.barcode_services import (
    fetch_openfoodfacts_product,
    lookup_local_barcode,
    normalize_barcode,
)
from inventory.models import Category, Product, ProductUnit, ProductVariation, StockEvent, StockLot
from inventory.services import (
    _UNSET,
    adjust_lot,
    annotate_products,
    filter_products,
    move_lot,
    place_stock,
    take_stock,
    undo_event,
)
from locations.models import Location

router = Router(tags=["Inventory"])


def serialize_category(cat: Category) -> dict:
    return {
        "id": cat.pk,
        "name": cat.name,
        "parent_id": cat.parent_id,
        "full_path": cat.full_path,
        "sort_order": cat.sort_order,
    }


def serialize_product(prod: Product) -> dict:
    return {
        "id": prod.pk,
        "name": prod.name,
        "category_id": prod.category_id,
        "category_name": prod.category.name if prod.category_id else "",
        "unit": prod.unit,
        "min_quantity": prod.min_quantity,
        "total_quantity": getattr(prod, "total_quantity", Decimal("0.00")),
        "lot_count": getattr(prod, "lot_count", 0),
        "next_expiry": getattr(prod, "next_expiry", None),
        "default_location_id": prod.default_location_id,
        "default_location_code": prod.default_location.code if prod.default_location_id else "",
        "default_shelf_life_days": prod.default_shelf_life_days,
        "barcode": prod.barcode,
        "notes": prod.notes,
    }


def serialize_lot(lot: StockLot) -> dict:
    return {
        "id": lot.pk,
        "product_id": lot.product_id,
        "product_name": lot.product.name,
        "unit": lot.product.unit,
        "variation_id": lot.variation_id,
        "variation_name": lot.variation.name if lot.variation_id else "",
        "location_id": lot.location_id,
        "location_name": lot.location.name if lot.location_id else "",
        "location_code": lot.location.code if lot.location_id else "",
        "quantity": lot.quantity,
        "unit_price": lot.unit_price,
        "expires_at": lot.expires_at,
        "expiry_status": lot.expiry_status,
        "days_until_expiry": lot.days_until_expiry,
        "notes": lot.notes,
    }


@router.get("/categories", response=List[CategoryOut])
def list_categories(request):
    cats = Category.objects.select_related("parent").all()
    return [serialize_category(c) for c in cats]


@router.post("/categories", response={201: CategoryOut})
def create_category(request, payload: CategoryCreateIn):
    parent = get_object_or_404(Category, pk=payload.parent_id) if payload.parent_id else None
    cat = Category(name=payload.name.strip(), parent=parent, sort_order=payload.sort_order)
    cat.full_clean()
    cat.save()
    return 201, serialize_category(cat)


@router.get("/products", response=List[ProductOut])
def list_products(
    request,
    search: str = "",
    category_id: Optional[int] = None,
    location_id: Optional[int] = None,
    status: str = "",
):
    qs = filter_products(
        search=search,
        category_id=category_id,
        location_id=location_id,
        status=status,
    )
    return [serialize_product(p) for p in qs]


@router.post("/products", response={201: ProductDetailOut})
def create_product(request, payload: ProductCreateIn):
    category = get_object_or_404(Category, pk=payload.category_id) if payload.category_id else None
    default_location = (
        get_object_or_404(Location, pk=payload.default_location_id)
        if payload.default_location_id
        else None
    )
    valid_units = {choice[0] for choice in Product.Unit.choices}
    unit = payload.unit.strip().lower()
    if unit not in valid_units:
        raise ValueError(f"Invalid unit '{payload.unit}'.")
    prod = Product(
        name=payload.name.strip(),
        category=category,
        unit=unit,
        min_quantity=payload.min_quantity,
        default_location=default_location,
        default_shelf_life_days=payload.default_shelf_life_days,
        barcode=normalize_barcode(payload.barcode),
        notes=payload.notes.strip(),
    )
    prod.full_clean()
    prod.save()
    annotated = annotate_products(
        Product.objects.select_related("category", "default_location")
    ).get(pk=prod.pk)
    data = serialize_product(annotated)
    data["purchase_units"] = []
    data["variations"] = []
    return 201, data


@router.get("/products/{product_id}", response=ProductDetailOut)
def get_product(request, product_id: int):
    prod = get_object_or_404(
        annotate_products(Product.objects.select_related("category", "default_location")),
        pk=product_id,
    )
    data = serialize_product(prod)
    data["purchase_units"] = [
        {
            "id": u.pk,
            "name": u.name,
            "conversion_factor": u.conversion_factor,
            "is_default_purchase": u.is_default_purchase,
        }
        for u in prod.purchase_units.all()
    ]
    data["variations"] = [
        {
            "id": v.pk,
            "name": v.name,
            "barcode": v.barcode,
            "notes": v.notes,
        }
        for v in prod.variations.all()
    ]
    return data


@router.patch("/products/{product_id}", response=ProductDetailOut)
def update_product(request, product_id: int, payload: ProductUpdateIn):
    prod = get_object_or_404(Product, pk=product_id)
    fields_set = payload.model_fields_set
    if "name" in fields_set and payload.name is not None:
        prod.name = payload.name.strip()
    if "category_id" in fields_set:
        prod.category = (
            get_object_or_404(Category, pk=payload.category_id) if payload.category_id else None
        )
    if "unit" in fields_set and payload.unit is not None:
        valid_units = {choice[0] for choice in Product.Unit.choices}
        unit = payload.unit.strip().lower()
        if unit not in valid_units:
            raise ValueError(f"Invalid unit '{payload.unit}'.")
        prod.unit = unit
    if "min_quantity" in fields_set and payload.min_quantity is not None:
        prod.min_quantity = payload.min_quantity
    if "default_location_id" in fields_set:
        prod.default_location = (
            get_object_or_404(Location, pk=payload.default_location_id)
            if payload.default_location_id
            else None
        )
    if "default_shelf_life_days" in fields_set:
        prod.default_shelf_life_days = payload.default_shelf_life_days
    if "barcode" in fields_set and payload.barcode is not None:
        prod.barcode = normalize_barcode(payload.barcode)
    if "notes" in fields_set and payload.notes is not None:
        prod.notes = payload.notes.strip()

    prod.full_clean()
    prod.save()
    return get_product(request, prod.pk)


@router.delete("/products/{product_id}", response={204: None})
def delete_product(request, product_id: int):
    prod = get_object_or_404(Product, pk=product_id)
    prod.delete()
    return 204, None


@router.get("/lots", response=List[StockLotOut])
def list_lots(
    request,
    product_id: Optional[int] = None,
    location_id: Optional[int] = None,
    status: str = "",
    expiring_days: int = 7,
):
    qs = StockLot.objects.select_related("product", "variation", "location")
    if product_id is not None:
        qs = qs.filter(product_id=product_id)
    if location_id is not None:
        qs = qs.filter(location_id=location_id)
    today = timezone.localdate()
    soon_limit = today + timedelta(days=max(0, min(expiring_days, 365)))
    status_key = (status or "").strip().lower()
    if status_key == "expired":
        qs = qs.filter(expires_at__lt=today)
    elif status_key == "expiring":
        qs = qs.filter(expires_at__gte=today, expires_at__lte=soon_limit)
    elif status_key == "fresh":
        qs = qs.exclude(expires_at__lte=soon_limit)
    return [serialize_lot(lot) for lot in qs]


@router.post("/stock/place", response={201: StockMutationOut})
def place_stock_api(request, payload: StockPlaceIn):
    product = get_object_or_404(Product, pk=payload.product_id)
    location = get_object_or_404(Location, pk=payload.location_id) if payload.location_id else None
    variation = (
        get_object_or_404(ProductVariation, pk=payload.variation_id)
        if payload.variation_id
        else None
    )
    purchase_unit = (
        get_object_or_404(ProductUnit, pk=payload.purchase_unit_id)
        if payload.purchase_unit_id
        else None
    )
    lot, event = place_stock(
        product=product,
        quantity=payload.quantity,
        location=location,
        expires_at=payload.expires_at,
        notes=payload.notes,
        variation=variation,
        variation_name=payload.variation_name,
        purchase_unit=purchase_unit,
        price=payload.price,
        price_mode=payload.price_mode,
        store=payload.store,
        user=request.user,
        merge_existing=payload.merge_existing,
    )
    lot = StockLot.objects.select_related("product", "variation", "location").get(pk=lot.pk)
    return 201, {
        "lot": serialize_lot(lot),
        "event_id": event.pk,
        "action": event.action,
        "delta": event.delta,
    }


@router.post("/lots/{lot_id}/take", response=StockMutationOut)
def take_lot_api(request, lot_id: int, payload: StockTakeIn):
    lot = get_object_or_404(StockLot, pk=lot_id)
    remaining, event = take_stock(lot=lot, quantity=payload.quantity, user=request.user)
    lot_data = None
    if remaining is not None:
        remaining = StockLot.objects.select_related("product", "variation", "location").get(
            pk=remaining.pk
        )
        lot_data = serialize_lot(remaining)
    return {
        "lot": lot_data,
        "event_id": event.pk,
        "action": event.action,
        "delta": event.delta,
    }


@router.post("/lots/{lot_id}/move", response=StockMutationOut)
def move_lot_api(request, lot_id: int, payload: StockMoveIn):
    lot = get_object_or_404(StockLot, pk=lot_id)
    target = (
        get_object_or_404(Location, pk=payload.target_location_id)
        if payload.target_location_id
        else None
    )
    dest, event = move_lot(
        lot=lot,
        target_location=target,
        quantity=payload.quantity,
        user=request.user,
    )
    dest = StockLot.objects.select_related("product", "variation", "location").get(pk=dest.pk)
    return {
        "lot": serialize_lot(dest),
        "event_id": event.pk,
        "action": event.action,
        "delta": event.delta,
    }


@router.post("/lots/{lot_id}/adjust", response=StockMutationOut)
def adjust_lot_api(request, lot_id: int, payload: StockAdjustIn):
    lot = get_object_or_404(StockLot, pk=lot_id)
    remaining, event = adjust_lot(
        lot=lot,
        new_quantity=payload.quantity,
        expires_at=payload.expires_at if payload.update_expires_at else _UNSET,
        notes=payload.notes if payload.notes is not None else _UNSET,
        variation_name=payload.variation_name if payload.variation_name is not None else _UNSET,
        unit_price=payload.unit_price if payload.update_unit_price else _UNSET,
        user=request.user,
    )
    lot_data = None
    if remaining is not None:
        remaining = StockLot.objects.select_related("product", "variation", "location").get(
            pk=remaining.pk
        )
        lot_data = serialize_lot(remaining)
    return {
        "lot": lot_data,
        "event_id": event.pk,
        "action": event.action,
        "delta": event.delta,
    }


@router.post("/events/{event_id}/undo", response=UndoOut)
def undo_event_api(request, event_id: int):
    event = get_object_or_404(StockEvent, pk=event_id)
    msg = undo_event(event=event, user=request.user)
    return {"event_id": event.pk, "message": str(msg)}


@router.get("/barcode/{code}", response=BarcodeLookupOut)
def barcode_lookup(request, code: str, external: bool = False):
    clean = normalize_barcode(code)
    if not clean:
        raise ValueError("Invalid barcode.")

    local = lookup_local_barcode(clean)
    prod_data = None
    var_data = None
    match_type = ""
    local_match = False

    if local is not None:
        local_match = True
        match_type = local["match_type"]
        annotated = annotate_products(
            Product.objects.select_related("category", "default_location")
        ).get(pk=local["product"].pk)
        prod_data = serialize_product(annotated)
        if local["variation"] is not None:
            v = local["variation"]
            var_data = {
                "id": v.pk,
                "name": v.name,
                "barcode": v.barcode,
                "notes": v.notes,
            }

    ext_data = None
    if external and not local_match:
        cfg = get_household_settings()
        if cfg.openfoodfacts_enabled:
            ext_data = fetch_openfoodfacts_product(clean)

    return {
        "barcode": clean,
        "local_match": local_match,
        "match_type": match_type,
        "product": prod_data,
        "variation": var_data,
        "external": ext_data,
    }
