"""Local KiCad symbol (.kicad_sym) and footprint (.kicad_mod) library indexer."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .sexpr import (
    Symbol,
    clone_node,
    find_child,
    find_children,
    get_prop,
    node_tag,
    parse_sexpr,
)

DEFAULT_SYMBOL_DIR = Path("/usr/share/kicad/symbols")
DEFAULT_FOOTPRINT_DIR = Path("/usr/share/kicad/footprints")

_SYM_HEADER_RE = re.compile(r'^\t\(symbol\s+"((?:[^"\\]|\\.)+)"', re.MULTILINE)
_SUBSYM_UNIT_RE = re.compile(r"_(\d+)_(\d+)$")


def get_symbol_dir() -> Path:
    return Path(os.environ.get("KICAD_SYMBOL_DIR", str(DEFAULT_SYMBOL_DIR)))


def get_footprint_dir() -> Path:
    return Path(os.environ.get("KICAD_FOOTPRINT_DIR", str(DEFAULT_FOOTPRINT_DIR)))


def split_lib_id(lib_id: str) -> tuple[str, str]:
    if ":" not in lib_id:
        raise ValueError(f"Expected 'Library:Name' format, got {lib_id!r}")
    lib_name, item_name = lib_id.split(":", 1)
    return lib_name, item_name


def _extract_balanced_block(text: str, start_idx: int) -> str:
    """Extract one complete balanced (...) block starting at start_idx."""
    depth = 0
    in_str = False
    esc = False
    n = len(text)
    for i in range(start_idx, n):
        ch = text[i]
        if esc:
            esc = False
        elif ch == "\\" and in_str:
            esc = True
        elif ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[start_idx : i + 1]
    raise ValueError("Unbalanced S-expression block in library file")


def _extract_symbol_block(lib_path: Path, sym_name: str) -> str:
    """Locate and extract the top-level `(symbol "<sym_name>" ...)` block."""
    text = lib_path.read_text(encoding="utf-8")
    escaped_name = re.escape(sym_name)
    pattern = re.compile(rf'(?m)^[ \t]?\(symbol\s+"{escaped_name}"\s*(?:\n|\r|$|\()')
    match = pattern.search(text)
    if not match:
        # Fallback: scan top-level symbol headers
        for m in _SYM_HEADER_RE.finditer(text):
            if m.group(1) == sym_name:
                return _extract_balanced_block(text, m.start() + 1)
        raise KeyError(f"Symbol {sym_name!r} not found in {lib_path}")
    paren_idx = text.find("(", match.start())
    return _extract_balanced_block(text, paren_idx)


def _rename_subsymbols(sym_node: list[Any], old_prefix: str, new_prefix: str) -> None:
    """Rename sub-symbol identifiers `<old>_<unit>_<demorgan>` to `<new>_<unit>_<demorgan>`."""
    old_head = f"{old_prefix}_"
    for child in find_children(sym_node, "symbol"):
        if len(child) >= 2 and isinstance(child[1], str):
            sub_name = child[1]
            if sub_name.startswith(old_head):
                child[1] = f"{new_prefix}_{sub_name[len(old_head):]}"


def _merge_extended_symbol(base_node: list[Any], child_node: list[Any], base_name: str, child_name: str) -> list[Any]:
    """Merge a child `(extends "<base_name>")` symbol onto a resolved base symbol."""
    merged = clone_node(base_node)
    merged[1] = child_name
    _rename_subsymbols(merged, base_name, child_name)

    # Map existing properties in merged by name
    prop_index: dict[str, int] = {}
    for idx in range(2, len(merged)):
        item = merged[idx]
        if node_tag(item) == "property" and len(item) >= 3:
            prop_index[str(item[1])] = idx

    for item in child_node[2:]:
        tag = node_tag(item)
        if tag == "extends":
            continue
        if tag == "property" and len(item) >= 3:
            pname = str(item[1])
            cloned = clone_node(item)
            if pname in prop_index:
                merged[prop_index[pname]] = cloned
            else:
                # Insert before sub-symbols if possible
                insert_at = next(
                    (i for i in range(2, len(merged)) if node_tag(merged[i]) == "symbol"),
                    len(merged),
                )
                merged.insert(insert_at, cloned)
                for k, v in list(prop_index.items()):
                    if v >= insert_at:
                        prop_index[k] = v + 1
                prop_index[pname] = insert_at
        elif tag == "symbol":
            merged.append(clone_node(item))
        elif tag is not None:
            existing_idx = next(
                (i for i in range(2, len(merged)) if node_tag(merged[i]) == tag),
                None,
            )
            if existing_idx is not None:
                merged[existing_idx] = clone_node(item)
            else:
                merged.insert(2, clone_node(item))

    return merged


def load_symbol_sexpr(lib_id: str, _seen: set[str] | None = None) -> list[Any]:
    """Load a resolved symbol S-expression from local `.kicad_sym` libraries."""
    lib_name, sym_name = split_lib_id(lib_id)
    sym_dir = get_symbol_dir()
    lib_path = sym_dir / f"{lib_name}.kicad_sym"
    if not lib_path.is_file():
        raise FileNotFoundError(f"Symbol library not found: {lib_path}")

    seen = set(_seen or ())
    if lib_id in seen:
        raise ValueError(f"Circular symbol inheritance detected for {lib_id!r}")
    seen.add(lib_id)

    block = _extract_symbol_block(lib_path, sym_name)
    node = parse_sexpr(block)

    extends_node = find_child(node, "extends")
    if extends_node and len(extends_node) >= 2:
        base_name = str(extends_node[1])
        base_node = load_symbol_sexpr(f"{lib_name}:{base_name}", _seen=seen)
        node = _merge_extended_symbol(base_node, node, base_name, sym_name)

    return node


def prepare_embedded_symbol(lib_id: str) -> list[Any]:
    """Return a symbol S-expression ready to embed into `(lib_symbols ...)` of a `.kicad_sch`."""
    lib_name, sym_name = split_lib_id(lib_id)
    node = clone_node(load_symbol_sexpr(lib_id))
    # Outer symbol uses `"Lib:Name"`, inner sub-symbols remain `"Name_0_1"`, etc.
    node[1] = f"{lib_name}:{sym_name}"
    return node


def extract_symbol_pins(sym_node: list[Any]) -> list[dict[str, Any]]:
    """Extract all pins from a resolved symbol S-expression (library or embedded)."""
    pins: list[dict[str, Any]] = []
    for sub in find_children(sym_node, "symbol"):
        sub_name = str(sub[1]) if len(sub) >= 2 else ""
        unit_match = _SUBSYM_UNIT_RE.search(sub_name)
        unit_num = int(unit_match.group(1)) if unit_match else 0
        demorgan = int(unit_match.group(2)) if unit_match else 1
        if demorgan not in (0, 1):
            # Skip alternate De Morgan body variants to avoid duplicate pin entries
            continue

        for pin_node in find_children(sub, "pin"):
            # (pin <etype> <style> (at x y angle) (length len) (name "N" ...) (number "1" ...))
            etype = str(pin_node[1]) if len(pin_node) >= 2 else "unspecified"
            style = str(pin_node[2]) if len(pin_node) >= 3 else "line"
            at_node = find_child(pin_node, "at")
            px = float(at_node[1]) if at_node and len(at_node) >= 2 else 0.0
            py = float(at_node[2]) if at_node and len(at_node) >= 3 else 0.0
            pangle = float(at_node[3]) if at_node and len(at_node) >= 4 else 0.0
            len_node = find_child(pin_node, "length")
            plen = float(len_node[1]) if len_node and len(len_node) >= 2 else 0.0
            name_node = find_child(pin_node, "name")
            pname = str(name_node[1]) if name_node and len(name_node) >= 2 else ""
            num_node = find_child(pin_node, "number")
            pnum = str(num_node[1]) if num_node and len(num_node) >= 2 else ""

            pins.append(
                {
                    "number": pnum,
                    "name": pname,
                    "etype": etype,
                    "style": style,
                    "x": px,
                    "y": py,
                    "angle": pangle,
                    "length": plen,
                    "unit": unit_num,
                }
            )
    return pins


def get_symbol_info(lib_id: str) -> dict[str, Any]:
    """Return structured metadata and pin list for a KiCad library symbol."""
    node = load_symbol_sexpr(lib_id)
    pins = extract_symbol_pins(node)
    units = sorted({p["unit"] for p in pins if p["unit"] > 0}) or [1]
    is_power = find_child(node, "power") is not None
    return {
        "lib_id": lib_id,
        "reference_prefix": get_prop(node, "Reference") or "U",
        "value": get_prop(node, "Value") or split_lib_id(lib_id)[1],
        "default_footprint": get_prop(node, "Footprint") or "",
        "datasheet": get_prop(node, "Datasheet") or "",
        "description": get_prop(node, "Description") or "",
        "keywords": get_prop(node, "ki_keywords") or "",
        "fp_filters": get_prop(node, "ki_fp_filters") or "",
        "is_power": is_power,
        "units": units,
        "pins": pins,
    }


def _scan_sym_metadata(lib_path: Path) -> list[dict[str, str]]:
    """Fast line-oriented metadata scan of top-level symbols in a `.kicad_sym` file."""
    lib_name = lib_path.stem
    results: list[dict[str, str]] = []
    current_name: str | None = None
    current_meta: dict[str, str] = {}

    with lib_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith('\t(symbol "'):
                if current_name is not None:
                    results.append(current_meta)
                m = _SYM_HEADER_RE.match(line)
                if m:
                    current_name = m.group(1)
                    current_meta = {
                        "lib_id": f"{lib_name}:{current_name}",
                        "name": current_name,
                        "library": lib_name,
                        "description": "",
                        "keywords": "",
                        "default_footprint": "",
                        "fp_filters": "",
                    }
                else:
                    current_name = None
            elif current_name is not None and line.startswith('\t\t(property "'):
                if line.startswith('\t\t(property "Description" '):
                    current_meta["description"] = _extract_second_quoted(line)
                elif line.startswith('\t\t(property "ki_keywords" '):
                    current_meta["keywords"] = _extract_second_quoted(line)
                elif line.startswith('\t\t(property "Footprint" '):
                    current_meta["default_footprint"] = _extract_second_quoted(line)
                elif line.startswith('\t\t(property "ki_fp_filters" '):
                    current_meta["fp_filters"] = _extract_second_quoted(line)

    if current_name is not None:
        results.append(current_meta)
    return results


def _extract_second_quoted(line: str) -> str:
    """Extract the 2nd quoted string on a KiCad property line."""
    # Example: \t\t(property "Description" "Resistor"
    first_end = line.find('"', line.find('"') + 1)
    if first_end == -1:
        return ""
    second_start = line.find('"', first_end + 1)
    if second_start == -1:
        return ""
    chars: list[str] = []
    esc = False
    for ch in line[second_start + 1 :]:
        if esc:
            chars.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == '"':
            break
        else:
            chars.append(ch)
    return "".join(chars)


def search_symbols(query: str, library: str | None = None, limit: int = 25) -> list[dict[str, str]]:
    """Search symbols in local `.kicad_sym` libraries by name, description, or keywords."""
    sym_dir = get_symbol_dir()
    if not sym_dir.is_dir():
        return []

    tokens = [t.lower() for t in query.strip().split() if t]
    if library:
        files = [sym_dir / f"{library}.kicad_sym"]
        files = [f for f in files if f.is_file()]
    else:
        files = sorted(sym_dir.glob("*.kicad_sym"))

    scored: list[tuple[int, dict[str, str]]] = []
    q_lower = query.strip().lower()

    for lib_path in files:
        for meta in _scan_sym_metadata(lib_path):
            name_l = meta["name"].lower()
            lib_id_l = meta["lib_id"].lower()
            haystack = f"{lib_id_l} {meta['description'].lower()} {meta['keywords'].lower()}"
            if not all(tok in haystack for tok in tokens):
                continue
            score = 0
            if name_l == q_lower or lib_id_l == q_lower:
                score = 100
            elif name_l.startswith(q_lower):
                score = 50
            elif q_lower in name_l:
                score = 30
            else:
                score = 10
            scored.append((score, meta))

    scored.sort(key=lambda pair: (-pair[0], len(pair[1]["name"]), pair[1]["lib_id"]))
    return [item for _, item in scored[:limit]]


def _parse_footprint_summary(fp_path: Path, lib_name: str) -> dict[str, Any]:
    """Read key metadata from a `.kicad_mod` file quickly."""
    text = fp_path.read_text(encoding="utf-8", errors="replace")
    descr = ""
    tags = ""
    attr = ""
    pad_nums: set[str] = set()

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('(descr "'):
            descr = stripped[8:-2] if stripped.endswith('")') else stripped[8:]
        elif stripped.startswith('(tags "'):
            tags = stripped[7:-2] if stripped.endswith('")') else stripped[7:]
        elif stripped.startswith("(attr "):
            attr = stripped[6:-1].strip()
        elif stripped.startswith("(pad "):
            parts = stripped.split(None, 2)
            if len(parts) >= 2:
                pad_nums.add(parts[1].strip('"'))

    return {
        "fp_id": f"{lib_name}:{fp_path.stem}",
        "name": fp_path.stem,
        "library": lib_name,
        "description": descr,
        "tags": tags,
        "attr": attr,
        "pad_count": len(pad_nums),
    }


def search_footprints(query: str, library: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
    """Search footprints in local `.pretty` libraries by name, description, or tags."""
    fp_dir = get_footprint_dir()
    if not fp_dir.is_dir():
        return []

    tokens = [t.lower() for t in query.strip().split() if t]
    if library:
        lib_name = library[:-7] if library.endswith(".pretty") else library
        pretty_dirs = [fp_dir / f"{lib_name}.pretty"]
        pretty_dirs = [d for d in pretty_dirs if d.is_dir()]
    else:
        pretty_dirs = sorted(d for d in fp_dir.glob("*.pretty") if d.is_dir())

    candidates: list[tuple[int, str, Path]] = []
    q_lower = query.strip().lower()

    for pdir in pretty_dirs:
        lib_name = pdir.stem
        for mod_file in sorted(pdir.glob("*.kicad_mod")):
            fp_id_l = f"{lib_name}:{mod_file.stem}".lower()
            name_l = mod_file.stem.lower()
            if not tokens or all(tok in fp_id_l for tok in tokens):
                score = 100 if (name_l == q_lower or fp_id_l == q_lower) else (50 if name_l.startswith(q_lower) else 20)
                candidates.append((score, lib_name, mod_file))

    # If few matches on filename alone, also scan descriptions/tags
    if len(candidates) < limit and tokens:
        seen_paths = {c[2] for c in candidates}
        for pdir in pretty_dirs:
            lib_name = pdir.stem
            for mod_file in sorted(pdir.glob("*.kicad_mod")):
                if mod_file in seen_paths:
                    continue
                summary = _parse_footprint_summary(mod_file, lib_name)
                haystack = f"{summary['fp_id']} {summary['description']} {summary['tags']}".lower()
                if all(tok in haystack for tok in tokens):
                    candidates.append((10, lib_name, mod_file))
                    if len(candidates) >= limit * 3:
                        break
            if len(candidates) >= limit * 3:
                break

    candidates.sort(key=lambda item: (-item[0], len(item[2].stem), item[2].stem))
    results: list[dict[str, Any]] = []
    for _, lib_name, mod_file in candidates[:limit]:
        results.append(_parse_footprint_summary(mod_file, lib_name))
    return results
