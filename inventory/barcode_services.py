import json
import re
import urllib.error
import urllib.request
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import OperationalError, ProgrammingError, transaction
from django.utils.translation import gettext as _

from core.models import HouseholdSettings
from horreum import __version__
from locations.models import Location

from .models import Category, Product, ProductUnit, ProductVariation
from .services import (
    create_product_unit,
    parse_non_negative_decimal,
    parse_optional_price,
    parse_positive_decimal,
    place_stock,
    record_price,
)

BARCODE_STRIP_RE = re.compile(r"[\s-]+")
LIKELY_BARCODE_RE = re.compile(r"^\d{8,14}$")
MULTIPACK_RE = re.compile(
    r"(?P<count>\d{1,3})\s*[x×]\s*(?P<size>\d+(?:[.,]\d+)?)\s*(?P<unit>ml|cl|dl|l|g|kg|oz|fl\s*oz)?\b",
    re.IGNORECASE,
)
COUNT_CONTAINER_RE = re.compile(
    r"^\s*(?P<count>\d{1,3})\s*(?P<word>bottles?|flaschen|cans?|dosen|rolls?|rollen|jars?|gläser|glaeser|bags?|beutel|boxes?|kartons?|packs?|stück|stueck|pcs|pieces?)\b",
    re.IGNORECASE,
)
SINGLE_MEASURE_RE = re.compile(
    r"(?P<size>\d+(?:[.,]\d+)?)\s*(?P<unit>ml|cl|dl|l|g|kg)\b",
    re.IGNORECASE,
)

PACK_UNIT_NAMES = {
    2: "2-pack",
    3: "3-pack",
    4: "4-pack",
    6: "6-pack",
    8: "8-pack",
    10: "10-pack",
    12: "12-pack",
}

CONTAINER_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("bottle", "flasche"), Product.Unit.BOTTLE),
    (("can", "tin", "dose", "konserve"), Product.Unit.CAN),
    (("jar", "glas"), Product.Unit.JAR),
    (("roll", "rolle"), Product.Unit.ROLL),
    (("bag", "pouch", "beutel", "sack"), Product.Unit.BAG),
    (("box", "carton", "tetra", "karton", "schachtel"), Product.Unit.BOX),
]

LIQUID_UNITS = {"ml", "cl", "dl", "l", "fl oz", "floz"}

COUNT_WORD_MAP = {
    "bottle": Product.Unit.BOTTLE,
    "bottles": Product.Unit.BOTTLE,
    "flasche": Product.Unit.BOTTLE,
    "flaschen": Product.Unit.BOTTLE,
    "can": Product.Unit.CAN,
    "cans": Product.Unit.CAN,
    "dose": Product.Unit.CAN,
    "dosen": Product.Unit.CAN,
    "roll": Product.Unit.ROLL,
    "rolls": Product.Unit.ROLL,
    "rolle": Product.Unit.ROLL,
    "rollen": Product.Unit.ROLL,
    "jar": Product.Unit.JAR,
    "jars": Product.Unit.JAR,
    "glas": Product.Unit.JAR,
    "gläser": Product.Unit.JAR,
    "glaeser": Product.Unit.JAR,
    "bag": Product.Unit.BAG,
    "bags": Product.Unit.BAG,
    "beutel": Product.Unit.BAG,
    "box": Product.Unit.BOX,
    "boxes": Product.Unit.BOX,
    "karton": Product.Unit.BOX,
    "kartons": Product.Unit.BOX,
    "pack": Product.Unit.PACK,
    "packs": Product.Unit.PACK,
    "stück": Product.Unit.PCS,
    "stueck": Product.Unit.PCS,
    "pcs": Product.Unit.PCS,
    "piece": Product.Unit.PCS,
    "pieces": Product.Unit.PCS,
}

OFF_FIELDS = (
    "code,product_name,product_name_en,generic_name,generic_name_en,"
    "brands,quantity,product_quantity,product_quantity_unit,"
    "packaging,packaging_tags,categories"
)


def normalize_barcode(raw: str | None) -> str:
    """Strip whitespace/hyphens and clamp to model barcode max_length (64)."""
    cleaned = BARCODE_STRIP_RE.sub("", (raw or "").strip())
    return cleaned[:64]


def is_likely_barcode(raw: str | None) -> bool:
    """Return True if input looks like an EAN/UPC/GTIN barcode (8-14 digits)."""
    code = normalize_barcode(raw)
    return bool(LIKELY_BARCODE_RE.match(code))


def barcode_lookup_candidates(code: str) -> list[str]:
    """Return exact normalized barcode plus UPC-A (12) <-> EAN-13 (0+12) variants."""
    normalized = normalize_barcode(code)
    if not normalized:
        return []
    candidates = [normalized]
    if normalized.isdigit():
        if len(normalized) == 12:
            candidates.append(f"0{normalized}")
        elif len(normalized) == 13 and normalized.startswith("0"):
            candidates.append(normalized[1:])
    return candidates


def lookup_local_barcode(raw_code: str) -> dict | None:
    """Match a barcode locally, preferring ProductVariation.barcode over Product.barcode."""
    normalized = normalize_barcode(raw_code)
    if not normalized:
        return None
    candidates = barcode_lookup_candidates(normalized)

    variation = (
        ProductVariation.objects.select_related(
            "product",
            "product__category",
            "product__default_location",
        )
        .filter(barcode__in=candidates)
        .order_by("id")
        .first()
    )
    if variation is not None:
        return {
            "match_type": "variation",
            "product": variation.product,
            "variation": variation,
            "barcode": normalized,
        }

    product = (
        Product.objects.select_related("category", "default_location")
        .filter(barcode__in=candidates)
        .order_by("id")
        .first()
    )
    if product is not None:
        return {
            "match_type": "product",
            "product": product,
            "variation": None,
            "barcode": normalized,
        }

    return None


def _detect_container_unit(packaging_text: str = "", packaging_tags: list[str] | None = None) -> str:
    combined_parts = [packaging_text or ""]
    if packaging_tags:
        combined_parts.extend(str(tag) for tag in packaging_tags if tag)
    haystack = " ".join(combined_parts).lower()
    if not haystack:
        return ""
    for keywords, unit_code in CONTAINER_KEYWORDS:
        if any(kw in haystack for kw in keywords):
            return unit_code
    return ""


def _pack_name_for_count(count: int) -> str:
    if count in PACK_UNIT_NAMES:
        return PACK_UNIT_NAMES[count]
    if count >= 24:
        return "case"
    return "pack"


def parse_pack_and_unit(
    quantity_text: str,
    packaging_text: str = "",
    packaging_tags: list[str] | None = None,
) -> dict:
    """Parse quantity & packaging hints into a base Product.Unit and optional purchase unit."""
    text = (quantity_text or "").strip()
    container_hint = _detect_container_unit(packaging_text, packaging_tags)

    # 1) Multi-pack e.g. "6 x 500 ml", "24x0,33l", "12 x 250 g"
    multi_match = MULTIPACK_RE.search(text)
    if multi_match:
        count = int(multi_match.group("count"))
        raw_unit = (multi_match.group("unit") or "").lower().replace(" ", "")
        if 2 <= count <= 500:
            if container_hint:
                base_unit = container_hint
            elif raw_unit in LIQUID_UNITS:
                base_unit = Product.Unit.BOTTLE
            else:
                base_unit = Product.Unit.PCS
            purchase_unit_name = _pack_name_for_count(count)
            factor = Decimal(count)
            return {
                "unit": base_unit,
                "purchase_unit_name": purchase_unit_name,
                "conversion_factor": factor,
                "pack_label": f"1 {purchase_unit_name} = {count} {base_unit}",
            }

    # 2) Explicit count + container e.g. "6 cans", "4 rolls"
    count_match = COUNT_CONTAINER_RE.search(text)
    if count_match:
        count = int(count_match.group("count"))
        word = count_match.group("word").lower()
        if 2 <= count <= 500:
            base_unit = COUNT_WORD_MAP.get(word, container_hint or Product.Unit.PCS)
            purchase_unit_name = _pack_name_for_count(count)
            if purchase_unit_name == base_unit:
                purchase_unit_name = f"{count}-pack"
            factor = Decimal(count)
            return {
                "unit": base_unit,
                "purchase_unit_name": purchase_unit_name,
                "conversion_factor": factor,
                "pack_label": f"1 {purchase_unit_name} = {count} {base_unit}",
            }

    # 3) Single item measure e.g. "1 L", "500 ml", "500 g", "1 kg"
    if container_hint:
        return {
            "unit": container_hint,
            "purchase_unit_name": "",
            "conversion_factor": None,
            "pack_label": "",
        }

    single_match = SINGLE_MEASURE_RE.search(text)
    if single_match:
        raw_unit = single_match.group("unit").lower()
        if raw_unit == "l":
            base_unit = Product.Unit.L
        elif raw_unit in ("ml", "cl", "dl"):
            base_unit = Product.Unit.ML
        elif raw_unit == "kg":
            base_unit = Product.Unit.KG
        elif raw_unit == "g":
            base_unit = Product.Unit.G
        else:
            base_unit = Product.Unit.PCS
        return {
            "unit": base_unit,
            "purchase_unit_name": "",
            "conversion_factor": None,
            "pack_label": "",
        }

    return {
        "unit": Product.Unit.PCS,
        "purchase_unit_name": "",
        "conversion_factor": None,
        "pack_label": "",
    }


def _clean_text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _extract_primary_brand(brands_raw: str) -> str:
    for part in str(brands_raw or "").split(","):
        cleaned = _clean_text(part)
        if cleaned:
            return cleaned
    return ""


def _combine_link_variation(brand: str, product_name: str) -> str:
    if brand and product_name:
        if brand.lower() in product_name.lower():
            return product_name[:120]
        if product_name.lower() in brand.lower():
            return brand[:120]
        return f"{brand} {product_name}"[:120]
    return (brand or product_name)[:120]


def parse_openfoodfacts_payload(barcode: str, payload: dict) -> dict | None:
    """Extract normalized Horreum suggestions from an OpenFoodFacts API v2 response."""
    if not isinstance(payload, dict) or payload.get("status") != 1:
        return None
    prod = payload.get("product")
    if not isinstance(prod, dict):
        return None

    product_name = (
        _clean_text(prod.get("product_name"))
        or _clean_text(prod.get("product_name_en"))
        or _clean_text(prod.get("generic_name"))
        or _clean_text(prod.get("generic_name_en"))
    )
    brand = _extract_primary_brand(prod.get("brands", ""))
    quantity_text = _clean_text(prod.get("quantity"))
    if not quantity_text and prod.get("product_quantity"):
        pq_unit = _clean_text(prod.get("product_quantity_unit"))
        quantity_text = f"{_clean_text(prod.get('product_quantity'))} {pq_unit}".strip()

    packaging_text = _clean_text(prod.get("packaging"))
    raw_tags = prod.get("packaging_tags")
    packaging_tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    categories = _clean_text(prod.get("categories"))

    if not product_name and not brand:
        return None

    pack_info = parse_pack_and_unit(quantity_text, packaging_text, packaging_tags)
    suggested_product_name = (product_name or brand)[:160]
    suggested_variation_name = ""
    if brand and brand.lower() != suggested_product_name.lower():
        suggested_variation_name = brand[:120]

    suggested_link_variation = _combine_link_variation(brand, product_name)
    suggested_notes = quantity_text[:240]

    return {
        "barcode": normalize_barcode(barcode),
        "product_name": product_name,
        "brand": brand,
        "quantity_text": quantity_text,
        "packaging": packaging_text,
        "categories": categories,
        "suggested_product_name": suggested_product_name,
        "suggested_variation_name": suggested_variation_name,
        "suggested_link_variation": suggested_link_variation,
        "suggested_notes": suggested_notes,
        "suggested_unit": pack_info["unit"],
        "suggested_purchase_unit_name": pack_info["purchase_unit_name"],
        "suggested_conversion_factor": (
            str(pack_info["conversion_factor"].normalize())
            if pack_info["conversion_factor"] is not None
            else ""
        ),
        "pack_label": pack_info["pack_label"],
    }


def is_openfoodfacts_enabled() -> bool:
    try:
        stored = HouseholdSettings.objects.filter(pk=1).values_list("openfoodfacts_enabled", flat=True).first()
    except (OperationalError, ProgrammingError):
        return True
    if stored is None:
        return True
    return bool(stored)


def fetch_openfoodfacts_product(barcode: str, *, timeout: float = 5.0) -> tuple[dict | None, str, str]:
    """Fetch product metadata from OpenFoodFacts API v2 for a barcode."""
    code = normalize_barcode(barcode)
    if not code:
        return None, "invalid", "Enter a valid barcode."
    if not is_openfoodfacts_enabled():
        return None, "disabled", "OpenFoodFacts lookup is disabled in Settings."

    base_url = getattr(settings, "HORREUM_OPENFOODFACTS_BASE_URL", "https://world.openfoodfacts.org").rstrip("/")
    url = f"{base_url}/api/v2/product/{code}.json?fields={OFF_FIELDS}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"Horreum/{__version__} (+https://github.com/horreum)",
            "Accept": "application/json",
        },
        method="GET",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, "not_found", "No matching product was found on OpenFoodFacts."
        return None, "error", f"OpenFoodFacts returned HTTP {exc.code}. You can still enter details manually."
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, "error", "Could not reach OpenFoodFacts. You can still enter details manually."

    try:
        payload = json.loads(raw)
    except ValueError:
        return None, "error", "OpenFoodFacts returned an unreadable response."

    parsed = parse_openfoodfacts_payload(code, payload)
    if parsed is None:
        return None, "not_found", "No matching product was found on OpenFoodFacts."
    return parsed, "found", "Auto-filled from OpenFoodFacts."


def lookup_barcode(raw_code: str, *, fetch_external: bool = True) -> dict:
    """Resolve a barcode against the local catalog first, then optionally OpenFoodFacts."""
    normalized = normalize_barcode(raw_code)
    result = {
        "barcode": normalized,
        "source": "none",
        "local": None,
        "external": None,
        "external_status": "skipped",
        "external_message": "",
    }
    if not normalized:
        result["external_status"] = "invalid"
        result["external_message"] = "Please provide a barcode."
        return result

    local = lookup_local_barcode(normalized)
    if local is not None:
        result["source"] = "local"
        result["local"] = local
        result["external_status"] = "skipped_local"
        return result

    if fetch_external:
        ext, status, msg = fetch_openfoodfacts_product(normalized)
        result["external"] = ext
        result["external_status"] = status
        result["external_message"] = msg
        if ext is not None:
            result["source"] = "openfoodfacts"
    return result


@transaction.atomic
def create_or_update_variation(
    *,
    product: Product,
    name: str,
    barcode: str = "",
    notes: str = "",
) -> ProductVariation:
    """Create or update a ProductVariation for a product with optional barcode."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError(_("Enter a variation name."))
    if len(clean_name) > 120:
        raise ValueError(_("Variation name must be 120 characters or fewer."))

    clean_barcode = normalize_barcode(barcode)
    clean_notes = (notes or "").strip()[:240]

    existing = ProductVariation.objects.filter(product=product, name__iexact=clean_name).first()
    if existing is not None:
        update_fields = []
        if clean_barcode and existing.barcode != clean_barcode:
            existing.barcode = clean_barcode
            update_fields.append("barcode")
        if clean_notes and existing.notes != clean_notes:
            existing.notes = clean_notes
            update_fields.append("notes")
        if update_fields:
            existing.save(update_fields=update_fields)
        return existing

    return ProductVariation.objects.create(
        product=product,
        name=clean_name,
        barcode=clean_barcode,
        notes=clean_notes,
    )


def _ensure_purchase_unit(
    *,
    product: Product,
    name: str,
    conversion_factor,
    set_default: bool = True,
) -> ProductUnit | None:
    clean_name = (name or "").strip()
    if not clean_name:
        return None
    if conversion_factor in (None, ""):
        raise ValueError(_("Enter a conversion factor for the purchase unit."))
    existing = ProductUnit.objects.filter(product=product, name__iexact=clean_name).first()
    if existing is not None:
        return existing
    return create_product_unit(
        product=product,
        name=clean_name,
        conversion_factor=conversion_factor,
        is_default_purchase=set_default,
    )


@transaction.atomic
def commit_barcode_item(
    *,
    barcode: str,
    action: str,
    user=None,
    # Create new product fields
    product_name: str = "",
    unit: str = Product.Unit.PCS,
    category: Category | None = None,
    min_quantity=Decimal("0"),
    default_shelf_life_days: int | None = None,
    product_notes: str = "",
    # Link existing product fields
    existing_product: Product | None = None,
    save_barcode: bool = True,
    # Shared variation & unit fields
    variation_name: str = "",
    existing_purchase_unit: ProductUnit | None = None,
    new_purchase_unit_name: str = "",
    new_purchase_unit_factor=None,
    # Optional opening stock placement
    place_quantity=None,
    place_location: Location | None = None,
    place_in_purchase_unit: bool = False,
    expires_at: date | None = None,
    lot_notes: str = "",
    # Optional price tracking
    price=None,
    price_mode: str = "unit",
    store: str = "",
) -> dict:
    """Create a new product or link an existing product from a scanned barcode."""
    code = normalize_barcode(barcode)
    if not code:
        raise ValueError(_("A valid barcode is required."))

    clean_variation = (variation_name or "").strip()
    clean_action = (action or "").strip().lower()
    if clean_action not in ("create_new", "link_existing"):
        raise ValueError(_("Invalid barcode action."))

    resolved_variation: ProductVariation | None = None
    created_unit: ProductUnit | None = None
    selected_unit: ProductUnit | None = None

    if clean_action == "create_new":
        clean_name = (product_name or "").strip()
        if not clean_name:
            raise ValueError(_("Enter a product name."))
        valid_units = {choice for choice, _ in Product.Unit.choices}
        chosen_unit = unit if unit in valid_units else Product.Unit.PCS
        parsed_min = parse_non_negative_decimal(min_quantity) if min_quantity not in (None, "") else Decimal("0")

        product = Product.objects.create(
            name=clean_name[:160],
            category=category,
            unit=chosen_unit,
            min_quantity=parsed_min,
            default_location=place_location,
            default_shelf_life_days=default_shelf_life_days or None,
            barcode="" if clean_variation else code,
            notes=(product_notes or "").strip(),
        )
        if clean_variation:
            resolved_variation = create_or_update_variation(
                product=product,
                name=clean_variation,
                barcode=code,
            )
    else:
        if existing_product is None:
            raise ValueError(_("Select an existing product to link."))
        product = existing_product
        if clean_variation:
            resolved_variation = create_or_update_variation(
                product=product,
                name=clean_variation,
                barcode=code if save_barcode else "",
            )
        elif save_barcode and not product.barcode:
            product.barcode = code
            product.save(update_fields=["barcode", "updated_at"])

    if (new_purchase_unit_name or "").strip():
        has_default = product.purchase_units.filter(is_default_purchase=True).exists()
        created_unit = _ensure_purchase_unit(
            product=product,
            name=new_purchase_unit_name,
            conversion_factor=new_purchase_unit_factor,
            set_default=not has_default,
        )
        selected_unit = created_unit
    elif existing_purchase_unit is not None:
        if existing_purchase_unit.product_id != product.pk:
            raise ValueError(_("Selected purchase unit does not belong to this product."))
        selected_unit = existing_purchase_unit

    lot = None
    event = None
    price_record = None
    parsed_price = parse_optional_price(price)
    unit_for_price = selected_unit if (place_in_purchase_unit and selected_unit is not None) else None
    if place_quantity not in (None, ""):
        qty = parse_positive_decimal(place_quantity)
        lot, event = place_stock(
            product=product,
            quantity=qty,
            location=place_location,
            expires_at=expires_at,
            notes=(lot_notes or "").strip(),
            variation=resolved_variation,
            purchase_unit=unit_for_price,
            price=parsed_price,
            price_mode=price_mode,
            store=store,
            user=user,
        )
    elif parsed_price is not None:
        price_record = record_price(
            product=product,
            price=parsed_price,
            purchase_unit=unit_for_price,
            variation=resolved_variation,
            store=store,
            notes=(lot_notes or "").strip(),
            user=user,
        )

    return {
        "product": product,
        "variation": resolved_variation,
        "purchase_unit": selected_unit,
        "created_unit": created_unit,
        "lot": lot,
        "event": event,
        "price_record": price_record,
    }
