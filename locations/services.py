import io
import re
import secrets

import segno
from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.urls import reverse
from django.utils.translation import gettext as _

from .models import Location

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
QR_PATH_PATTERN = re.compile(r"/q/([A-Za-z0-9_-]+)/?", re.IGNORECASE)
RAW_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def generate_unique_code(length: int = 6) -> str:
    """Generate a short uppercase alphanumeric code avoiding ambiguous characters."""
    for _attempt in range(100):
        candidate = "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))
        if not Location.objects.filter(code=candidate).exists():
            return candidate
    # Fallback to a longer code if the short namespace ever gets crowded.
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length + 4))


def _index_to_alpha(index: int) -> str:
    """Convert 1-based index to Excel-style letters (1->A, 26->Z, 27->AA)."""
    chars = []
    n = index
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _format_axis_label(index: int, style: str) -> str:
    if style == "alpha":
        return _index_to_alpha(index)
    return str(index)


def _compute_full_paths(locations: list[Location]) -> dict[int, str]:
    by_id = {loc.pk: loc for loc in locations}
    cache: dict[int, str] = {}

    def resolve(loc_id: int, seen: set[int]) -> str:
        if loc_id in cache:
            return cache[loc_id]
        loc = by_id.get(loc_id)
        if loc is None:
            return ""
        if loc.parent_id and loc.parent_id in by_id and loc.parent_id not in seen:
            seen.add(loc_id)
            parent_path = resolve(loc.parent_id, seen)
            path = f"{parent_path} → {loc.name}" if parent_path else loc.name
        else:
            path = loc.name
        cache[loc_id] = path
        return path

    for loc in locations:
        resolve(loc.pk, set())
    return cache


def build_location_tree(locations: list[Location] | None = None, search: str = "") -> list[dict]:
    """Build a nested tree structure from a single query, optionally filtering by search."""
    items = list(locations) if locations is not None else list(Location.objects.all())
    children_by_parent: dict[int | None, list[Location]] = {}
    by_id = {loc.pk: loc for loc in items}

    for loc in items:
        parent_key = loc.parent_id if loc.parent_id in by_id else None
        children_by_parent.setdefault(parent_key, []).append(loc)

    query = (search or "").strip().lower()
    full_paths = _compute_full_paths(items) if query else {}

    def matches(loc: Location) -> bool:
        if not query:
            return True
        return (
            query in loc.name.lower()
            or query in loc.code.lower()
            or query in loc.notes.lower()
            or query in full_paths.get(loc.pk, "").lower()
        )

    def build_node(loc: Location, depth: int, visited: set[int]) -> tuple[dict | None, bool]:
        visited.add(loc.pk)
        child_nodes = []
        any_child_match = False
        descendant_count = 0

        for child in children_by_parent.get(loc.pk, []):
            if child.pk in visited:
                continue
            node, child_matched = build_node(child, depth + 1, visited)
            if node is not None:
                child_nodes.append(node)
                descendant_count += 1 + node["descendant_count"]
                if child_matched:
                    any_child_match = True

        self_matched = matches(loc)
        if query and not self_matched and not any_child_match:
            visited.discard(loc.pk)
            return None, False

        visited.discard(loc.pk)
        return {
            "location": loc,
            "children": child_nodes,
            "depth": depth,
            "descendant_count": descendant_count,
            "matched": self_matched,
        }, (self_matched or any_child_match)

    roots = []
    for root_loc in children_by_parent.get(None, []):
        node, _matched = build_node(root_loc, 0, set())
        if node is not None:
            roots.append(node)
    return roots


def flatten_tree(tree_nodes: list[dict]) -> list[dict]:
    """Flatten nested tree nodes into depth-annotated rows for templates and selects."""
    rows: list[dict] = []

    def walk(nodes: list[dict]):
        for node in nodes:
            rows.append(
                {
                    "location": node["location"],
                    "depth": node["depth"],
                    "descendant_count": node["descendant_count"],
                    "has_children": bool(node["children"]),
                    "matched": node.get("matched", True),
                }
            )
            walk(node["children"])

    walk(tree_nodes)
    return rows


def get_descendants(location: Location, include_self: bool = True) -> list[Location]:
    """Return descendants of a location in tree display order using one query."""
    all_locations = list(Location.objects.all())
    children_by_parent: dict[int | None, list[Location]] = {}
    for loc in all_locations:
        children_by_parent.setdefault(loc.parent_id, []).append(loc)

    result: list[Location] = []
    visited: set[int] = set()

    def walk(node: Location):
        if node.pk in visited:
            return
        visited.add(node.pk)
        for child in children_by_parent.get(node.pk, []):
            result.append(child)
            walk(child)

    if include_self:
        result.append(location)
    walk(location)
    return result


def get_descendant_ids(location: Location, include_self: bool = True) -> set[int]:
    return {loc.pk for loc in get_descendants(location, include_self=include_self)}


def _sanitize_code_prefix(prefix: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", (prefix or "").strip().upper())
    return cleaned.strip("-_")[:20]


def bulk_create_grid(
    parent: Location,
    rows: int,
    cols: int,
    *,
    row_style: str = "numeric",
    col_style: str = "numeric",
    name_prefix: str = "Spot",
    code_prefix: str = "",
    kind: str = Location.Kind.SPOT,
) -> list[Location]:
    """Bulk-create a rows × cols grid of child spots under a parent location."""
    if not (1 <= rows <= 20):
        raise ValueError(_("Rows must be between 1 and 20."))
    if not (1 <= cols <= 20):
        raise ValueError(_("Columns must be between 1 and 20."))
    if rows * cols > 100:
        raise ValueError(_("Cannot create more than 100 spots at once."))

    both_numeric = row_style == "numeric" and col_style == "numeric"
    clean_name_prefix = (name_prefix or "Spot").strip()
    clean_code_prefix = _sanitize_code_prefix(code_prefix)
    separator = "-" if both_numeric else ""

    existing_max = (
        parent.children.aggregate(max_order=Max("sort_order"))["max_order"] or 0
    )
    existing_codes = set(Location.objects.values_list("code", flat=True))
    created: list[Location] = []

    with transaction.atomic():
        sort_order = existing_max
        for r_idx in range(1, rows + 1):
            r_label = _format_axis_label(r_idx, row_style)
            for c_idx in range(1, cols + 1):
                c_label = _format_axis_label(c_idx, col_style)
                sort_order += 1
                name = (
                    f"{clean_name_prefix} {r_label}{separator}{c_label}".strip()
                    if clean_name_prefix
                    else f"{r_label}{separator}{c_label}"
                )

                code = ""
                if clean_code_prefix:
                    base = f"{clean_code_prefix}-{r_label}{separator}{c_label}"[:32]
                    if base not in existing_codes:
                        code = base
                    else:
                        for _attempt in range(20):
                            suffix = "".join(secrets.choice(CODE_ALPHABET) for _ in range(3))
                            candidate = f"{base[:28]}-{suffix}"
                            if candidate not in existing_codes:
                                code = candidate
                                break
                if not code:
                    for _attempt in range(100):
                        candidate = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
                        if candidate not in existing_codes:
                            code = candidate
                            break

                existing_codes.add(code)
                created.append(
                    Location.objects.create(
                        parent=parent,
                        name=name[:120],
                        kind=kind,
                        row=r_label,
                        column=c_label,
                        code=code,
                        sort_order=sort_order,
                    )
                )

    return created


def get_qr_url(location: Location, request=None) -> str:
    """Build the URL encoded in a location's QR code."""
    path = reverse("qr_spot", kwargs={"code": location.code})
    base_url = getattr(settings, "HORREUM_BASE_URL", "").strip().rstrip("/")
    if base_url:
        return f"{base_url}{path}"
    if request is not None:
        return request.build_absolute_uri(path)
    return path


def render_qr_svg(url: str, border: int = 2) -> str:
    """Render a crisp inline SVG QR code using segno."""
    qr = segno.make(url, error="m")
    buffer = io.BytesIO()
    qr.save(
        buffer,
        kind="svg",
        xmldecl=False,
        omitsize=True,
        svgclass="qr-svg",
        dark="#111111",
        light="#ffffff",
        border=border,
    )
    return buffer.getvalue().decode("utf-8")


def resolve_scan_target(raw_text: str) -> Location | None:
    """Resolve a scanned QR payload (Horreum URL or raw code) to a Location."""
    text = (raw_text or "").strip()
    if not text:
        return None

    match = QR_PATH_PATTERN.search(text)
    if match:
        code = match.group(1)
    elif RAW_CODE_PATTERN.match(text):
        code = text
    else:
        return None

    return Location.objects.filter(code__iexact=code).first()
