from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy as _lazy
from django.views.decorators.http import require_GET, require_POST

from core.services import (
    format_localized_quantity,
    format_price,
    get_currency_symbol,
    get_effective_currency_code,
)
from locations.models import Location

from .barcode_services import (
    commit_barcode_item,
    create_or_update_variation,
    lookup_barcode,
    normalize_barcode,
)

from .forms import (
    AdjustLotForm,
    CategoryForm,
    MoveLotForm,
    PlaceStockForm,
    PriceRecordForm,
    ProductCreateForm,
    ProductForm,
    ProductUnitForm,
    build_category_choices,
    build_location_choices,
)
from .models import Category, PriceRecord, Product, ProductUnit, ProductVariation, StockEvent, StockLot
from .services import (
    adjust_lot,
    annotate_products,
    build_category_tree,
    create_product_unit,
    delete_price_record,
    filter_products,
    flatten_category_tree,
    format_quantity,
    get_spot_stock,
    move_lot,
    parse_positive_decimal,
    place_stock,
    record_price,
    set_default_product_unit,
    take_stock,
    undo_event,
)
from .stats_services import (
    VALID_STATS_MONTHS,
    get_household_stats,
    get_product_price_analytics,
    get_product_usage_analytics,
    normalize_stats_months,
)

COMMON_PACK_UNITS = [
    "box",
    "crate",
    "pack",
    "6-pack",
    "12-pack",
    "case",
    "tray",
    "carton",
    "bag",
    "bundle",
]


def _build_products_meta(products: list[Product]) -> dict[str, dict]:
    meta: dict[str, dict] = {}
    for prod in products:
        meta[str(prod.pk)] = {
            "unit": prod.unit,
            "shelf_life": prod.default_shelf_life_days,
            "purchase_units": [
                {
                    "id": str(u.pk),
                    "name": u.name,
                    "factor": format_quantity(u.conversion_factor),
                    "is_default": u.is_default_purchase,
                }
                for u in prod.purchase_units.all()
            ],
            "variations": [v.name for v in prod.variations.all()],
        }
    return meta

STATUS_FILTERS = [
    ("", _lazy("All")),
    ("low", _lazy("Low Stock")),
    ("expiring", _lazy("Expiring Soon")),
    ("expired", _lazy("Expired")),
    ("out", _lazy("Out of Stock")),
]


def _is_htmx(request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _parse_int(raw: str | None) -> int | None:
    text = (raw or "").strip()
    return int(text) if text.isdigit() else None


def _first_form_error(form) -> str:
    for errors in form.errors.values():
        if errors:
            return str(errors[0])
    return "Please check your input and try again."


def _get_location_from_code(code: str) -> Location | None:
    clean = (code or "").strip()
    if not clean:
        return None
    return Location.objects.filter(code__iexact=clean).first()


def get_spot_panel_context(
    location: Location,
    *,
    toast: str | None = None,
    undo_event_obj: StockEvent | None = None,
    error: str | None = None,
    open_place: bool = False,
) -> dict:
    """Build template context for the spot stock panel on /q/<code>/."""
    spot_stock = get_spot_stock(location)
    products = list(
        Product.objects.select_related("category", "category__parent")
        .prefetch_related("purchase_units", "variations")
        .order_by("name")
    )
    return {
        "location": location,
        "direct_lots": spot_stock["direct_lots"],
        "nested_lots": spot_stock["nested_lots"],
        "child_lot_counts": spot_stock["child_lot_counts"],
        "products": products,
        "spot_products_meta": _build_products_meta(products),
        "categories": list(Category.objects.all()),
        "category_choices": build_category_choices("— Uncategorized —"),
        "unit_choices": Product.Unit.choices,
        "location_choices": build_location_choices("— Unassigned —"),
        "currency_code": get_effective_currency_code(),
        "currency_symbol": get_currency_symbol(),
        "toast": toast,
        "undo_event": undo_event_obj,
        "error": error,
        "open_place": open_place,
        "today_iso": timezone.localdate().isoformat(),
    }


def get_product_panel_context(
    product: Product,
    *,
    toast: str | None = None,
    undo_event_obj: StockEvent | None = None,
    error: str | None = None,
    open_place: bool = False,
    price_variation_id: int | None = None,
    stats_months: int = 6,
) -> dict:
    """Build template context for the stock lots panel on a product detail page."""
    annotated = (
        annotate_products(
            Product.objects.select_related("category", "category__parent", "default_location")
            .prefetch_related("purchase_units", "variations")
        )
        .get(pk=product.pk)
    )
    lots = list(annotated.lots.select_related("location", "variation"))
    events = list(annotated.events.select_related("location", "from_location", "variation", "user")[:15])
    purchase_units = list(annotated.purchase_units.all())
    variations = list(annotated.variations.all())
    default_purchase_unit = next((u for u in purchase_units if u.is_default_purchase), None)

    variation_totals: dict[str, Decimal] = {}
    has_any_variation = False
    for lot in lots:
        if lot.variation_id:
            has_any_variation = True
            label = lot.variation.name
        else:
            label = "Unspecified"
        variation_totals[label] = variation_totals.get(label, Decimal("0")) + lot.quantity

    variation_summary = []
    if has_any_variation:
        variation_summary = [
            {"label": label, "quantity": qty}
            for label, qty in sorted(
                variation_totals.items(),
                key=lambda pair: (pair[0] == "Unspecified", pair[0].lower()),
            )
        ]

    suggested_expiry_iso = ""
    if annotated.default_shelf_life_days:
        suggested_expiry_iso = (
            timezone.localdate() + timedelta(days=annotated.default_shelf_life_days)
        ).isoformat()
    currency_code = get_effective_currency_code()
    currency_symbol = get_currency_symbol(currency_code)
    price_analytics = get_product_price_analytics(
        annotated,
        variation_id=price_variation_id,
    )
    usage_analytics = get_product_usage_analytics(annotated, months=stats_months)

    return {
        "product": annotated,
        "lots": lots,
        "events": events,
        "purchase_units": purchase_units,
        "variations": variations,
        "default_purchase_unit": default_purchase_unit,
        "variation_summary": variation_summary,
        "unit_form": ProductUnitForm(),
        "common_pack_units": COMMON_PACK_UNITS,
        "location_choices": build_location_choices("— Unassigned —"),
        "suggested_expiry_iso": suggested_expiry_iso,
        "price_analytics": price_analytics,
        "usage_analytics": usage_analytics,
        "price_variation_id": price_variation_id,
        "currency_code": currency_code,
        "currency_symbol": currency_symbol,
        "today_iso": timezone.localdate().isoformat(),
        "toast": toast,
        "undo_event": undo_event_obj,
        "error": error,
        "open_place": open_place,
    }


def _mutation_response(
    request,
    *,
    context_mode: str,
    location: Location | None = None,
    product: Product | None = None,
    toast: str | None = None,
    undo_event_obj: StockEvent | None = None,
    error: str | None = None,
    open_place: bool = False,
):
    if _is_htmx(request):
        if context_mode == "spot" and location is not None:
            ctx = get_spot_panel_context(
                location,
                toast=toast,
                undo_event_obj=undo_event_obj,
                error=error,
                open_place=open_place,
            )
            ctx["is_htmx"] = True
            return render(request, "inventory/partials/spot_stock_panel.html", ctx)
        if product is not None:
            ctx = get_product_panel_context(
                product,
                toast=toast,
                undo_event_obj=undo_event_obj,
                error=error,
                open_place=open_place,
            )
            ctx["is_htmx"] = True
            return render(request, "inventory/partials/product_lots_panel.html", ctx)

    if error:
        messages.error(request, error)
    elif toast:
        messages.success(request, toast)

    if context_mode == "spot" and location is not None:
        return redirect("qr_spot", code=location.code)
    if product is not None:
        return redirect("inventory:product_detail", pk=product.pk)
    return redirect("inventory:list")


@login_required
@require_GET
def inventory_list(request):
    query = request.GET.get("q", "").strip()
    category_id = _parse_int(request.GET.get("category"))
    location_id = _parse_int(request.GET.get("location"))
    status = request.GET.get("status", "").strip().lower()
    valid_statuses = {key for key, _ in STATUS_FILTERS}
    if status not in valid_statuses:
        status = ""

    products = list(
        filter_products(
            search=query,
            category_id=category_id,
            location_id=location_id,
            status=status,
        )
    )
    today = timezone.localdate()
    soon_limit = today + timedelta(days=7)

    # Attach lightweight expiry flags without extra per-product queries
    product_ids = [p.pk for p in products]
    expired_ids: set[int] = set()
    expiring_ids: set[int] = set()
    active_variations_map: dict[int, list[str]] = {}
    latest_price_map: dict[int, Decimal] = {}
    if product_ids:
        expired_ids = set(
            StockLot.objects.filter(product_id__in=product_ids, expires_at__lt=today)
            .values_list("product_id", flat=True)
            .distinct()
        )
        expiring_ids = set(
            StockLot.objects.filter(
                product_id__in=product_ids,
                expires_at__gte=today,
                expires_at__lte=soon_limit,
            )
            .values_list("product_id", flat=True)
            .distinct()
        )
        for pid, var_name in (
            StockLot.objects.filter(product_id__in=product_ids, variation_id__isnull=False)
            .values_list("product_id", "variation__name")
            .distinct()
            .order_by("variation__name")
        ):
            active_variations_map.setdefault(pid, []).append(var_name)
        for pid, base_price in (
            PriceRecord.objects.filter(product_id__in=product_ids)
            .order_by("product_id", "-recorded_at", "-created_at", "-id")
            .values_list("product_id", "base_unit_price")
        ):
            if pid not in latest_price_map:
                latest_price_map[pid] = base_price

    for product in products:
        product.has_expired_lot = product.pk in expired_ids
        product.has_expiring_lot = product.pk in expiring_ids
        product.active_variations = active_variations_map.get(product.pk, [])
        product.latest_unit_price = latest_price_map.get(product.pk)
        product.is_low_stock = (
            product.min_quantity > 0 and product.total_quantity < product.min_quantity
        )

    has_filters = bool(query or category_id or location_id or status)
    context = {
        "active_nav": "inventory",
        "products": products,
        "total_product_count": Product.objects.count(),
        "categories": list(Category.objects.all()),
        "category_choices": build_category_choices(_("All categories")),
        "location_choices": build_location_choices("All locations"),
        "status_filters": STATUS_FILTERS,
        "query": query,
        "selected_category": str(category_id) if category_id else "",
        "selected_location": str(location_id) if location_id else "",
        "selected_status": status,
        "has_filters": has_filters,
    }
    if _is_htmx(request):
        return render(request, "inventory/partials/product_list.html", context)
    return render(request, "inventory/list.html", context)


@login_required
def product_create(request):
    if request.method == "POST":
        form = ProductCreateForm(request.POST)
        if form.is_valid():
            product = form.save()
            initial_qty = form.cleaned_data.get("initial_quantity")
            if initial_qty and initial_qty > 0:
                init_loc = form.cleaned_data.get("initial_location") or product.default_location
                init_exp = form.cleaned_data.get("initial_expires_at")
                init_notes = form.cleaned_data.get("initial_notes") or ""
                place_stock(
                    product=product,
                    quantity=initial_qty,
                    location=init_loc,
                    expires_at=init_exp,
                    notes=init_notes,
                    variation_name=form.cleaned_data.get("initial_variation") or "",
                    price=form.cleaned_data.get("initial_price"),
                    price_mode=form.cleaned_data.get("initial_price_mode") or "unit",
                    store=form.cleaned_data.get("initial_store") or "",
                    user=request.user,
                )
            messages.success(request, _("Created product '%(name)s'.") % {"name": product.name})
            return redirect("inventory:product_detail", pk=product.pk)
    else:
        initial = {}
        loc_param = request.GET.get("location", "").strip()
        if loc_param.isdigit():
            loc_obj = Location.objects.filter(pk=int(loc_param)).first()
            if loc_obj is not None:
                initial["default_location"] = loc_obj.pk
                initial["initial_location"] = loc_obj.pk
        form = ProductCreateForm(initial=initial)

    currency_code = get_effective_currency_code()
    return render(
        request,
        "inventory/product_form.html",
        {
            "active_nav": "inventory",
            "form": form,
            "is_edit": False,
            "currency_code": currency_code,
            "currency_symbol": get_currency_symbol(currency_code),
            "cancel_url": reverse("inventory:list"),
        },
    )


@login_required
@require_GET
def product_detail(request, pk: int):
    product = get_object_or_404(Product.objects.select_related("category", "default_location"), pk=pk)
    raw_variation = request.GET.get("variation", "").strip()
    price_variation_id = int(raw_variation) if raw_variation.isdigit() else None
    stats_months = normalize_stats_months(request.GET.get("months"), default=6)
    panel_ctx = get_product_panel_context(
        product,
        price_variation_id=price_variation_id,
        stats_months=stats_months,
    )
    if _is_htmx(request) and request.headers.get("HX-Target") == "product-price-section":
        return render(request, "inventory/partials/product_price_panel.html", panel_ctx)
    context = {"active_nav": "inventory"}
    context.update(panel_ctx)
    return render(request, "inventory/product_detail.html", context)


@login_required
def product_edit(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        form = ProductForm(request.POST, instance=product)
        if form.is_valid():
            product = form.save()
            messages.success(request, _("Updated '%(name)s'.") % {"name": product.name})
            return redirect("inventory:product_detail", pk=product.pk)
    else:
        form = ProductForm(instance=product)

    currency_code = get_effective_currency_code()
    return render(
        request,
        "inventory/product_form.html",
        {
            "active_nav": "inventory",
            "form": form,
            "is_edit": True,
            "product": product,
            "currency_code": currency_code,
            "currency_symbol": get_currency_symbol(currency_code),
            "cancel_url": reverse("inventory:product_detail", kwargs={"pk": product.pk}),
        },
    )


@login_required
@require_POST
def product_delete(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    name = product.name
    product.delete()
    messages.success(request, _("Deleted '%(name)s'.") % {"name": name})
    return redirect("inventory:list")


@login_required
@require_POST
def stock_place(request):
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", ""))

    form = PlaceStockForm(request.POST)
    fallback_product = None
    prod_id = _parse_int(request.POST.get("product"))
    if prod_id:
        fallback_product = Product.objects.filter(pk=prod_id).first()

    if not form.is_valid():
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=fallback_product,
            error=_first_form_error(form),
            open_place=True,
        )

    cleaned = form.cleaned_data
    target_location = cleaned.get("location")
    if target_location is None and context_mode == "spot" and spot_location is not None:
        target_location = spot_location

    variation_name = (cleaned.get("variation_name") or "").strip()

    if cleaned["mode"] == "new":
        new_barcode = normalize_barcode(cleaned.get("new_product_barcode") or "")
        product = Product.objects.create(
            name=cleaned["new_product_name"],
            unit=cleaned["new_product_unit"],
            category=cleaned.get("new_product_category"),
            min_quantity=cleaned.get("new_product_min_quantity") or Decimal("0"),
            default_location=target_location,
            default_shelf_life_days=cleaned.get("new_product_shelf_life_days"),
            barcode="" if variation_name else new_barcode,
        )
        if variation_name and new_barcode:
            create_or_update_variation(
                product=product,
                name=variation_name,
                barcode=new_barcode,
            )
        purchase_unit = None
    else:
        product = cleaned["product"]
        purchase_unit = cleaned.get("purchase_unit")
        if purchase_unit is not None and purchase_unit.product_id != product.pk:
            return _mutation_response(
                request,
                context_mode=context_mode,
                location=spot_location,
                product=product,
                error=_("Selected purchase unit does not belong to this product."),
                open_place=True,
            )

    try:
        lot, event = place_stock(
            product=product,
            quantity=cleaned["quantity"],
            location=target_location,
            expires_at=cleaned.get("expires_at"),
            notes=cleaned.get("notes") or "",
            variation_name=variation_name,
            purchase_unit=purchase_unit,
            price=cleaned.get("price"),
            price_mode=cleaned.get("price_mode") or "unit",
            store=cleaned.get("store") or "",
            user=request.user,
        )
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
            open_place=True,
        )

    loc_label = lot.location.name if lot.location_id else _("Unassigned")
    prod_label = f"{product.name} ({lot.variation.name})" if lot.variation_id else product.name
    unit_label = product.get_unit_display()
    if purchase_unit is not None:
        qty_label = (
            f"{format_localized_quantity(cleaned['quantity'])} {purchase_unit.name} "
            f"({format_localized_quantity(event.delta)} {unit_label})"
        )
    else:
        qty_label = f"{format_localized_quantity(cleaned['quantity'])} {unit_label}"
    toast = _("Placed %(qty)s of %(product)s in %(location)s.") % {
        "qty": qty_label,
        "product": prod_label,
        "location": loc_label,
    }
    return _mutation_response(
        request,
        context_mode=context_mode,
        location=spot_location,
        product=product,
        toast=toast,
        undo_event_obj=event,
    )


@login_required
@require_POST
def lot_take(request, pk: int):
    lot = get_object_or_404(StockLot.objects.select_related("product", "location"), pk=pk)
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", "")) or lot.location
    product = lot.product

    try:
        qty = parse_positive_decimal(request.POST.get("quantity"), default=Decimal("1"))
        _lot, event = take_stock(lot=lot, quantity=qty, user=request.user)
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
        )

    taken = abs(event.delta)
    toast = _("Took %(qty)s %(unit)s of %(product)s.") % {
        "qty": format_localized_quantity(taken),
        "unit": product.get_unit_display(),
        "product": product.name,
    }
    return _mutation_response(
        request,
        context_mode=context_mode,
        location=spot_location,
        product=product,
        toast=toast,
        undo_event_obj=event,
    )


@login_required
@require_POST
def lot_quick_add(request, pk: int):
    lot = get_object_or_404(StockLot.objects.select_related("product", "location", "variation"), pk=pk)
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", "")) or lot.location
    product = lot.product

    try:
        qty = parse_positive_decimal(request.POST.get("quantity"), default=Decimal("1"))
        _lot, event = place_stock(
            product=product,
            quantity=qty,
            location=lot.location,
            variation=lot.variation,
            expires_at=lot.expires_at,
            notes=lot.notes,
            user=request.user,
            merge_existing=True,
        )
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
        )

    toast = _("Added %(qty)s %(unit)s of %(product)s.") % {
        "qty": format_localized_quantity(qty),
        "unit": product.get_unit_display(),
        "product": product.name,
    }
    return _mutation_response(
        request,
        context_mode=context_mode,
        location=spot_location,
        product=product,
        toast=toast,
        undo_event_obj=event,
    )


@login_required
@require_POST
def lot_move(request, pk: int):
    lot = get_object_or_404(StockLot.objects.select_related("product", "location"), pk=pk)
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", "")) or lot.location
    product = lot.product

    form = MoveLotForm(request.POST)
    if not form.is_valid():
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=_first_form_error(form),
        )

    target_location = form.cleaned_data.get("target_location")
    move_qty = form.cleaned_data.get("quantity")

    try:
        _lot, event = move_lot(
            lot=lot,
            target_location=target_location,
            quantity=move_qty,
            user=request.user,
        )
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
        )

    dest_name = target_location.name if target_location else _("Unassigned")
    toast = _("Moved %(qty)s %(unit)s of %(product)s to %(destination)s.") % {
        "qty": format_localized_quantity(event.delta),
        "unit": product.get_unit_display(),
        "product": product.name,
        "destination": dest_name,
    }
    return _mutation_response(
        request,
        context_mode=context_mode,
        location=spot_location,
        product=product,
        toast=toast,
        undo_event_obj=event,
    )


@login_required
@require_POST
def lot_adjust(request, pk: int):
    lot = get_object_or_404(StockLot.objects.select_related("product", "location"), pk=pk)
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", "")) or lot.location
    product = lot.product

    form = AdjustLotForm(request.POST)
    if not form.is_valid():
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=_first_form_error(form),
        )

    try:
        adjust_kwargs = {
            "lot": lot,
            "new_quantity": form.cleaned_data["quantity"],
            "expires_at": form.cleaned_data.get("expires_at"),
            "notes": form.cleaned_data.get("notes") or "",
            "variation_name": form.cleaned_data.get("variation_name") or "",
            "user": request.user,
        }
        if "unit_price" in request.POST:
            adjust_kwargs["unit_price"] = form.cleaned_data.get("unit_price")
        remaining, event = adjust_lot(**adjust_kwargs)
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
        )

    if remaining is None:
        toast = _("Cleared batch of %(product)s.") % {"product": product.name}
    else:
        toast = _("Updated %(product)s to %(qty)s %(unit)s.") % {
            "product": product.name,
            "qty": format_localized_quantity(remaining.quantity),
            "unit": product.get_unit_display(),
        }

    return _mutation_response(
        request,
        context_mode=context_mode,
        location=spot_location,
        product=product,
        toast=toast,
        undo_event_obj=event,
    )


@login_required
@require_POST
def event_undo(request, pk: int):
    event = get_object_or_404(
        StockEvent.objects.select_related("product", "location", "from_location"),
        pk=pk,
    )
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", "")) or event.location
    product = event.product

    try:
        msg = undo_event(event=event, user=request.user)
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
        )

    return _mutation_response(
        request,
        context_mode=context_mode,
        location=spot_location,
        product=product,
        toast=msg,
    )


@login_required
@require_POST
def product_unit_add(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    form = ProductUnitForm(request.POST)
    if not form.is_valid():
        messages.error(request, _first_form_error(form))
        return redirect("inventory:product_detail", pk=product.pk)

    try:
        unit = create_product_unit(
            product=product,
            name=form.cleaned_data["name"],
            conversion_factor=form.cleaned_data["conversion_factor"],
            is_default_purchase=form.cleaned_data["is_default_purchase"],
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            _("Added purchase unit: 1 %(unit)s = %(factor)s %(base_unit)s.")
            % {
                "unit": unit.name,
                "factor": format_localized_quantity(unit.conversion_factor),
                "base_unit": product.get_unit_display(),
            },
        )
    return redirect("inventory:product_detail", pk=product.pk)


@login_required
@require_POST
def product_unit_set_default(request, pk: int, unit_pk: int):
    product = get_object_or_404(Product, pk=pk)
    unit = get_object_or_404(ProductUnit, pk=unit_pk, product=product)
    set_default_product_unit(product_unit=unit)
    messages.success(
        request,
        _("Set '%(unit)s' as the default purchase unit.") % {"unit": unit.name},
    )
    return redirect("inventory:product_detail", pk=product.pk)


@login_required
@require_POST
def product_unit_delete(request, pk: int, unit_pk: int):
    product = get_object_or_404(Product, pk=pk)
    unit = get_object_or_404(ProductUnit, pk=unit_pk, product=product)
    unit_name = unit.name
    unit.delete()
    messages.success(request, _("Removed purchase unit '%(unit)s'.") % {"unit": unit_name})
    return redirect("inventory:product_detail", pk=product.pk)


@login_required
@require_POST
def product_variation_add(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    name = (request.POST.get("name") or "").strip()
    barcode = (request.POST.get("barcode") or "").strip()
    try:
        variation = create_or_update_variation(product=product, name=name, barcode=barcode)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        if variation.barcode:
            messages.success(
                request,
                _("Saved variation '%(name)s' (%(barcode)s).")
                % {"name": variation.name, "barcode": variation.barcode},
            )
        else:
            messages.success(
                request,
                _("Saved variation '%(name)s'.") % {"name": variation.name},
            )
    return redirect("inventory:product_detail", pk=product.pk)


@login_required
@require_POST
def product_variation_delete(request, pk: int, variation_pk: int):
    product = get_object_or_404(Product, pk=pk)
    variation = get_object_or_404(ProductVariation, pk=variation_pk, product=product)
    var_name = variation.name
    variation.delete()
    messages.success(
        request,
        _("Removed variation '%(name)s'. Existing lots were kept as unspecified.") % {"name": var_name},
    )
    return redirect("inventory:product_detail", pk=product.pk)


def _category_list_context(form=None, error=None) -> dict:
    annotated = list(
        Category.objects.select_related("parent")
        .annotate(product_count=Count("products"))
        .order_by("sort_order", "name")
    )
    tree = build_category_tree(annotated)
    category_rows = flatten_category_tree(tree)

    # Compute rolled-up total product counts (direct + descendants)
    children_map: dict[int | None, list[int]] = {}
    direct_counts: dict[int, int] = {}
    for cat in annotated:
        direct_counts[cat.pk] = cat.product_count
        children_map.setdefault(cat.parent_id, []).append(cat.pk)

    total_cache: dict[int, int] = {}

    def calc_total(cat_id: int, seen: set[int]) -> int:
        if cat_id in total_cache:
            return total_cache[cat_id]
        if cat_id in seen:
            return 0
        seen.add(cat_id)
        total = direct_counts.get(cat_id, 0)
        for child_id in children_map.get(cat_id, []):
            total += calc_total(child_id, seen)
        seen.discard(cat_id)
        total_cache[cat_id] = total
        return total

    for row in category_rows:
        cat = row["category"]
        row["product_count"] = direct_counts.get(cat.pk, 0)
        row["total_product_count"] = calc_total(cat.pk, set())

    return {
        "active_nav": "inventory",
        "categories": annotated,
        "category_rows": category_rows,
        "form": form if form is not None else CategoryForm(),
        "cat_error": error,
    }


@login_required
@require_GET
def category_list(request):
    return render(request, "inventory/categories.html", _category_list_context())


@login_required
@require_POST
def category_create(request):
    form = CategoryForm(request.POST)
    if form.is_valid():
        category = form.save()
        if _is_htmx(request):
            return render(request, "inventory/partials/category_list.html", _category_list_context())
        messages.success(request, _("Created category '%(name)s'.") % {"name": category.name})
        return redirect("inventory:category_list")

    if _is_htmx(request):
        return render(
            request,
            "inventory/partials/category_list.html",
            _category_list_context(form=form, error=_first_form_error(form)),
        )
    messages.error(request, _first_form_error(form))
    return redirect("inventory:category_list")


@login_required
def category_edit(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    if request.method == "POST":
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            messages.success(request, _("Updated category '%(name)s'.") % {"name": category.name})
            return redirect("inventory:category_list")
    else:
        form = CategoryForm(instance=category)

    return render(
        request,
        "inventory/category_form.html",
        {
            "active_nav": "inventory",
            "category": category,
            "form": form,
        },
    )


@login_required
@require_POST
def category_delete(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    name = category.name
    category.delete()
    if _is_htmx(request):
        return render(request, "inventory/partials/category_list.html", _category_list_context())
    messages.success(request, _("Deleted category '%(name)s'.") % {"name": name})
    return redirect("inventory:category_list")


def _parse_optional_date(raw: str | None) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(_("Enter a valid expiry date (YYYY-MM-DD).")) from exc


@login_required
@require_GET
def barcode_lookup_api(request):
    raw_code = request.GET.get("code", "")
    fetch_ext_param = request.GET.get("external", "1").strip().lower()
    fetch_external = fetch_ext_param not in ("0", "false", "no")

    result = lookup_barcode(raw_code, fetch_external=fetch_external)
    local_payload = None
    if result["local"] is not None:
        loc_product = result["local"]["product"]
        loc_variation = result["local"]["variation"]
        local_payload = {
            "match_type": result["local"]["match_type"],
            "product_id": loc_product.pk,
            "product_name": loc_product.name,
            "product_url": loc_product.get_absolute_url(),
            "barcode_url": reverse("inventory:barcode_detail", kwargs={"code": result["barcode"]}),
            "unit": loc_product.unit,
            "default_shelf_life_days": loc_product.default_shelf_life_days,
            "variation_id": loc_variation.pk if loc_variation is not None else None,
            "variation_name": loc_variation.name if loc_variation is not None else "",
            "default_purchase_unit_id": (
                str(
                    loc_product.purchase_units.filter(is_default_purchase=True)
                    .values_list("pk", flat=True)
                    .first()
                    or ""
                )
            ),
        }

    return JsonResponse(
        {
            "ok": bool(result["barcode"]),
            "source": result["source"],
            "barcode": result["barcode"],
            "local": local_payload,
            "external": result["external"],
            "external_status": result["external_status"],
            "external_message": result["external_message"],
        }
    )


@login_required
@require_GET
def barcode_detail(request, code: str):
    normalized = normalize_barcode(code)
    if not normalized:
        messages.error(request, _("Please scan or enter a valid barcode."))
        return redirect("locations:scan")
    if code != normalized:
        return redirect("inventory:barcode_detail", code=normalized)

    location_code = request.GET.get("location", "").strip()
    preselected_location = _get_location_from_code(location_code)

    result = lookup_barcode(normalized, fetch_external=True)
    products = list(
        Product.objects.select_related("category", "category__parent")
        .prefetch_related("purchase_units", "variations")
        .order_by("name")
    )

    context = {
        "active_nav": "scan",
        "barcode": normalized,
        "source": result["source"],
        "local_match": result["local"],
        "external": result["external"],
        "external_status": result["external_status"],
        "external_message": result["external_message"],
        "products": products,
        "barcode_products_meta": _build_products_meta(products),
        "category_choices": build_category_choices(_("— Uncategorized —")),
        "location_choices": build_location_choices(_("— Unassigned —")),
        "unit_choices": Product.Unit.choices,
        "common_pack_units": COMMON_PACK_UNITS,
        "currency_code": get_effective_currency_code(),
        "currency_symbol": get_currency_symbol(),
        "today_iso": timezone.localdate().isoformat(),
        "preselected_location": preselected_location,
        "location_code": preselected_location.code if preselected_location else "",
    }

    if result["local"] is not None:
        matched_product = result["local"]["product"]
        matched_variation = result["local"]["variation"]
        panel = get_product_panel_context(matched_product, open_place=True)
        annotated = panel["product"]
        context.update(
            {
                "product": annotated,
                "matched_variation": matched_variation,
                "lots": panel["lots"],
                "purchase_units": panel["purchase_units"],
                "variations": panel["variations"],
                "default_purchase_unit": panel["default_purchase_unit"],
                "suggested_expiry_iso": panel["suggested_expiry_iso"],
                "total_quantity": annotated.total_quantity,
            }
        )

    return render(request, "inventory/barcode_detail.html", context)


@login_required
@require_POST
def barcode_commit(request, code: str):
    normalized = normalize_barcode(code)
    action = request.POST.get("action", "create_new").strip().lower()
    location_code = request.POST.get("location_code", "").strip()

    category_obj = None
    cat_id = _parse_int(request.POST.get("category"))
    if cat_id:
        category_obj = Category.objects.filter(pk=cat_id).first()

    place_location = None
    loc_id = _parse_int(request.POST.get("place_location"))
    if loc_id:
        place_location = Location.objects.filter(pk=loc_id).first()
    elif location_code:
        place_location = _get_location_from_code(location_code)

    existing_product = None
    existing_prod_id = _parse_int(request.POST.get("existing_product"))
    if existing_prod_id:
        existing_product = Product.objects.filter(pk=existing_prod_id).first()

    existing_unit = None
    existing_unit_id = _parse_int(request.POST.get("existing_purchase_unit"))
    if existing_unit_id:
        existing_unit = ProductUnit.objects.filter(pk=existing_unit_id).first()

    shelf_life_raw = (request.POST.get("default_shelf_life_days") or "").strip()
    shelf_life_days = int(shelf_life_raw) if shelf_life_raw.isdigit() and int(shelf_life_raw) > 0 else None

    min_qty_raw = (request.POST.get("min_quantity") or "").strip()
    place_qty_raw = (request.POST.get("place_quantity") or "").strip()
    place_in_pack = request.POST.get("place_in_purchase_unit", "").strip().lower() in ("1", "true", "yes", "on")
    save_barcode = request.POST.get("save_barcode", "on").strip().lower() not in ("0", "false", "no", "off")

    try:
        expires_at = _parse_optional_date(request.POST.get("expires_at"))
        outcome = commit_barcode_item(
            barcode=normalized,
            action=action,
            user=request.user,
            product_name=request.POST.get("product_name", ""),
            unit=request.POST.get("unit", Product.Unit.PCS),
            category=category_obj,
            min_quantity=min_qty_raw or Decimal("0"),
            default_shelf_life_days=shelf_life_days,
            product_notes=request.POST.get("product_notes", ""),
            existing_product=existing_product,
            save_barcode=save_barcode,
            variation_name=request.POST.get("variation_name", ""),
            existing_purchase_unit=existing_unit,
            new_purchase_unit_name=request.POST.get("new_purchase_unit_name", ""),
            new_purchase_unit_factor=request.POST.get("new_purchase_unit_factor") or None,
            place_quantity=place_qty_raw or None,
            place_location=place_location,
            place_in_purchase_unit=place_in_pack,
            expires_at=expires_at,
            lot_notes=request.POST.get("lot_notes", ""),
            price=request.POST.get("price") or None,
            price_mode=request.POST.get("price_mode", "unit"),
            store=request.POST.get("store", ""),
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        target = reverse("inventory:barcode_detail", kwargs={"code": normalized})
        if location_code:
            target = f"{target}?location={location_code}"
        return redirect(target)

    product = outcome["product"]
    variation = outcome["variation"]
    lot = outcome["lot"]
    event = outcome["event"]
    prod_label = f"{product.name} ({variation.name})" if variation is not None else product.name
    if lot is not None and event is not None:
        loc_label = lot.location.name if lot.location_id else _("Unassigned")
        messages.success(
            request,
            _("Saved %(product)s and placed %(qty)s %(unit)s in %(location)s.")
            % {
                "product": prod_label,
                "qty": format_localized_quantity(event.delta),
                "unit": product.get_unit_display(),
                "location": loc_label,
            },
        )
    else:
        messages.success(
            request,
            _("Saved barcode %(barcode)s to %(product)s.")
            % {"barcode": normalized, "product": prod_label},
        )

    if location_code:
        spot = _get_location_from_code(location_code)
        if spot is not None:
            return redirect("qr_spot", code=spot.code)
    return redirect("inventory:product_detail", pk=product.pk)


@login_required
@require_POST
def price_record_add(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    form = PriceRecordForm(request.POST)
    if not form.is_valid():
        return _mutation_response(
            request,
            context_mode="product",
            product=product,
            error=_first_form_error(form),
        )

    cleaned = form.cleaned_data
    purchase_unit = cleaned.get("purchase_unit")
    try:
        pr = record_price(
            product=product,
            price=cleaned["price"],
            purchase_unit=purchase_unit,
            variation_name=cleaned.get("variation_name") or "",
            store=cleaned.get("store") or "",
            recorded_at=cleaned.get("recorded_at"),
            notes=cleaned.get("notes") or "",
            user=request.user,
        )
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode="product",
            product=product,
            error=str(exc),
        )

    toast = _("Recorded price %(price)s / %(unit)s for %(product)s.") % {
        "price": format_price(pr.price),
        "unit": pr.unit_label,
        "product": product.name,
    }
    return _mutation_response(
        request,
        context_mode="product",
        product=product,
        toast=toast,
    )


@login_required
@require_POST
def price_record_delete(request, pk: int, price_pk: int):
    product = get_object_or_404(Product, pk=pk)
    price_record = get_object_or_404(PriceRecord, pk=price_pk, product=product)
    delete_price_record(price_record=price_record)
    return _mutation_response(
        request,
        context_mode="product",
        product=product,
        toast=_("Removed price entry."),
    )


@login_required
@require_GET
def inventory_stats(request):
    months = normalize_stats_months(request.GET.get("months"), default=6)
    category_id = _parse_int(request.GET.get("category"))
    stats = get_household_stats(months=months, category_id=category_id)
    context = {
        "active_nav": "stats",
        "stats": stats,
        "valid_months": VALID_STATS_MONTHS,
        "selected_months": months,
        "selected_category": str(category_id) if category_id else "",
        "category_choices": build_category_choices(_("All categories")),
        "currency_code": stats["currency_code"],
        "currency_symbol": get_currency_symbol(stats["currency_code"]),
    }
    if _is_htmx(request):
        return render(request, "inventory/partials/stats_board.html", context)
    return render(request, "inventory/stats.html", context)
