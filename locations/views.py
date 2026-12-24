import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.http import require_GET, require_POST

from .forms import BulkGridForm, LocationForm
from .models import Location
from .services import (
    build_location_tree,
    bulk_create_grid,
    flatten_tree,
    get_descendants,
    get_qr_url,
    render_qr_svg,
    resolve_scan_target,
)

LABEL_SIZES = {"compact", "standard", "large"}


def _is_htmx(request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _expects_json(request) -> bool:
    accept = request.headers.get("Accept", "")
    content_type = request.headers.get("Content-Type", "")
    return "application/json" in accept or "application/json" in content_type


def _get_location_by_code(code: str) -> Location:
    location = (
        Location.objects.select_related("parent")
        .filter(code__iexact=(code or "").strip())
        .first()
    )
    if location is None:
        raise Http404(_("Location not found."))
    return location


def _build_grid_rows(children: list[Location]) -> list[dict] | None:
    """Group direct children into visual shelf rows if any carry row/column metadata."""
    if not children or not any((c.row.strip() or c.column.strip()) for c in children):
        return None

    unassigned_label = _("Unassigned")
    grouped: dict[str, list[Location]] = {}
    for child in children:
        row_key = child.row.strip() or unassigned_label
        grouped.setdefault(row_key, []).append(child)

    def sort_key(val: str):
        v = val.strip()
        if v.isdigit():
            return (0, int(v), "")
        return (1, 0, v.upper())

    rows = []
    for row_key in sorted(grouped.keys(), key=sort_key):
        items = sorted(grouped[row_key], key=lambda loc: (loc.sort_order, sort_key(loc.column), loc.name))
        rows.append({"label": row_key, "items": items})
    return rows


@login_required
@require_GET
def location_list(request):
    query = request.GET.get("q", "").strip()
    tree = build_location_tree(search=query)
    rows = flatten_tree(tree)
    context = {
        "active_nav": "locations",
        "rows": rows,
        "query": query,
        "total_count": Location.objects.count(),
    }
    if _is_htmx(request):
        return render(request, "locations/partials/location_tree.html", context)
    return render(request, "locations/list.html", context)


@login_required
@require_GET
def spot_detail(request, code: str):
    location = _get_location_by_code(code)
    if code != location.code:
        return redirect("qr_spot", code=location.code)

    children = list(location.children.all())
    grid_rows = _build_grid_rows(children)
    qr_url = get_qr_url(location, request=request)
    qr_svg = render_qr_svg(qr_url, border=2)

    from inventory.views import get_spot_panel_context

    context = {
        "active_nav": "locations",
        "location": location,
        "breadcrumb": location.breadcrumb(),
        "children": children,
        "grid_rows": grid_rows,
        "qr_url": qr_url,
        "qr_svg": qr_svg,
    }
    context.update(get_spot_panel_context(location))

    return render(
        request,
        "locations/spot_detail.html",
        context,
    )


@login_required
def location_create(request):
    initial = {}
    parent_param = request.GET.get("parent", "").strip()
    if parent_param.isdigit():
        parent_obj = Location.objects.filter(pk=int(parent_param)).first()
        if parent_obj is not None:
            initial["parent"] = parent_obj.pk

    if request.method == "POST":
        form = LocationForm(request.POST)
        if form.is_valid():
            location = form.save()
            messages.success(
                request,
                _("Created location '%(name)s' [%(code)s].")
                % {"name": location.name, "code": location.code},
            )
            return redirect("qr_spot", code=location.code)
    else:
        form = LocationForm(initial=initial)

    return render(
        request,
        "locations/form.html",
        {
            "active_nav": "locations",
            "form": form,
            "is_edit": False,
            "cancel_url": reverse("locations:list"),
        },
    )


@login_required
def location_edit(request, code: str):
    location = _get_location_by_code(code)
    if request.method == "POST":
        form = LocationForm(request.POST, instance=location)
        if form.is_valid():
            location = form.save()
            messages.success(request, _("Updated '%(name)s'.") % {"name": location.name})
            return redirect("qr_spot", code=location.code)
    else:
        form = LocationForm(instance=location)

    return render(
        request,
        "locations/form.html",
        {
            "active_nav": "locations",
            "form": form,
            "is_edit": True,
            "location": location,
            "cancel_url": reverse("qr_spot", kwargs={"code": location.code}),
        },
    )


@login_required
@require_POST
def location_delete(request, code: str):
    location = _get_location_by_code(code)
    parent = location.parent
    name = location.name
    descendant_count = len(get_descendants(location, include_self=False))
    location.delete()

    if descendant_count:
        messages.success(
            request,
            ngettext(
                "Deleted '%(name)s' and %(count)d nested location.",
                "Deleted '%(name)s' and %(count)d nested locations.",
                descendant_count,
            )
            % {"name": name, "count": descendant_count},
        )
    else:
        messages.success(request, _("Deleted '%(name)s'.") % {"name": name})

    if parent is not None:
        return redirect("qr_spot", code=parent.code)
    return redirect("locations:list")


@login_required
def location_bulk_grid(request, code: str):
    parent = _get_location_by_code(code)
    if request.method == "POST":
        form = BulkGridForm(request.POST)
        if form.is_valid():
            try:
                created = bulk_create_grid(
                    parent=parent,
                    rows=form.cleaned_data["rows"],
                    cols=form.cleaned_data["cols"],
                    row_style=form.cleaned_data["row_style"],
                    col_style=form.cleaned_data["col_style"],
                    name_prefix=form.cleaned_data["name_prefix"],
                    code_prefix=form.cleaned_data["code_prefix"],
                    kind=form.cleaned_data["kind"],
                )
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    ngettext(
                        "Created %(count)d spot inside '%(name)s'.",
                        "Created %(count)d spots inside '%(name)s'.",
                        len(created),
                    )
                    % {"count": len(created), "name": parent.name},
                )
                return redirect("qr_spot", code=parent.code)
    else:
        form = BulkGridForm()

    return render(
        request,
        "locations/bulk_grid.html",
        {
            "active_nav": "locations",
            "parent": parent,
            "breadcrumb": parent.breadcrumb(),
            "form": form,
        },
    )


@login_required
@require_GET
def location_qr_svg(request, code: str):
    location = _get_location_by_code(code)
    url = get_qr_url(location, request=request)
    svg = render_qr_svg(url, border=2)
    return HttpResponse(svg, content_type="image/svg+xml")


@login_required
@require_GET
def label_sheet(request):
    root_code = request.GET.get("root", "").strip()
    raw_codes_param = request.GET.get("codes", "").strip()
    repeated_codes = [c.strip() for c in request.GET.getlist("code") if c.strip()]
    spots_only = request.GET.get("spots_only", "").strip().lower() in ("1", "true", "yes", "on")
    size = request.GET.get("size", "standard").strip().lower()
    if size not in LABEL_SIZES:
        size = "standard"

    selected_codes = list(repeated_codes)
    if raw_codes_param:
        selected_codes.extend(c.strip() for c in raw_codes_param.split(",") if c.strip())

    all_locations_flat = flatten_tree(build_location_tree())
    root_location = None

    if selected_codes:
        upper_codes = {c.upper() for c in selected_codes}
        target_locations = [
            entry["location"]
            for entry in all_locations_flat
            if entry["location"].code.upper() in upper_codes
        ]
    elif root_code:
        root_location = _get_location_by_code(root_code)
        target_locations = get_descendants(root_location, include_self=True)
    else:
        target_locations = [entry["location"] for entry in all_locations_flat]

    if spots_only:
        target_locations = [
            loc for loc in target_locations if loc.kind == Location.Kind.SPOT
        ]

    # Build full paths cleanly without extra queries using all_locations_flat cache
    all_by_id = {entry["location"].pk: entry["location"] for entry in all_locations_flat}

    def full_path_for(loc: Location) -> str:
        parts = []
        visited = set()
        curr = all_by_id.get(loc.pk, loc)
        while curr is not None and curr.pk not in visited:
            visited.add(curr.pk)
            parts.append(curr.name)
            curr = all_by_id.get(curr.parent_id) if curr.parent_id else None
        parts.reverse()
        return " → ".join(parts)

    labels = []
    for loc in target_locations:
        qr_url = get_qr_url(loc, request=request)
        labels.append(
            {
                "location": loc,
                "full_path": full_path_for(loc),
                "qr_url": qr_url,
                "qr_svg": render_qr_svg(qr_url, border=1),
            }
        )

    return render(
        request,
        "locations/labels.html",
        {
            "active_nav": "locations",
            "labels": labels,
            "size": size,
            "spots_only": spots_only,
            "root_code": root_location.code if root_location else "",
            "root_location": root_location,
            "codes_query": ",".join(selected_codes),
            "all_locations": all_locations_flat,
        },
    )


@login_required
@require_GET
def scan_qr(request):
    return render(
        request,
        "locations/scan.html",
        {
            "active_nav": "scan",
            "recent_locations": Location.objects.order_by("-updated_at")[:6],
        },
    )


@login_required
@require_POST
def scan_resolve(request):
    raw_value = ""
    if "application/json" in request.headers.get("Content-Type", ""):
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
            raw_value = str(payload.get("code", "")).strip()
        except (ValueError, UnicodeDecodeError):
            raw_value = ""
    else:
        raw_value = request.POST.get("code", "").strip()

    location = resolve_scan_target(raw_value)
    if location is not None:
        target_url = location.get_absolute_url()
        if _expects_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "url": target_url,
                    "code": location.code,
                    "name": location.name,
                }
            )
        return redirect(target_url)

    from inventory.barcode_services import (
        is_likely_barcode,
        lookup_local_barcode,
        normalize_barcode,
    )

    local_match = lookup_local_barcode(raw_value)
    normalized = normalize_barcode(raw_value)
    if local_match is not None or is_likely_barcode(normalized):
        target_url = reverse("inventory:barcode_detail", kwargs={"code": normalized})
        if local_match is not None:
            product = local_match["product"]
            variation = local_match["variation"]
            label = f"{product.name} ({variation.name})" if variation is not None else product.name
        else:
            label = normalized
        if _expects_json(request):
            return JsonResponse(
                {
                    "ok": True,
                    "url": target_url,
                    "code": normalized,
                    "name": label,
                    "kind": "barcode",
                }
            )
        return redirect(target_url)

    msg = (
        _("No location or barcode found matching '%(value)s'.") % {"value": raw_value}
        if raw_value
        else _("Please enter or scan a valid location code or barcode.")
    )
    if _expects_json(request):
        return JsonResponse({"ok": False, "error": msg}, status=404)
    messages.error(request, msg)
    return redirect("locations:scan")
