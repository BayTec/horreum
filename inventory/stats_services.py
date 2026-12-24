from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from core.services import (
    format_localized_quantity,
    format_price,
    format_unit_price,
    get_effective_currency_code,
)

from .models import Category, PriceRecord, Product, StockEvent, StockLot
from .services import get_category_descendant_ids

VALID_STATS_MONTHS = (3, 6, 12)


def normalize_stats_months(raw, default: int = 6) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if value in VALID_STATS_MONTHS else default


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return divmod(total, 12)[0], divmod(total, 12)[1] + 1


def _build_month_buckets(months: int, today: date | None = None) -> list[dict]:
    ref = today or timezone.localdate()
    buckets: list[dict] = []
    for offset in range(-(months - 1), 1):
        year, month = _shift_month(ref.year, ref.month, offset)
        first_day = date(year, month, 1)
        buckets.append(
            {
                "year": year,
                "month": month,
                "key": f"{year:04d}-{month:02d}",
                "short_label": date_format(first_day, "M", use_l10n=True),
                "full_label": date_format(first_day, "M Y", use_l10n=True),
                "start_date": first_day,
            }
        )
    return buckets


def _month_index(year: int, month: int) -> int:
    return year * 12 + (month - 1)


def _window_start_datetime(start_date: date):
    naive = datetime.combine(start_date, time.min)
    tz = timezone.get_current_timezone()
    return timezone.make_aware(naive, tz)


def _format_axis_money(value: Decimal, currency_code: str) -> str:
    return format_unit_price(value, currency_code=currency_code)


def _nice_max(max_val: Decimal) -> Decimal:
    if max_val <= 0:
        return Decimal("1")
    return (max_val * Decimal("1.15")).quantize(Decimal("0.01"))


def build_price_trend_chart(
    records_asc: list[PriceRecord],
    *,
    currency_code: str | None = None,
    unit_label: str = "",
    group_by_variation: bool = False,
) -> dict:
    """Build pure-Python geometry for an inline SVG price trend chart (viewBox 0 0 600 220)."""
    code = currency_code or get_effective_currency_code()
    width = 600
    height = 220
    pad_left = 64
    pad_right = 20
    pad_top = 18
    pad_bottom = 34
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom

    if not records_asc:
        return {
            "has_data": False,
            "width": width,
            "height": height,
            "viewbox": f"0 0 {width} {height}",
            "y_ticks": [],
            "x_ticks": [],
            "series": [],
            "legend": [],
            "points": [],
            "single_point": False,
            "unit_label": unit_label,
        }

    prices = [rec.base_unit_price for rec in records_asc]
    min_raw = min(prices)
    max_raw = max(prices)
    if min_raw == max_raw:
        pad = max(min_raw * Decimal("0.10"), Decimal("0.05"))
        y_min = max(Decimal("0"), min_raw - pad)
        y_max = max_raw + pad
    else:
        span = max_raw - min_raw
        pad = span * Decimal("0.12")
        y_min = max(Decimal("0"), min_raw - pad)
        y_max = max_raw + pad

    y_span = y_max - y_min
    if y_span <= 0:
        y_span = Decimal("1")

    min_date = min(rec.recorded_at for rec in records_asc)
    max_date = max(rec.recorded_at for rec in records_asc)
    date_span = (max_date - min_date).days

    def x_for_date(d: date) -> float:
        if date_span <= 0:
            return round(pad_left + plot_w / 2, 1)
        ratio = (d - min_date).days / date_span
        return round(pad_left + ratio * plot_w, 1)

    def y_for_price(val: Decimal) -> float:
        ratio = float((val - y_min) / y_span)
        return round(pad_top + (1.0 - ratio) * plot_h, 1)

    # 4 horizontal Y gridlines
    y_ticks: list[dict] = []
    for idx in range(4):
        frac = Decimal(idx) / Decimal(3)
        val = y_min + y_span * frac
        y_pos = y_for_price(val)
        y_ticks.append(
            {
                "y": y_pos,
                "label": _format_axis_money(val, code),
            }
        )

    # Up to 5 X date ticks
    x_ticks: list[dict] = []
    if date_span <= 0:
        x_ticks.append(
            {
                "x": round(pad_left + plot_w / 2, 1),
                "label": date_format(min_date, "MONTH_DAY_FORMAT", use_l10n=True),
                "anchor": "middle",
            }
        )
    else:
        tick_count = min(5, max(2, len({r.recorded_at for r in records_asc})))
        seen_labels: set[str] = set()
        for idx in range(tick_count):
            day_offset = round(date_span * (idx / (tick_count - 1)))
            tick_date = min_date + timedelta(days=day_offset)
            label = date_format(tick_date, "MONTH_DAY_FORMAT" if date_span < 180 else "M 'y", use_l10n=True)
            if label in seen_labels and idx not in (0, tick_count - 1):
                continue
            seen_labels.add(label)
            anchor = "start" if idx == 0 else ("end" if idx == tick_count - 1 else "middle")
            x_ticks.append(
                {
                    "x": x_for_date(tick_date),
                    "label": label,
                    "anchor": anchor,
                }
            )

    unspecified_label = _("Unspecified")

    def make_point(rec: PriceRecord, series_idx: int) -> dict:
        cx = x_for_date(rec.recorded_at)
        cy = y_for_price(rec.base_unit_price)
        unit_text = rec.unit_label or unit_label
        recorded_label = f"{format_price(rec.price, code)} / {unit_text}"
        return {
            "id": rec.pk,
            "cx": cx,
            "cy": cy,
            "series_idx": series_idx,
            "date_label": date_format(rec.recorded_at, "SHORT_DATE_FORMAT", use_l10n=True),
            "unit_price_label": format_unit_price(rec.base_unit_price, code),
            "recorded_label": recorded_label,
            "variation": rec.variation.name if rec.variation_id else unspecified_label,
            "store": rec.store or "",
        }

    # Group into up to 4 variation series when helpful
    distinct_keys: list[tuple[int | None, str]] = []
    seen_keys: set[int | None] = set()
    for rec in records_asc:
        vid = rec.variation_id
        if vid not in seen_keys:
            seen_keys.add(vid)
            vlabel = rec.variation.name if vid else unspecified_label
            distinct_keys.append((vid, vlabel))

    use_multi = group_by_variation and len(distinct_keys) > 1
    series: list[dict] = []
    legend: list[dict] = []
    all_points: list[dict] = []
    baseline_y = round(pad_top + plot_h, 1)

    if use_multi:
        primary_keys = distinct_keys[:4]
        allowed_ids = {k[0] for k in primary_keys}
        grouped: dict[int | None, list[PriceRecord]] = {k[0]: [] for k in primary_keys}
        for rec in records_asc:
            if rec.variation_id in allowed_ids:
                grouped[rec.variation_id].append(rec)

        for series_idx, (vid, vlabel) in enumerate(primary_keys):
            recs = grouped[vid]
            pts = [make_point(r, series_idx) for r in recs]
            all_points.extend(pts)
            line_path = ""
            if len(pts) >= 2:
                line_path = " ".join(
                    f"{'M' if i == 0 else 'L'} {p['cx']} {p['cy']}" for i, p in enumerate(pts)
                )
            series.append(
                {
                    "series_idx": series_idx,
                    "label": vlabel,
                    "line_path": line_path,
                    "area_path": "",
                    "points": pts,
                }
            )
            legend.append({"series_idx": series_idx, "label": vlabel})
    else:
        pts = [make_point(r, 0) for r in records_asc]
        all_points.extend(pts)
        line_path = ""
        area_path = ""
        if len(pts) >= 2:
            line_path = " ".join(
                f"{'M' if i == 0 else 'L'} {p['cx']} {p['cy']}" for i, p in enumerate(pts)
            )
            area_path = (
                f"{line_path} L {pts[-1]['cx']} {baseline_y} L {pts[0]['cx']} {baseline_y} Z"
            )
        series.append(
            {
                "series_idx": 0,
                "label": distinct_keys[0][1] if len(distinct_keys) == 1 else "All prices",
                "line_path": line_path,
                "area_path": area_path,
                "points": pts,
            }
        )

    return {
        "has_data": True,
        "width": width,
        "height": height,
        "viewbox": f"0 0 {width} {height}",
        "pad_left": pad_left,
        "pad_right": width - pad_right,
        "baseline_y": baseline_y,
        "y_ticks": y_ticks,
        "x_ticks": x_ticks,
        "series": series,
        "legend": legend,
        "points": all_points,
        "single_point": len(records_asc) == 1,
        "unit_label": unit_label,
    }


def build_monthly_bar_chart(
    buckets: list[dict],
    *,
    value_key: str,
    value_formatter,
    empty_message: str = "No activity recorded in this period.",
) -> dict:
    """Build pure-Python geometry for an inline SVG monthly bar chart (viewBox 0 0 600 200)."""
    width = 600
    height = 200
    pad_left = 56
    pad_right = 16
    pad_top = 22
    pad_bottom = 32
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    baseline_y = round(pad_top + plot_h, 1)

    values = [Decimal(str(b.get(value_key, 0) or 0)) for b in buckets]
    max_val = max(values) if values else Decimal("0")
    has_data = max_val > 0
    y_max = _nice_max(max_val)

    y_ticks: list[dict] = []
    for idx in range(4):
        frac = Decimal(idx) / Decimal(3)
        val = (y_max * frac).quantize(Decimal("0.01"))
        y_pos = round(pad_top + (1.0 - float(frac)) * plot_h, 1)
        y_ticks.append(
            {
                "y": y_pos,
                "label": value_formatter(val),
            }
        )

    count = max(len(buckets), 1)
    slot_w = plot_w / count
    bar_w = round(min(48.0, slot_w * 0.62), 1)

    bars: list[dict] = []
    for idx, bucket in enumerate(buckets):
        val = values[idx]
        bar_h = round(float(val / y_max) * plot_h, 1) if (has_data and val > 0) else 0.0
        center_x = pad_left + slot_w * (idx + 0.5)
        x = round(center_x - bar_w / 2, 1)
        y = round(baseline_y - bar_h, 1)
        bars.append(
            {
                "x": x,
                "y": y,
                "width": bar_w,
                "height": bar_h,
                "label_x": round(center_x, 1),
                "label_y": round(max(12.0, y - 5), 1),
                "value": val,
                "value_label": value_formatter(val) if val > 0 else "",
                "tooltip": f"{bucket['full_label']}: {value_formatter(val)}",
                "month_label": bucket["short_label"],
                "full_label": bucket["full_label"],
                "key": bucket["key"],
            }
        )

    return {
        "has_data": has_data,
        "empty_message": empty_message,
        "width": width,
        "height": height,
        "viewbox": f"0 0 {width} {height}",
        "pad_left": pad_left,
        "pad_right": width - pad_right,
        "baseline_y": baseline_y,
        "y_ticks": y_ticks,
        "bars": bars,
    }


def get_product_price_analytics(
    product: Product,
    *,
    variation_id: int | None = None,
    months: int | None = None,
) -> dict:
    """Compute price history, per-variation breakdown, and SVG trend chart for a product."""
    currency_code = get_effective_currency_code()
    all_records = list(
        PriceRecord.objects.filter(product=product)
        .select_related("variation", "purchase_unit", "user")
        .order_by("-recorded_at", "-created_at", "-id")
    )

    # Per-variation summary across all records for this product
    grouped: dict[int | None, list[PriceRecord]] = {}
    for rec in all_records:
        grouped.setdefault(rec.variation_id, []).append(rec)

    variation_summaries: list[dict] = []
    for vid, recs in grouped.items():
        # recs are newest-first
        unit_prices = [r.base_unit_price for r in recs]
        label = recs[0].variation.name if vid is not None and recs[0].variation_id else _("Unspecified")
        variation_summaries.append(
            {
                "variation_id": vid if vid is not None else 0,
                "label": label,
                "latest_price": recs[0].base_unit_price,
                "latest_date": recs[0].recorded_at,
                "min_price": min(unit_prices),
                "max_price": max(unit_prices),
                "avg_price": (sum(unit_prices) / Decimal(len(unit_prices))).quantize(Decimal("0.0001")),
                "count": len(recs),
            }
        )
    variation_summaries.sort(key=lambda item: (item["variation_id"] == 0, item["label"].lower()))

    # Apply filters for main KPIs & chart
    filtered = all_records
    if variation_id is not None:
        if variation_id == 0:
            filtered = [r for r in filtered if r.variation_id is None]
        else:
            filtered = [r for r in filtered if r.variation_id == variation_id]

    if months is not None:
        buckets = _build_month_buckets(normalize_stats_months(months))
        filtered = [r for r in filtered if r.recorded_at >= buckets[0]["start_date"]]

    count = len(filtered)
    latest = filtered[0] if count >= 1 else None
    previous = filtered[1] if count >= 2 else None
    earliest = filtered[-1] if count >= 1 else None

    min_price = None
    max_price = None
    avg_price = None
    change_amount = None
    change_pct = None
    last_change_pct = None

    if count >= 1:
        unit_prices = [r.base_unit_price for r in filtered]
        min_price = min(unit_prices)
        max_price = max(unit_prices)
        avg_price = (sum(unit_prices) / Decimal(count)).quantize(Decimal("0.0001"))

    if count >= 2 and latest is not None and earliest is not None:
        change_amount = (latest.base_unit_price - earliest.base_unit_price).quantize(Decimal("0.0001"))
        if earliest.base_unit_price > 0:
            change_pct = (
                (latest.base_unit_price - earliest.base_unit_price)
                / earliest.base_unit_price
                * Decimal("100")
            ).quantize(Decimal("0.1"))

    if latest is not None and previous is not None and previous.base_unit_price > 0:
        last_change_pct = (
            (latest.base_unit_price - previous.base_unit_price)
            / previous.base_unit_price
            * Decimal("100")
        ).quantize(Decimal("0.1"))

    records_asc = list(reversed(filtered))
    chart = build_price_trend_chart(
        records_asc,
        currency_code=currency_code,
        unit_label=product.unit,
        group_by_variation=(variation_id is None),
    )

    lots_qs = StockLot.objects.filter(product=product).only("quantity", "unit_price")
    if variation_id is not None:
        if variation_id == 0:
            lots_qs = lots_qs.filter(variation__isnull=True)
        else:
            lots_qs = lots_qs.filter(variation_id=variation_id)
    matching_lots = list(lots_qs)
    stock_qty = sum((lot.quantity for lot in matching_lots), Decimal("0.00"))
    stock_value: Decimal | None = None
    stock_value_is_estimated = False
    if stock_qty > 0:
        raw_value = Decimal("0")
        has_any_value = False
        for lot in matching_lots:
            if lot.unit_price is not None:
                raw_value += lot.quantity * lot.unit_price
                has_any_value = True
            elif avg_price is not None:
                raw_value += lot.quantity * avg_price
                stock_value_is_estimated = True
                has_any_value = True
        if has_any_value:
            stock_value = raw_value.quantize(Decimal("0.01"))
    elif avg_price is not None:
        stock_value = Decimal("0.00")

    return {
        "records": filtered[:50],
        "all_count": len(all_records),
        "count": count,
        "latest": latest,
        "previous": previous,
        "earliest": earliest,
        "min_price": min_price,
        "max_price": max_price,
        "avg_price": avg_price,
        "stock_qty": stock_qty,
        "stock_value": stock_value,
        "stock_value_is_estimated": stock_value_is_estimated,
        "change_amount": change_amount,
        "change_pct": change_pct,
        "last_change_pct": last_change_pct,
        "variation_summaries": variation_summaries,
        "selected_variation_id": variation_id,
        "has_multiple_variations": len(variation_summaries) > 1,
        "chart": chart,
        "currency_code": currency_code,
    }


def get_product_usage_analytics(product: Product, *, months: int = 6) -> dict:
    """Compute monthly consumption, turnover rate, and estimated supply for a product."""
    window_months = normalize_stats_months(months)
    today = timezone.localdate()
    buckets = _build_month_buckets(window_months, today=today)
    bucket_map = {b["key"]: b for b in buckets}
    for b in buckets:
        b["consumed"] = Decimal("0.00")
        b["added"] = Decimal("0.00")
        b["take_count"] = 0

    start_dt = _window_start_datetime(buckets[0]["start_date"])
    events = list(
        StockEvent.objects.filter(
            product=product,
            undone_at__isnull=True,
            created_at__gte=start_dt,
        ).only("action", "delta", "created_at")
    )

    earliest_month_idx: int | None = None
    total_consumed = Decimal("0.00")
    total_added = Decimal("0.00")
    net_delta = Decimal("0.00")
    total_take_events = 0

    for ev in events:
        local_dt = timezone.localtime(ev.created_at)
        key = f"{local_dt.year:04d}-{local_dt.month:02d}"
        m_idx = _month_index(local_dt.year, local_dt.month)
        if earliest_month_idx is None or m_idx < earliest_month_idx:
            earliest_month_idx = m_idx

        if ev.action in (StockEvent.Action.ADD, StockEvent.Action.TAKE, StockEvent.Action.ADJUST):
            net_delta += ev.delta

        bucket = bucket_map.get(key)
        if ev.action == StockEvent.Action.TAKE:
            qty = abs(ev.delta)
            total_consumed += qty
            total_take_events += 1
            if bucket is not None:
                bucket["consumed"] += qty
                bucket["take_count"] += 1
        elif ev.action == StockEvent.Action.ADD:
            qty = max(Decimal("0"), ev.delta)
            total_added += qty
            if bucket is not None:
                bucket["added"] += qty

    window_first_idx = _month_index(buckets[0]["year"], buckets[0]["month"])
    current_idx = _month_index(today.year, today.month)
    if earliest_month_idx is not None:
        effective_start_idx = max(window_first_idx, earliest_month_idx)
        active_months = max(1, min(window_months, current_idx - effective_start_idx + 1))
    else:
        active_months = 1

    monthly_avg = (total_consumed / Decimal(active_months)).quantize(Decimal("0.01"))
    current_stock = (
        StockLot.objects.filter(product=product).aggregate(total=Sum("quantity"))["total"]
        or Decimal("0.00")
    )
    start_stock_est = max(Decimal("0.00"), current_stock - net_delta)

    avg_stock: Decimal | None
    if start_stock_est > 0 and current_stock > 0:
        avg_stock = ((start_stock_est + current_stock) / Decimal("2")).quantize(Decimal("0.01"))
    elif current_stock > 0:
        avg_stock = current_stock
    elif total_added > 0:
        avg_stock = (total_added / Decimal("2")).quantize(Decimal("0.01"))
    else:
        avg_stock = None

    turnover_rate = Decimal("0.00")
    if avg_stock is not None and avg_stock > 0 and monthly_avg > 0:
        turnover_rate = (monthly_avg / avg_stock).quantize(Decimal("0.01"))

    days_of_supply: int | None
    if monthly_avg > 0:
        if current_stock > 0:
            daily_rate = monthly_avg / Decimal("30")
            days_of_supply = int((current_stock / daily_rate).to_integral_value())
        else:
            days_of_supply = 0
    else:
        days_of_supply = None

    chart = build_monthly_bar_chart(
        buckets,
        value_key="consumed",
        value_formatter=format_localized_quantity,
        empty_message=_("No consumption recorded in this period."),
    )

    return {
        "months": window_months,
        "active_months": active_months,
        "buckets": buckets,
        "total_consumed": total_consumed,
        "total_added": total_added,
        "total_take_events": total_take_events,
        "monthly_avg": monthly_avg,
        "current_stock": current_stock,
        "avg_stock": avg_stock,
        "turnover_rate": turnover_rate,
        "days_of_supply": days_of_supply,
        "chart": chart,
    }


def get_household_stats(*, months: int = 6, category_id: int | None = None) -> dict:
    """Aggregate household-wide consumption, turnover, spend, and price movers."""
    window_months = normalize_stats_months(months)
    currency_code = get_effective_currency_code()
    today = timezone.localdate()
    buckets = _build_month_buckets(window_months, today=today)
    bucket_map = {b["key"]: b for b in buckets}
    for b in buckets:
        b["take_count"] = 0
        b["spend"] = Decimal("0.00")

    products_qs = Product.objects.select_related("category", "category__parent")
    selected_category = None
    if category_id:
        selected_category = Category.objects.filter(pk=category_id).first()
        if selected_category is not None:
            cat_ids = get_category_descendant_ids(selected_category, include_self=True)
            products_qs = products_qs.filter(category_id__in=cat_ids)
        else:
            products_qs = products_qs.none()

    products = list(products_qs.order_by("name"))
    product_map = {p.pk: p for p in products}
    product_ids = list(product_map.keys())

    start_date = buckets[0]["start_date"]
    start_dt = _window_start_datetime(start_date)

    # Current stock and priced inventory value
    current_stock_by_prod: dict[int, Decimal] = {}
    priced_value_by_prod: dict[int, Decimal] = {}
    unpriced_qty_by_prod: dict[int, Decimal] = {}
    priced_stock_value = Decimal("0.00")
    priced_lots_count = 0
    if product_ids:
        for lot in StockLot.objects.filter(product_id__in=product_ids).only(
            "product_id", "quantity", "unit_price"
        ):
            pid = lot.product_id
            current_stock_by_prod[pid] = current_stock_by_prod.get(pid, Decimal("0.00")) + lot.quantity
            if lot.unit_price is not None:
                lot_val = lot.quantity * lot.unit_price
                priced_stock_value += lot_val
                priced_value_by_prod[pid] = priced_value_by_prod.get(pid, Decimal("0")) + lot_val
                priced_lots_count += 1
            else:
                unpriced_qty_by_prod[pid] = unpriced_qty_by_prod.get(pid, Decimal("0.00")) + lot.quantity
    priced_stock_value = priced_stock_value.quantize(Decimal("0.01"))

    # Stock events in window
    consumed_by_prod: dict[int, Decimal] = {}
    added_by_prod: dict[int, Decimal] = {}
    net_delta_by_prod: dict[int, Decimal] = {}
    take_count_by_prod: dict[int, int] = {}
    earliest_month_by_prod: dict[int, int] = {}
    total_take_events = 0

    if product_ids:
        for ev in StockEvent.objects.filter(
            product_id__in=product_ids,
            undone_at__isnull=True,
            created_at__gte=start_dt,
        ).only("product_id", "action", "delta", "created_at"):
            pid = ev.product_id
            local_dt = timezone.localtime(ev.created_at)
            key = f"{local_dt.year:04d}-{local_dt.month:02d}"
            m_idx = _month_index(local_dt.year, local_dt.month)
            prev_min = earliest_month_by_prod.get(pid)
            if prev_min is None or m_idx < prev_min:
                earliest_month_by_prod[pid] = m_idx

            if ev.action in (StockEvent.Action.ADD, StockEvent.Action.TAKE, StockEvent.Action.ADJUST):
                net_delta_by_prod[pid] = net_delta_by_prod.get(pid, Decimal("0.00")) + ev.delta

            if ev.action == StockEvent.Action.TAKE:
                qty = abs(ev.delta)
                consumed_by_prod[pid] = consumed_by_prod.get(pid, Decimal("0.00")) + qty
                take_count_by_prod[pid] = take_count_by_prod.get(pid, 0) + 1
                total_take_events += 1
                if key in bucket_map:
                    bucket_map[key]["take_count"] += 1
            elif ev.action == StockEvent.Action.ADD:
                qty = max(Decimal("0"), ev.delta)
                added_by_prod[pid] = added_by_prod.get(pid, Decimal("0.00")) + qty

    # Price records (window for spend & total count; all-time for latest/movers within window)
    total_spend = Decimal("0.00")
    price_records_count = 0
    latest_price_by_prod: dict[int, PriceRecord] = {}
    window_prices_by_prod: dict[int, list[PriceRecord]] = {}

    if product_ids:
        all_prices = list(
            PriceRecord.objects.filter(product_id__in=product_ids)
            .select_related("variation", "purchase_unit")
            .order_by("-recorded_at", "-created_at", "-id")
        )
        price_records_count = len(all_prices)
        for rec in all_prices:
            if rec.product_id not in latest_price_by_prod:
                latest_price_by_prod[rec.product_id] = rec
            if rec.recorded_at >= start_date:
                window_prices_by_prod.setdefault(rec.product_id, []).append(rec)
                if rec.quantity is not None:
                    spend = rec.base_unit_price * rec.quantity
                    total_spend += spend
                    key = f"{rec.recorded_at.year:04d}-{rec.recorded_at.month:02d}"
                    if key in bucket_map:
                        bucket_map[key]["spend"] += spend
    total_spend = total_spend.quantize(Decimal("0.01"))

    # Per-product usage & turnover rows
    window_first_idx = _month_index(buckets[0]["year"], buckets[0]["month"])
    current_idx = _month_index(today.year, today.month)
    product_usage_rows: list[dict] = []
    turnover_values: list[Decimal] = []

    for prod in products:
        pid = prod.pk
        consumed = consumed_by_prod.get(pid, Decimal("0.00"))
        current_stock = current_stock_by_prod.get(pid, Decimal("0.00"))
        if consumed <= 0 and current_stock <= 0:
            continue

        earliest_idx = earliest_month_by_prod.get(pid)
        if earliest_idx is not None:
            active_months = max(1, min(window_months, current_idx - max(window_first_idx, earliest_idx) + 1))
        else:
            active_months = 1

        monthly_avg = (consumed / Decimal(active_months)).quantize(Decimal("0.01"))
        net_delta = net_delta_by_prod.get(pid, Decimal("0.00"))
        start_stock_est = max(Decimal("0.00"), current_stock - net_delta)
        total_added = added_by_prod.get(pid, Decimal("0.00"))

        if start_stock_est > 0 and current_stock > 0:
            avg_stock = (start_stock_est + current_stock) / Decimal("2")
        elif current_stock > 0:
            avg_stock = current_stock
        elif total_added > 0:
            avg_stock = total_added / Decimal("2")
        else:
            avg_stock = None

        turnover = Decimal("0.00")
        if avg_stock is not None and avg_stock > 0 and monthly_avg > 0:
            turnover = (monthly_avg / avg_stock).quantize(Decimal("0.01"))
            turnover_values.append(turnover)

        latest_rec = latest_price_by_prod.get(pid)
        latest_unit_price = latest_rec.base_unit_price if latest_rec else None
        unpriced_qty = unpriced_qty_by_prod.get(pid, Decimal("0.00"))
        exact_val = priced_value_by_prod.get(pid)
        stock_value: Decimal | None = None
        stock_value_is_estimated = False
        if current_stock > 0:
            raw_stock_val = exact_val if exact_val is not None else Decimal("0")
            has_val = exact_val is not None
            if unpriced_qty > 0 and latest_unit_price is not None:
                raw_stock_val += unpriced_qty * latest_unit_price
                stock_value_is_estimated = True
                has_val = True
            if has_val:
                stock_value = raw_stock_val.quantize(Decimal("0.01"))
        elif latest_unit_price is not None:
            stock_value = Decimal("0.00")

        product_usage_rows.append(
            {
                "product": prod,
                "consumed": consumed,
                "monthly_avg": monthly_avg,
                "current_stock": current_stock,
                "turnover_rate": turnover,
                "take_count": take_count_by_prod.get(pid, 0),
                "latest_unit_price": latest_unit_price,
                "stock_value": stock_value,
                "stock_value_is_estimated": stock_value_is_estimated,
            }
        )

    product_usage_rows.sort(
        key=lambda r: (r["monthly_avg"], r["turnover_rate"], r["take_count"]),
        reverse=True,
    )
    active_products_count = len([r for r in product_usage_rows if r["consumed"] > 0])
    avg_turnover = (
        (sum(turnover_values) / Decimal(len(turnover_values))).quantize(Decimal("0.01"))
        if turnover_values
        else Decimal("0.00")
    )

    # Price movers (products with >= 2 records in window) and latest tracked prices
    price_mover_rows: list[dict] = []
    for pid, recs in window_prices_by_prod.items():
        if len(recs) < 2:
            continue
        newest = recs[0]
        oldest = recs[-1]
        if oldest.base_unit_price <= 0:
            continue
        delta = (newest.base_unit_price - oldest.base_unit_price).quantize(Decimal("0.0001"))
        pct = ((delta / oldest.base_unit_price) * Decimal("100")).quantize(Decimal("0.1"))
        price_mover_rows.append(
            {
                "product": product_map[pid],
                "earliest_price": oldest.base_unit_price,
                "latest_price": newest.base_unit_price,
                "delta": delta,
                "change_pct": pct,
                "record_count": len(recs),
                "latest_date": newest.recorded_at,
                "store": newest.store,
            }
        )
    price_mover_rows.sort(key=lambda r: abs(r["change_pct"]), reverse=True)

    latest_price_rows = [
        {
            "product": product_map[pid],
            "record": rec,
        }
        for pid, rec in sorted(
            latest_price_by_prod.items(),
            key=lambda pair: (pair[1].recorded_at, pair[1].created_at),
            reverse=True,
        )
    ]

    activity_chart = build_monthly_bar_chart(
        buckets,
        value_key="take_count",
        value_formatter=lambda v: str(int(v)),
        empty_message=_("No take events recorded in this period."),
    )
    spend_chart = build_monthly_bar_chart(
        buckets,
        value_key="spend",
        value_formatter=lambda v: format_price(v, currency_code=currency_code, decimals=0)
        if v == v.to_integral_value()
        else format_price(v, currency_code=currency_code),
        empty_message=_("No purchase spend recorded in this period."),
    )

    return {
        "months": window_months,
        "valid_months": VALID_STATS_MONTHS,
        "selected_category": selected_category,
        "currency_code": currency_code,
        "total_take_events": total_take_events,
        "active_products_count": active_products_count,
        "total_spend": total_spend,
        "avg_turnover": avg_turnover,
        "priced_stock_value": priced_stock_value,
        "priced_lots_count": priced_lots_count,
        "price_records_count": price_records_count,
        "product_usage_rows": product_usage_rows[:25],
        "price_mover_rows": price_mover_rows[:15],
        "latest_price_rows": latest_price_rows[:20],
        "activity_chart": activity_chart,
        "spend_chart": spend_chart,
    }
