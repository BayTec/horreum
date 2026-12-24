from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _, ngettext
from django.views.decorators.http import require_GET, require_POST

from core.services import (
    format_localized_quantity,
    get_currency_symbol,
    get_effective_currency_code,
)
from inventory.forms import build_location_choices
from inventory.models import Product, ProductUnit
from inventory.services import format_quantity, parse_optional_price, parse_positive_decimal
from locations.models import Location

from .forms import AddShoppingItemForm
from .models import ShoppingListItem
from .services import (
    add_all_suggestions,
    add_shopping_item,
    clear_checked_items,
    get_shopping_suggestions,
    put_away_checked_items,
    toggle_item_checked,
    update_item_quantity,
)


def _is_htmx(request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _first_form_error(form) -> str:
    for errors in form.errors.values():
        if errors:
            return str(errors[0])
    return _("Please check your input and try again.")


def _board_context(*, toast: str | None = None, error: str | None = None) -> dict:
    all_items = list(
        ShoppingListItem.objects.select_related(
            "product", "product__category", "purchase_unit", "added_by"
        )
    )
    unchecked_items = [item for item in all_items if not item.checked]
    checked_items = [item for item in all_items if item.checked]
    suggestions = get_shopping_suggestions()
    products = list(
        Product.objects.select_related("category")
        .prefetch_related("purchase_units")
        .order_by("name")
    )
    shop_products_meta = {
        str(prod.pk): {
            "unit": prod.unit,
            "purchase_units": [
                {
                    "id": str(u.pk),
                    "name": u.name,
                    "factor": format_quantity(u.conversion_factor),
                    "is_default": u.is_default_purchase,
                }
                for u in prod.purchase_units.all()
            ],
        }
        for prod in products
    }
    return {
        "unchecked_items": unchecked_items,
        "checked_items": checked_items,
        "suggestions": suggestions,
        "products": products,
        "shop_products_meta": shop_products_meta,
        "unit_choices": [val for val, _ in Product.Unit.choices],
        "toast": toast,
        "error": error,
    }


def _board_response(
    request,
    *,
    toast: str | None = None,
    error: str | None = None,
    redirect_to: str | None = None,
):
    if _is_htmx(request):
        ctx = _board_context(toast=toast, error=error)
        ctx["is_htmx"] = True
        return render(
            request,
            "shopping/partials/board.html",
            ctx,
        )

    if error:
        messages.error(request, error)
    elif toast:
        messages.success(request, toast)

    if redirect_to and url_has_allowed_host_and_scheme(
        url=redirect_to,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(redirect_to)
    return redirect("shopping:list")


@login_required
@require_GET
def shopping_list(request):
    context = {"active_nav": "shopping"}
    context.update(_board_context())
    return render(request, "shopping/list.html", context)


@login_required
@require_POST
def item_add(request):
    form = AddShoppingItemForm(request.POST)
    next_url = request.POST.get("next", "").strip() or None
    if not form.is_valid():
        return _board_response(request, error=_first_form_error(form), redirect_to=next_url)

    cleaned = form.cleaned_data
    try:
        item, created = add_shopping_item(
            name=cleaned.get("name") or "",
            product=cleaned.get("product") if cleaned["mode"] == "product" else None,
            purchase_unit=cleaned.get("purchase_unit") if cleaned["mode"] == "product" else None,
            quantity=cleaned["quantity"],
            unit=cleaned.get("unit") or "",
            source=ShoppingListItem.Source.MANUAL,
            notes=cleaned.get("notes") or "",
            user=request.user,
        )
    except ValueError as exc:
        return _board_response(request, error=str(exc), redirect_to=next_url)

    if created:
        qty_str = format_localized_quantity(item.quantity)
        if item.display_unit:
            toast = _("Added %(qty)s %(unit)s of %(name)s to your shopping list.") % {
                "qty": qty_str,
                "unit": item.display_unit,
                "name": item.display_name,
            }
        else:
            toast = _("Added %(qty)s × %(name)s to your shopping list.") % {
                "qty": qty_str,
                "name": item.display_name,
            }
    else:
        qty_unit = f"{format_localized_quantity(item.quantity)} {item.display_unit}".strip()
        toast = _("Updated %(name)s to %(qty_unit)s.") % {
            "name": item.display_name,
            "qty_unit": qty_unit,
        }
    return _board_response(request, toast=toast, redirect_to=next_url)


@login_required
@require_POST
def item_toggle(request, pk: int):
    item = get_object_or_404(ShoppingListItem.objects.select_related("product"), pk=pk)
    toggle_item_checked(item=item)
    return _board_response(request)


@login_required
@require_POST
def item_quantity(request, pk: int):
    item = get_object_or_404(ShoppingListItem.objects.select_related("product"), pk=pk)
    delta_raw = request.POST.get("delta", "").strip()
    qty_raw = request.POST.get("quantity", "").strip()

    try:
        if delta_raw:
            delta = Decimal(delta_raw)
            new_qty = item.quantity + delta
            if new_qty < Decimal("1"):
                new_qty = Decimal("1") if item.quantity >= Decimal("1") else item.quantity
            update_item_quantity(item=item, quantity=new_qty)
        elif qty_raw:
            update_item_quantity(item=item, quantity=parse_positive_decimal(qty_raw))
        else:
            return _board_response(request, error=_("No quantity change specified."))
    except (ValueError, InvalidOperation) as exc:
        return _board_response(request, error=str(exc) or _("Invalid quantity."))

    return _board_response(request)


@login_required
@require_POST
def item_delete(request, pk: int):
    item = get_object_or_404(ShoppingListItem.objects.select_related("product"), pk=pk)
    name = item.display_name
    item.delete()
    return _board_response(request, toast=_("Removed %(name)s.") % {"name": name})


@login_required
@require_POST
def suggestion_add(request, product_id: int):
    product = get_object_or_404(Product, pk=product_id)
    qty_raw = request.POST.get("quantity", "").strip()
    source_raw = request.POST.get("source", ShoppingListItem.Source.LOW_STOCK).strip()
    valid_sources = {choice[0] for choice in ShoppingListItem.Source.choices}
    source = source_raw if source_raw in valid_sources else ShoppingListItem.Source.LOW_STOCK

    try:
        qty = parse_positive_decimal(qty_raw, default=Decimal("1"))
        item, _created = add_shopping_item(
            product=product,
            quantity=qty,
            source=source,
            user=request.user,
        )
    except ValueError as exc:
        return _board_response(request, error=str(exc))

    return _board_response(
        request,
        toast=_("Added %(qty)s %(unit)s of %(name)s.")
        % {
            "qty": format_localized_quantity(item.quantity),
            "unit": item.display_unit,
            "name": item.display_name,
        },
    )


@login_required
@require_POST
def suggestions_add_all(request):
    added = add_all_suggestions(user=request.user)
    if added:
        toast = ngettext(
            "Added %(count)d suggested item to your list.",
            "Added %(count)d suggested items to your list.",
            len(added),
        ) % {"count": len(added)}
    else:
        toast = _("No new suggestions to add.")
    return _board_response(request, toast=toast)


@login_required
@require_POST
def clear_checked(request):
    count = clear_checked_items()
    if count:
        toast = ngettext(
            "Cleared %(count)d checked item.",
            "Cleared %(count)d checked items.",
            count,
        ) % {"count": count}
    else:
        toast = _("No checked items to clear.")
    return _board_response(request, toast=toast)


def _build_put_away_rows(items: list[ShoppingListItem]) -> list[dict]:
    today = timezone.localdate()
    rows = []
    for item in items:
        suggested_expiry_iso = ""
        default_location_id = ""
        purchase_units = []
        variations = []
        if item.product_id:
            if item.product.default_shelf_life_days:
                suggested_expiry_iso = (
                    today + timedelta(days=item.product.default_shelf_life_days)
                ).isoformat()
            if item.product.default_location_id:
                default_location_id = str(item.product.default_location_id)
            purchase_units = [
                {
                    "id": str(u.pk),
                    "name": u.name,
                    "factor": format_quantity(u.conversion_factor),
                }
                for u in item.product.purchase_units.all()
            ]
            variations = [v.name for v in item.product.variations.all()]
        rows.append(
            {
                "item": item,
                "action": "place",
                "quantity": format_quantity(item.quantity),
                "location_id": default_location_id,
                "expires_at": suggested_expiry_iso,
                "notes": item.notes,
                "unit": item.display_unit or Product.Unit.PCS,
                "purchase_units": purchase_units,
                "selected_purchase_unit_id": str(item.purchase_unit_id) if item.purchase_unit_id else "",
                "variations": variations,
                "variation_name": "",
            }
        )
    return rows


@login_required
def put_away(request):
    checked_items = list(
        ShoppingListItem.objects.filter(checked=True)
        .select_related("product", "product__default_location", "product__category", "purchase_unit")
        .prefetch_related("product__purchase_units", "product__variations")
    )
    location_choices = build_location_choices(_("— Unassigned —"))
    currency_code = get_effective_currency_code()
    currency_symbol = get_currency_symbol(currency_code)

    if request.method == "POST":
        items_by_id = {item.pk: item for item in checked_items}
        submitted_ids = [raw for raw in request.POST.getlist("item_ids") if raw.isdigit()]
        shared_store = request.POST.get("store", "").strip()
        entries: list[dict] = []
        error = None

        for raw_id in submitted_ids:
            item = items_by_id.get(int(raw_id))
            if item is None:
                continue

            action = request.POST.get(f"action_{item.pk}", "place").strip().lower()
            if action not in ("place", "discard", "keep"):
                action = "keep"

            if action == "place":
                qty_raw = request.POST.get(f"quantity_{item.pk}", "").strip()
                try:
                    qty = parse_positive_decimal(qty_raw, default=item.quantity)
                except ValueError as exc:
                    error = f"{item.display_name}: {exc}"
                    break

                price_raw = request.POST.get(f"price_{item.pk}", "").strip()
                try:
                    price = parse_optional_price(price_raw)
                except ValueError as exc:
                    error = f"{item.display_name}: {exc}"
                    break
                price_mode = request.POST.get(f"price_mode_{item.pk}", "unit").strip().lower()
                if price_mode not in ("unit", "total"):
                    price_mode = "unit"

                exp_raw = request.POST.get(f"expires_at_{item.pk}", "").strip()
                expires_at = None
                if exp_raw:
                    try:
                        expires_at = date.fromisoformat(exp_raw)
                    except ValueError:
                        error = _("%(name)s: enter a valid expiry date.") % {"name": item.display_name}
                        break

                loc_raw = request.POST.get(f"location_{item.pk}", "").strip()
                location = Location.objects.filter(pk=int(loc_raw)).first() if loc_raw.isdigit() else None
                notes = request.POST.get(f"notes_{item.pk}", "").strip()
                unit = request.POST.get(f"unit_{item.pk}", "").strip()
                variation_name = request.POST.get(f"variation_{item.pk}", "").strip()

                purchase_unit = None
                if item.product_id:
                    pu_raw = request.POST.get(f"purchase_unit_{item.pk}", "").strip()
                    if pu_raw.isdigit():
                        purchase_unit = ProductUnit.objects.filter(
                            pk=int(pu_raw), product_id=item.product_id
                        ).first()

                entries.append(
                    {
                        "item": item,
                        "action": "place",
                        "quantity": qty,
                        "location": location,
                        "expires_at": expires_at,
                        "notes": notes,
                        "unit": unit,
                        "variation_name": variation_name,
                        "purchase_unit": purchase_unit,
                        "price": price,
                        "price_mode": price_mode,
                        "store": shared_store,
                    }
                )
            else:
                entries.append({"item": item, "action": action})

        if error is None:
            result = put_away_checked_items(entries=entries, user=request.user)
            parts = []
            if result["placed_count"]:
                parts.append(
                    ngettext(
                        "placed %(count)d item into inventory",
                        "placed %(count)d items into inventory",
                        result["placed_count"],
                    )
                    % {"count": result["placed_count"]}
                )
            if result["created_products"]:
                parts.append(
                    ngettext(
                        "created %(count)d new product",
                        "created %(count)d new products",
                        result["created_products"],
                    )
                    % {"count": result["created_products"]}
                )
            if result["discarded_count"]:
                parts.append(
                    ngettext(
                        "cleared %(count)d item",
                        "cleared %(count)d items",
                        result["discarded_count"],
                    )
                    % {"count": result["discarded_count"]}
                )
            summary = ", ".join(parts)
            if summary:
                messages.success(request, _("Done: %(summary)s.") % {"summary": summary})
            else:
                messages.info(request, _("No changes made to checked items."))
            return redirect("shopping:list")

        return render(
            request,
            "shopping/put_away.html",
            {
                "active_nav": "shopping",
                "rows": _build_put_away_rows(checked_items),
                "location_choices": location_choices,
                "unit_choices": Product.Unit.choices,
                "currency_code": currency_code,
                "currency_symbol": currency_symbol,
                "shared_store": shared_store,
                "error": error,
            },
        )

    return render(
        request,
        "shopping/put_away.html",
        {
            "active_nav": "shopping",
            "rows": _build_put_away_rows(checked_items),
            "location_choices": location_choices,
            "unit_choices": Product.Unit.choices,
            "currency_code": currency_code,
            "currency_symbol": currency_symbol,
            "shared_store": "",
        },
    )
