from typing import List, Optional

from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Router

from api.routers.inventory import serialize_lot
from api.schemas import LocationCreateIn, LocationDetailOut, LocationOut
from inventory.models import StockLot
from locations.models import Location

router = Router(tags=["Locations"])


def serialize_location(loc: Location) -> dict:
    return {
        "id": loc.pk,
        "name": loc.name,
        "parent_id": loc.parent_id,
        "kind": loc.kind,
        "row": loc.row,
        "column": loc.column,
        "code": loc.code,
        "full_path": loc.full_path,
        "notes": loc.notes,
        "sort_order": loc.sort_order,
    }


@router.get("/", response=List[LocationOut])
def list_locations(
    request,
    search: str = "",
    kind: str = "",
    parent_id: Optional[int] = None,
):
    qs = Location.objects.select_related("parent").all()
    if search.strip():
        q = search.strip()
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(notes__icontains=q))
    if kind.strip():
        qs = qs.filter(kind=kind.strip())
    if parent_id is not None:
        qs = qs.filter(parent_id=parent_id)
    return [serialize_location(loc) for loc in qs]


@router.post("/", response={201: LocationOut})
def create_location(request, payload: LocationCreateIn):
    parent = get_object_or_404(Location, pk=payload.parent_id) if payload.parent_id else None
    valid_kinds = {choice[0] for choice in Location.Kind.choices}
    kind = payload.kind.strip().lower()
    if kind not in valid_kinds:
        raise ValueError(f"Invalid location kind '{payload.kind}'.")
    loc = Location(
        name=payload.name.strip(),
        parent=parent,
        kind=kind,
        row=payload.row.strip(),
        column=payload.column.strip(),
        code=payload.code.strip().upper(),
        notes=payload.notes.strip(),
        sort_order=payload.sort_order,
    )
    loc.full_clean()
    loc.save()
    return 201, serialize_location(loc)


@router.get("/{location_ref}", response=LocationDetailOut)
def get_location_by_code(request, location_ref: str):
    loc = get_object_or_404(Location.objects.select_related("parent"), code__iexact=location_ref.strip())
    data = serialize_location(loc)
    data["children"] = [serialize_location(c) for c in loc.children.all()]
    lots = StockLot.objects.filter(location=loc).select_related("product", "variation", "location")
    data["lots"] = [serialize_lot(lot) for lot in lots]
    return data


@router.delete("/{location_ref}", response={204: None})
def delete_location(request, location_ref: str):
    clean = location_ref.strip()
    try:
        loc_id = int(clean)
    except ValueError:
        loc = get_object_or_404(Location, code__iexact=clean)
    else:
        loc = get_object_or_404(Location, pk=loc_id)
    loc.delete()
    return 204, None
