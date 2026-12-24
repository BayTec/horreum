from typing import List, Optional

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router

from api.schemas import (
    ShoppingClearOut,
    ShoppingItemCreateIn,
    ShoppingItemOut,
    ShoppingItemUpdateIn,
    ShoppingPutAwayIn,
    ShoppingPutAwayOut,
    ShoppingSuggestionOut,
)
from inventory.models import Product, ProductUnit
from locations.models import Location
from shopping.models import ShoppingListItem
from shopping.services import (
    add_all_suggestions,
    add_shopping_item,
    clear_checked_items,
    get_shopping_suggestions,
    put_away_checked_items,
    toggle_item_checked,
)

router = Router(tags=["Shopping"])


def serialize_shopping_item(item: ShoppingListItem) -> dict:
    return {
        "id": item.pk,
        "product_id": item.product_id,
        "product_name": item.product.name if item.product_id else "",
        "purchase_unit_id": item.purchase_unit_id,
        "name": item.display_name,
        "quantity": item.quantity,
        "unit": item.unit or (item.product.unit if item.product_id else ""),
        "source": item.source,
        "checked": item.checked,
        "checked_at": item.checked_at,
        "notes": item.notes,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


@router.get("/items", response=List[ShoppingItemOut])
def list_items(request, checked: Optional[bool] = None, source: Optional[str] = None):
    qs = ShoppingListItem.objects.select_related("product", "purchase_unit")
    if checked is not None:
        qs = qs.filter(checked=checked)
    if source:
        qs = qs.filter(source=source.strip())
    return [serialize_shopping_item(item) for item in qs]


@router.post("/items", response={201: ShoppingItemOut})
def create_item(request, payload: ShoppingItemCreateIn):
    product = get_object_or_404(Product, pk=payload.product_id) if payload.product_id else None
    purchase_unit = (
        get_object_or_404(ProductUnit, pk=payload.purchase_unit_id)
        if payload.purchase_unit_id
        else None
    )
    valid_sources = {choice[0] for choice in ShoppingListItem.Source.choices}
    src = payload.source if payload.source in valid_sources else ShoppingListItem.Source.MANUAL
    item, _created = add_shopping_item(
        name=payload.name,
        product=product,
        purchase_unit=purchase_unit,
        quantity=payload.quantity,
        unit=payload.unit,
        source=src,
        notes=payload.notes,
        user=request.user,
        merge_unchecked=payload.merge_unchecked,
    )
    item = ShoppingListItem.objects.select_related("product", "purchase_unit").get(pk=item.pk)
    return 201, serialize_shopping_item(item)


@router.get("/items/{item_id}", response=ShoppingItemOut)
def get_item(request, item_id: int):
    item = get_object_or_404(
        ShoppingListItem.objects.select_related("product", "purchase_unit"),
        pk=item_id,
    )
    return serialize_shopping_item(item)


@router.patch("/items/{item_id}", response=ShoppingItemOut)
def update_item(request, item_id: int, payload: ShoppingItemUpdateIn):
    item = get_object_or_404(
        ShoppingListItem.objects.select_related("product", "purchase_unit"),
        pk=item_id,
    )
    update_fields = ["updated_at"]
    if payload.name is not None:
        clean_name = payload.name.strip()
        if not clean_name:
            raise ValueError("Item name cannot be empty.")
        item.name = clean_name[:160]
        update_fields.append("name")
    if payload.quantity is not None:
        if payload.quantity <= 0:
            raise ValueError("Quantity must be greater than zero.")
        item.quantity = payload.quantity
        update_fields.append("quantity")
    if payload.unit is not None:
        item.unit = payload.unit.strip()[:20]
        update_fields.append("unit")
    if payload.notes is not None:
        item.notes = payload.notes.strip()[:240]
        update_fields.append("notes")
    if payload.checked is not None and payload.checked != item.checked:
        item.checked = payload.checked
        item.checked_at = timezone.now() if payload.checked else None
        update_fields.extend(["checked", "checked_at"])
    item.save(update_fields=update_fields)
    return serialize_shopping_item(item)


@router.delete("/items/{item_id}", response={204: None})
def delete_item(request, item_id: int):
    item = get_object_or_404(ShoppingListItem, pk=item_id)
    item.delete()
    return 204, None


@router.post("/items/{item_id}/toggle", response=ShoppingItemOut)
def toggle_item(request, item_id: int):
    item = get_object_or_404(ShoppingListItem, pk=item_id)
    updated = toggle_item_checked(item=item)
    updated = ShoppingListItem.objects.select_related("product", "purchase_unit").get(pk=updated.pk)
    return serialize_shopping_item(updated)


@router.post("/items/{item_id}/put-away", response=ShoppingPutAwayOut)
def put_away_item(request, item_id: int, payload: ShoppingPutAwayIn):
    item = get_object_or_404(
        ShoppingListItem.objects.select_related("product", "purchase_unit"),
        pk=item_id,
    )
    location = get_object_or_404(Location, pk=payload.location_id) if payload.location_id else None
    purchase_unit = (
        get_object_or_404(ProductUnit, pk=payload.purchase_unit_id)
        if payload.purchase_unit_id
        else item.purchase_unit
    )
    result = put_away_checked_items(
        entries=[
            {
                "item": item,
                "action": "place",
                "quantity": payload.quantity if payload.quantity is not None else item.quantity,
                "location": location,
                "expires_at": payload.expires_at,
                "notes": payload.notes,
                "unit": payload.unit,
                "variation_name": payload.variation_name,
                "purchase_unit": purchase_unit,
                "price": payload.price,
                "price_mode": payload.price_mode,
                "store": payload.store,
            }
        ],
        user=request.user,
    )
    return result


@router.post("/clear-checked", response=ShoppingClearOut)
def clear_checked(request):
    return {"deleted_count": clear_checked_items()}


@router.get("/suggestions", response=List[ShoppingSuggestionOut])
def list_suggestions(request, expiring_days: int = 7):
    safe_days = max(0, min(expiring_days, 90))
    return [
        {
            "product_id": s["product"].pk,
            "product_name": s["product"].name,
            "unit": s["product"].unit,
            "source": s["source"],
            "suggested_quantity": s["suggested_quantity"],
            "reason": str(s["reason"]),
        }
        for s in get_shopping_suggestions(expiring_days=safe_days)
    ]


@router.post("/suggestions/add-all", response=List[ShoppingItemOut])
def add_suggestions(request):
    added = add_all_suggestions(user=request.user)
    ids = [i.pk for i in added]
    items = ShoppingListItem.objects.filter(pk__in=ids).select_related("product", "purchase_unit")
    return [serialize_shopping_item(item) for item in items]
