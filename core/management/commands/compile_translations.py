"""Pure-Python GNU gettext .po validator and .mo compiler (no GNU gettext binary required)."""
import ast
import re
import struct
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

PLACEHOLDER_RE = re.compile(r"%\(([a-zA-Z0-9_]+)\)[#0\- +]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa]")
INDEXED_MSGSTR_RE = re.compile(r"^msgstr\[(\d+)\]\s+(.*)$")


def _unquote_po_string(raw: str, line_no: int, path: Path) -> str:
    text = raw.strip()
    if not (text.startswith('"') and text.endswith('"')):
        raise CommandError(f"{path}:{line_no}: expected quoted string, got {text!r}")
    try:
        value = ast.literal_eval(text)
    except (SyntaxError, ValueError) as exc:
        raise CommandError(f"{path}:{line_no}: invalid quoted string {text!r}: {exc}") from exc
    if not isinstance(value, str):
        raise CommandError(f"{path}:{line_no}: expected string literal, got {type(value).__name__}")
    return value


def parse_po_file(path: Path) -> list[dict]:
    """Parse a standard UTF-8 .po file into a list of message entries."""
    lines = path.read_text(encoding="utf-8").splitlines()
    entries: list[dict] = []

    current: dict | None = None
    active_field: str | None = None
    active_plural_idx: int | None = None
    pending_fuzzy = False

    def finalize():
        nonlocal current, active_field, active_plural_idx, pending_fuzzy
        if current is None:
            return
        if current["msgid"] is None:
            raise CommandError(f"{path}:{current['line_no']}: PO entry missing msgid")
        if current["msgid_plural"] is not None:
            if not current["msgstr_plural"]:
                current["msgstr_plural"][0] = ""
        elif current["msgstr"] is None:
            current["msgstr"] = ""
        entries.append(current)
        current = None
        active_field = None
        active_plural_idx = None

    def ensure_entry(line_no: int):
        nonlocal current, pending_fuzzy
        if current is None:
            current = {
                "line_no": line_no,
                "msgctxt": None,
                "msgid": None,
                "msgid_plural": None,
                "msgstr": None,
                "msgstr_plural": {},
                "fuzzy": pending_fuzzy,
            }
            pending_fuzzy = False

    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()

        if not stripped:
            finalize()
            pending_fuzzy = False
            continue

        if stripped.startswith("#"):
            if current is not None and active_field is not None:
                finalize()
            if stripped.startswith("#,"):
                flags = {f.strip() for f in stripped[2:].split(",")}
                if "fuzzy" in flags:
                    pending_fuzzy = True
            continue

        if stripped.startswith("msgctxt "):
            if current is not None and (current["msgid"] is not None or current["msgctxt"] is not None):
                finalize()
            ensure_entry(line_no)
            current["msgctxt"] = _unquote_po_string(stripped[len("msgctxt "):], line_no, path)
            active_field = "msgctxt"
            active_plural_idx = None
            continue

        if stripped.startswith("msgid_plural "):
            ensure_entry(line_no)
            current["msgid_plural"] = _unquote_po_string(stripped[len("msgid_plural "):], line_no, path)
            active_field = "msgid_plural"
            active_plural_idx = None
            continue

        if stripped.startswith("msgid "):
            if current is not None and current["msgid"] is not None:
                finalize()
            ensure_entry(line_no)
            current["msgid"] = _unquote_po_string(stripped[len("msgid "):], line_no, path)
            active_field = "msgid"
            active_plural_idx = None
            continue

        plural_match = INDEXED_MSGSTR_RE.match(stripped)
        if plural_match:
            ensure_entry(line_no)
            idx = int(plural_match.group(1))
            val = _unquote_po_string(plural_match.group(2), line_no, path)
            current["msgstr_plural"][idx] = val
            active_field = "msgstr_plural"
            active_plural_idx = idx
            continue

        if stripped.startswith("msgstr "):
            ensure_entry(line_no)
            current["msgstr"] = _unquote_po_string(stripped[len("msgstr "):], line_no, path)
            active_field = "msgstr"
            active_plural_idx = None
            continue

        if stripped.startswith('"'):
            if current is None or active_field is None:
                raise CommandError(f"{path}:{line_no}: unexpected continuation string")
            chunk = _unquote_po_string(stripped, line_no, path)
            if active_field == "msgstr_plural" and active_plural_idx is not None:
                current["msgstr_plural"][active_plural_idx] += chunk
            else:
                current[active_field] = (current[active_field] or "") + chunk
            continue

        raise CommandError(f"{path}:{line_no}: unrecognized PO line: {stripped!r}")

    finalize()
    return entries


def _placeholders(text: str) -> set[str]:
    return set(PLACEHOLDER_RE.findall(text))


def validate_po_entries(entries: list[dict], path: Path) -> None:
    """Validate uniqueness and printf placeholder consistency in parsed PO entries."""
    seen: dict[tuple[str | None, str], int] = {}
    errors: list[str] = []

    for entry in entries:
        key = (entry["msgctxt"], entry["msgid"])
        if key in seen:
            errors.append(
                f"{path}:{entry['line_no']}: duplicate msgid {entry['msgid']!r} "
                f"(first defined on line {seen[key]})"
            )
            continue
        seen[key] = entry["line_no"]

        if entry["msgid"] == "":
            continue

        if entry["msgid_plural"] is not None:
            expected_vars = _placeholders(entry["msgid"]) | _placeholders(entry["msgid_plural"])
            for idx, translated in sorted(entry["msgstr_plural"].items()):
                if not translated:
                    continue
                actual_vars = _placeholders(translated)
                if actual_vars != expected_vars:
                    errors.append(
                        f"{path}:{entry['line_no']}: placeholder mismatch in msgstr[{idx}] "
                        f"for {entry['msgid']!r}: expected {sorted(expected_vars)}, got {sorted(actual_vars)}"
                    )
        else:
            translated = entry["msgstr"] or ""
            if translated:
                expected_vars = _placeholders(entry["msgid"])
                actual_vars = _placeholders(translated)
                if actual_vars != expected_vars:
                    errors.append(
                        f"{path}:{entry['line_no']}: placeholder mismatch "
                        f"for {entry['msgid']!r}: expected {sorted(expected_vars)}, got {sorted(actual_vars)}"
                    )

    if errors:
        raise CommandError("\n".join(errors))


def compile_po_to_mo_bytes(entries: list[dict]) -> bytes:
    """Compile validated PO entries into a GNU gettext little-endian .mo binary."""
    messages: dict[bytes, bytes] = {}

    for entry in entries:
        msgid = entry["msgid"]
        if entry["fuzzy"] and msgid != "":
            continue

        msgctxt = entry["msgctxt"]
        if entry["msgid_plural"] is not None:
            # Skip plural entries if any translation form is empty
            plural_items = [entry["msgstr_plural"][i] for i in sorted(entry["msgstr_plural"].keys())]
            if not plural_items or any(not part for part in plural_items):
                continue
            key_text = f"{msgid}\x00{entry['msgid_plural']}"
            val_text = "\x00".join(plural_items)
        else:
            translated = entry["msgstr"] or ""
            if msgid != "" and not translated:
                continue
            key_text = msgid
            val_text = translated

        if msgctxt is not None:
            key_text = f"{msgctxt}\x04{key_text}"

        messages[key_text.encode("utf-8")] = val_text.encode("utf-8")

    # GNU gettext requires keys sorted by raw byte order
    sorted_keys = sorted(messages.keys())
    num_strings = len(sorted_keys)

    key_offsets: list[tuple[int, int]] = []
    val_offsets: list[tuple[int, int]] = []
    ids_blob = bytearray()
    strs_blob = bytearray()

    for key in sorted_keys:
        val = messages[key]
        key_offsets.append((len(key), len(ids_blob)))
        ids_blob.extend(key)
        ids_blob.append(0)
        val_offsets.append((len(val), len(strs_blob)))
        strs_blob.extend(val)
        strs_blob.append(0)

    header_size = 28  # 7 * 4 bytes
    orig_table_offset = header_size
    trans_table_offset = orig_table_offset + num_strings * 8
    ids_base_offset = trans_table_offset + num_strings * 8
    strs_base_offset = ids_base_offset + len(ids_blob)

    output = bytearray()
    output.extend(
        struct.pack(
            "<7I",
            0x950412DE,          # magic (little-endian)
            0,                   # revision
            num_strings,         # number of strings
            orig_table_offset,   # offset of table with original strings
            trans_table_offset,  # offset of table with translation strings
            0,                   # size of hashing table (unused)
            0,                   # offset of hashing table (unused)
        )
    )
    for length, rel_off in key_offsets:
        output.extend(struct.pack("<2I", length, ids_base_offset + rel_off))
    for length, rel_off in val_offsets:
        output.extend(struct.pack("<2I", length, strs_base_offset + rel_off))
    output.extend(ids_blob)
    output.extend(strs_blob)
    return bytes(output)


class Command(BaseCommand):
    help = "Validate .po files in LOCALE_PATHS and compile them into GNU gettext .mo files."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Validate .po files and verify .mo files are present and up to date without writing.",
        )
        parser.add_argument(
            "--locale",
            action="append",
            dest="locales",
            help="Restrict compilation to specific locale code(s), e.g. --locale de.",
        )

    def handle(self, *args, **options):
        check_only = options["check"]
        selected_locales = {loc.strip() for loc in (options.get("locales") or []) if loc.strip()}
        locale_paths = [Path(p) for p in getattr(settings, "LOCALE_PATHS", [])]

        po_files: list[Path] = []
        for base in locale_paths:
            if not base.exists():
                continue
            for po_path in sorted(base.glob("*/LC_MESSAGES/*.po")):
                lang_code = po_path.parent.parent.name
                if selected_locales and lang_code not in selected_locales:
                    continue
                po_files.append(po_path)

        if not po_files:
            raise CommandError("No .po translation files found in LOCALE_PATHS.")

        stale_errors: list[str] = []
        for po_path in po_files:
            entries = parse_po_file(po_path)
            validate_po_entries(entries, po_path)
            mo_bytes = compile_po_to_mo_bytes(entries)
            mo_path = po_path.with_suffix(".mo")
            count = sum(1 for e in entries if e["msgid"] != "")

            if check_only:
                if not mo_path.exists():
                    stale_errors.append(f"Missing compiled catalog: {mo_path}")
                elif mo_path.read_bytes() != mo_bytes:
                    stale_errors.append(f"Compiled catalog out of date: {mo_path}")
                else:
                    self.stdout.write(f"OK {po_path} ({count} entries)")
            else:
                mo_path.write_bytes(mo_bytes)
                self.stdout.write(f"Compiled {po_path} -> {mo_path} ({count} entries)")

        if stale_errors:
            raise CommandError("\n".join(stale_errors))
