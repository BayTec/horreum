from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from locations.models import Location

from .forms import (
    AdjustLotForm,
    CategoryForm,
    MoveLotForm,
    PlaceStockForm,
    ProductCreateForm,
    ProductForm,
    build_location_choices,
)
from .models import Category, Product, StockEvent, StockLot
from .services import (
    adjust_lot,
    annotate_products,
    filter_products,
    format_quantity,
    get_spot_stock,
    move_lot,
    parse_positive_decimal,
    place_stock,
    take_stock,
    undo_event,
)

STATUS_FILTERS = [
    ("", "All"),
    ("low", "Low Stock"),
    ("expiring", "Expiring Soon"),
    ("expired", "Expired"),
    ("out", "Out of Stock"),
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
    return {
        "location": location,
        "direct_lots": spot_stock["direct_lots"],
        "nested_lots": spot_stock["nested_lots"],
        "child_lot_counts": spot_stock["child_lot_counts"],
        "products": list(Product.objects.select_related("category").order_by("name")),
        "categories": list(Category.objects.all()),
        "unit_choices": Product.Unit.choices,
        "location_choices": build_location_choices("— Unassigned —"),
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
) -> dict:
    """Build template context for the stock lots panel on a product detail page."""
    annotated = (
        annotate_products(Product.objects.select_related("category", "default_location"))
        .get(pk=product.pk)
    )
    lots = list(annotated.lots.select_related("location"))
    events = list(annotated.events.select_related("location", "from_location", "user")[:15])
    suggested_expiry_iso = ""
    if annotated.default_shelf_life_days:
        suggested_expiry_iso = (
            timezone.localdate() + timedelta(days=annotated.default_shelf_life_days)
        ).isoformat()
    return {
        "product": annotated,
        "lots": lots,
        "events": events,
        "location_choices": build_location_choices("— Unassigned —"),
        "suggested_expiry_iso": suggested_expiry_iso,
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

    for product in products:
        product.has_expired_lot = product.pk in expired_ids
        product.has_expiring_lot = product.pk in expiring_ids
        product.is_low_stock = (
            product.min_quantity > 0 and product.total_quantity < product.min_quantity
        )

    has_filters = bool(query or category_id or location_id or status)
    context = {
        "active_nav": "inventory",
        "products": products,
        "total_product_count": Product.objects.count(),
        "categories": list(Category.objects.all()),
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
                    user=request.user,
                )
            messages.success(request, f"Created product '{product.name}'.")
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

    return render(
        request,
        "inventory/product_form.html",
        {
            "active_nav": "inventory",
            "form": form,
            "is_edit": False,
            "cancel_url": reverse("inventory:list"),
        },
    )


@login_required
@require_GET
def product_detail(request, pk: int):
    product = get_object_or_404(Product.objects.select_related("category", "default_location"), pk=pk)
    context = {"active_nav": "inventory"}
    context.update(get_product_panel_context(product))
    return render(request, "inventory/product_detail.html", context)


@login_required
def product_edit(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        form = ProductForm(request.POST, instance=product)
        if form.is_valid():
            product = form.save()
            messages.success(request, f"Updated '{product.name}'.")
            return redirect("inventory:product_detail", pk=product.pk)
    else:
        form = ProductForm(instance=product)

    return render(
        request,
        "inventory/product_form.html",
        {
            "active_nav": "inventory",
            "form": form,
            "is_edit": True,
            "product": product,
            "cancel_url": reverse("inventory:product_detail", kwargs={"pk": product.pk}),
        },
    )


@login_required
@require_POST
def product_delete(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    name = product.name
    product.delete()
    messages.success(request, f"Deleted '{name}'.")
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

    if cleaned["mode"] == "new":
        product = Product.objects.create(
            name=cleaned["new_product_name"],
            unit=cleaned["new_product_unit"],
            category=cleaned.get("new_product_category"),
            min_quantity=cleaned.get("new_product_min_quantity") or Decimal("0"),
            default_location=target_location,
            default_shelf_life_days=cleaned.get("new_product_shelf_life_days"),
        )
    else:
        product = cleaned["product"]

    try:
        lot, event = place_stock(
            product=product,
            quantity=cleaned["quantity"],
            location=target_location,
            expires_at=cleaned.get("expires_at"),
            notes=cleaned.get("notes") or "",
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

    loc_label = lot.location.name if lot.location_id else "Unassigned"
    toast = f"Placed {format_quantity(cleaned['quantity'])} {product.unit} of {product.name} in {loc_label}."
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
        _, event = take_stock(lot=lot, quantity=qty, user=request.user)
    except ValueError as exc:
        return _mutation_response(
            request,
            context_mode=context_mode,
            location=spot_location,
            product=product,
            error=str(exc),
        )

    taken = abs(event.delta)
    toast = f"Took {format_quantity(taken)} {product.unit} of {product.name}."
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
    lot = get_object_or_404(StockLot.objects.select_related("product", "location"), pk=pk)
    context_mode = request.POST.get("context", "product").strip().lower()
    spot_location = _get_location_from_code(request.POST.get("location_code", "")) or lot.location
    product = lot.product

    try:
        qty = parse_positive_decimal(request.POST.get("quantity"), default=Decimal("1"))
        _, event = place_stock(
            product=product,
            quantity=qty,
            location=lot.location,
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

    toast = f"Added {format_quantity(qty)} {product.unit} of {product.name}."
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
        _, event = move_lot(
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

    dest_name = target_location.name if target_location else "Unassigned"
    toast = f"Moved {format_quantity(event.delta)} {product.unit} of {product.name} to {dest_name}."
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
        remaining, event = adjust_lot(
            lot=lot,
            new_quantity=form.cleaned_data["quantity"],
            expires_at=form.cleaned_data.get("expires_at"),
            notes=form.cleaned_data.get("notes") or "",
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

    if remaining is None:
        toast = f"Cleared batch of {product.name}."
    else:
        toast = f"Updated {product.name} to {format_quantity(remaining.quantity)} {product.unit}."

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


def _category_list_context(form=None, error=None) -> dict:
    categories = Category.objects.annotate(product_count=Count("products")).order_by("sort_order", "name")
    return {
        "active_nav": "inventory",
        "categories": categories,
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
        messages.success(request, f"Created category '{category.name}'.")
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
            messages.success(request, f"Updated category '{category.name}'.")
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
    messages.success(request, f"Deleted category '{name}'.")
    return redirect("inventory:category_list")
