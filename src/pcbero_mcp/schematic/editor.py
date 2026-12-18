"""KiCad 10 schematic (`.kicad_sch`) and project (`.kicad_pro` / `.kicad_pcb`) editor."""

from __future__ import annotations

import json
import math
import re
import uuid
from pathlib import Path
from typing import Any

from .library import extract_symbol_pins, get_symbol_info, prepare_embedded_symbol
from .sexpr import (
    Symbol,
    clone_node,
    dumps_sexpr,
    find_child,
    find_children,
    get_prop,
    node_tag,
    parse_sexpr,
    set_prop,
)

SCHEMATIC_VERSION = 20260306
PCB_VERSION = 20260206
GENERATOR_VERSION = "10.0"

_REF_NUM_RE = re.compile(r"^(.*?)(\d+)$")


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _snap(val: float) -> float:
    return round(float(val), 4)


def _snap_grid(val: float, grid: float | None) -> float:
    if grid is None or grid <= 0:
        return _snap(val)
    return _snap(round(float(val) / grid) * grid)


def _check_lockfile(sch_path: Path) -> str | None:
    lock1 = sch_path.parent / f"~{sch_path.name}.lck"
    lock2 = sch_path.parent / f".~lock.{sch_path.name}#"
    if lock1.exists() or lock2.exists():
        return (
            f"Schematic {sch_path.name} appears open in KiCad GUI (lockfile present); "
            "revert/reload in Eeschema after MCP edits or close Eeschema before overwriting."
        )
    return None


def create_project(project_dir: Path | str, name: str, paper: str = "A4") -> dict[str, Any]:
    """Create a minimal valid KiCad 10 project (`.kicad_pro`, `.kicad_sch`, `.kicad_pcb`)."""
    proj_dir = Path(project_dir).resolve()
    proj_dir.mkdir(parents=True, exist_ok=True)

    pro_path = proj_dir / f"{name}.kicad_pro"
    sch_path = proj_dir / f"{name}.kicad_sch"
    pcb_path = proj_dir / f"{name}.kicad_pcb"

    pro_data = {"meta": {"version": 1}}
    pro_path.write_text(json.dumps(pro_data, indent=2) + "\n", encoding="utf-8")

    root_uuid = _new_uuid()
    sch_ast = [
        Symbol("kicad_sch"),
        [Symbol("version"), SCHEMATIC_VERSION],
        [Symbol("generator"), "pcbero-mcp"],
        [Symbol("generator_version"), GENERATOR_VERSION],
        [Symbol("uuid"), root_uuid],
        [Symbol("paper"), paper],
        [Symbol("lib_symbols")],
        [
            Symbol("sheet_instances"),
            [Symbol("path"), "/", [Symbol("page"), "1"]],
        ],
        [Symbol("embedded_fonts"), Symbol("no")],
    ]
    sch_path.write_text(dumps_sexpr(sch_ast) + "\n", encoding="utf-8")

    pcb_ast = [
        Symbol("kicad_pcb"),
        [Symbol("version"), PCB_VERSION],
        [Symbol("generator"), "pcbnew"],
        [Symbol("generator_version"), GENERATOR_VERSION],
    ]
    pcb_path.write_text(dumps_sexpr(pcb_ast) + "\n", encoding="utf-8")

    return {
        "project_dir": str(proj_dir),
        "name": name,
        "kicad_pro": str(pro_path),
        "kicad_sch": str(sch_path),
        "kicad_pcb": str(pcb_path),
        "root_uuid": root_uuid,
    }


def _load_sch(sch_path: Path) -> list[Any]:
    path = Path(sch_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Schematic not found: {path}")
    ast = parse_sexpr(path.read_text(encoding="utf-8"))
    if node_tag(ast) != "kicad_sch":
        raise ValueError(f"Not a valid .kicad_sch file: {path}")
    return ast


def _save_sch(sch_path: Path, ast: list[Any]) -> None:
    Path(sch_path).resolve().write_text(dumps_sexpr(ast) + "\n", encoding="utf-8")


def _get_root_uuid(ast: list[Any]) -> str:
    u = find_child(ast, "uuid")
    if u and len(u) >= 2:
        return str(u[1])
    new_u = _new_uuid()
    ast.insert(4, [Symbol("uuid"), new_u])
    return new_u


def _ensure_lib_symbols_node(ast: list[Any]) -> list[Any]:
    ls = find_child(ast, "lib_symbols")
    if ls is not None:
        return ls
    ls = [Symbol("lib_symbols")]
    insert_idx = next(
        (i for i, item in enumerate(ast[1:], start=1) if node_tag(item) in {"symbol", "wire", "junction", "label", "global_label", "sheet_instances"}),
        len(ast),
    )
    ast.insert(insert_idx, ls)
    return ls


def _insert_before_sheet_instances(ast: list[Any], element: list[Any]) -> None:
    idx = next(
        (i for i, item in enumerate(ast[1:], start=1) if node_tag(item) in {"sheet_instances", "embedded_fonts"}),
        len(ast),
    )
    ast.insert(idx, element)


def compute_pin_world_pos(
    sym_x: float,
    sym_y: float,
    sym_angle: float,
    sym_mirror: str | None,
    pin_x: float,
    pin_y: float,
    pin_angle: float = 0.0,
) -> dict[str, float]:
    """Transform a symbol pin position and outgoing direction into schematic sheet coordinates."""
    px = float(pin_x)
    py = float(pin_y)
    # Outgoing direction away from symbol body is opposite the KiCad pin inward direction
    out_rad = math.radians(float(pin_angle) + 180.0)
    dx_sym = math.cos(out_rad)
    dy_sym = math.sin(out_rad)

    if sym_mirror == "x":
        py = -py
        dy_sym = -dy_sym
    elif sym_mirror == "y":
        px = -px
        dx_sym = -dx_sym

    rad = math.radians(float(sym_angle))
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)

    rx = px * cos_a - py * sin_a
    ry = px * sin_a + py * cos_a

    odx = dx_sym * cos_a - dy_sym * sin_a
    ody = dx_sym * sin_a + dy_sym * cos_a

    # Symbol Y points UP, schematic sheet Y points DOWN
    return {
        "x": _snap(float(sym_x) + rx),
        "y": _snap(float(sym_y) - ry),
        "out_dx": _snap(odx),
        "out_dy": _snap(-ody),
    }


def _symbol_instance_pins(ast: list[Any], sym_inst: list[Any]) -> list[dict[str, Any]]:
    lib_id_node = find_child(sym_inst, "lib_id")
    lib_id = str(lib_id_node[1]) if lib_id_node and len(lib_id_node) >= 2 else ""
    at_node = find_child(sym_inst, "at")
    sx = float(at_node[1]) if at_node and len(at_node) >= 2 else 0.0
    sy = float(at_node[2]) if at_node and len(at_node) >= 3 else 0.0
    sangle = float(at_node[3]) if at_node and len(at_node) >= 4 else 0.0
    mirror_node = find_child(sym_inst, "mirror")
    smirror = str(mirror_node[1]) if mirror_node and len(mirror_node) >= 2 else None
    unit_node = find_child(sym_inst, "unit")
    sunit = int(unit_node[1]) if unit_node and len(unit_node) >= 2 else 1

    lib_sym_node: list[Any] | None = None
    lib_symbols = find_child(ast, "lib_symbols")
    if lib_symbols:
        for candidate in find_children(lib_symbols, "symbol"):
            if len(candidate) >= 2 and str(candidate[1]) == lib_id:
                lib_sym_node = candidate
                break

    if lib_sym_node is not None:
        raw_pins = extract_symbol_pins(lib_sym_node)
    elif lib_id:
        raw_pins = get_symbol_info(lib_id)["pins"]
    else:
        raw_pins = []

    result: list[dict[str, Any]] = []
    for p in raw_pins:
        if p["unit"] not in (0, sunit):
            continue
        world = compute_pin_world_pos(sx, sy, sangle, smirror, p["x"], p["y"], p["angle"])
        result.append(
            {
                "number": p["number"],
                "name": p["name"],
                "etype": p["etype"],
                "x": world["x"],
                "y": world["y"],
                "out_dx": world["out_dx"],
                "out_dy": world["out_dy"],
            }
        )
    return result


def _find_symbol_instance(ast: list[Any], reference: str) -> list[Any]:
    for sym in find_children(ast, "symbol"):
        if get_prop(sym, "Reference") == reference:
            return sym
    raise KeyError(f"Symbol with Reference {reference!r} not found in schematic")


def _get_pin_world(ast: list[Any], reference: str, pin_number_or_name: str) -> dict[str, Any]:
    sym = _find_symbol_instance(ast, reference)
    pins = _symbol_instance_pins(ast, sym)
    for p in pins:
        if p["number"] == str(pin_number_or_name):
            return p
    for p in pins:
        if p["name"] == str(pin_number_or_name):
            return p
    available = [f"{p['number']}({p['name']})" for p in pins]
    raise KeyError(f"Pin {pin_number_or_name!r} not found on {reference!r}. Available: {available}")


def _next_reference(ast: list[Any], prefix: str) -> str:
    existing = {get_prop(sym, "Reference") or "" for sym in find_children(ast, "symbol")}
    idx = 1
    if prefix.startswith("#"):
        while f"{prefix}{idx:02d}" in existing:
            idx += 1
        return f"{prefix}{idx:02d}"
    while f"{prefix}{idx}" in existing:
        idx += 1
    return f"{prefix}{idx}"


def inspect_schematic(sch_path: Path | str) -> dict[str, Any]:
    """Return a structured summary of symbols, pin coordinates, wires, labels, and flags."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    paper_node = find_child(ast, "paper")

    symbols_out: list[dict[str, Any]] = []
    for sym in find_children(ast, "symbol"):
        at_n = find_child(sym, "at")
        lib_n = find_child(sym, "lib_id")
        uuid_n = find_child(sym, "uuid")
        unit_n = find_child(sym, "unit")
        mirror_n = find_child(sym, "mirror")
        symbols_out.append(
            {
                "reference": get_prop(sym, "Reference") or "",
                "value": get_prop(sym, "Value") or "",
                "footprint": get_prop(sym, "Footprint") or "",
                "lib_id": str(lib_n[1]) if lib_n and len(lib_n) >= 2 else "",
                "x": float(at_n[1]) if at_n and len(at_n) >= 2 else 0.0,
                "y": float(at_n[2]) if at_n and len(at_n) >= 3 else 0.0,
                "angle": float(at_n[3]) if at_n and len(at_n) >= 4 else 0.0,
                "mirror": str(mirror_n[1]) if mirror_n and len(mirror_n) >= 2 else None,
                "unit": int(unit_n[1]) if unit_n and len(unit_n) >= 2 else 1,
                "uuid": str(uuid_n[1]) if uuid_n and len(uuid_n) >= 2 else "",
                "pins": _symbol_instance_pins(ast, sym),
            }
        )

    wires_out = []
    for w in find_children(ast, "wire"):
        pts = find_child(w, "pts")
        xy_list = find_children(pts, "xy") if pts else []
        if len(xy_list) >= 2:
            wires_out.append(
                {
                    "start": [float(xy_list[0][1]), float(xy_list[0][2])],
                    "end": [float(xy_list[1][1]), float(xy_list[1][2])],
                }
            )

    def _extract_labels(tag: str) -> list[dict[str, Any]]:
        out = []
        for lb in find_children(ast, tag):
            at_n = find_child(lb, "at")
            out.append(
                {
                    "name": str(lb[1]) if len(lb) >= 2 else "",
                    "x": float(at_n[1]) if at_n and len(at_n) >= 2 else 0.0,
                    "y": float(at_n[2]) if at_n and len(at_n) >= 3 else 0.0,
                }
            )
        return out

    no_connects_out = []
    for nc in find_children(ast, "no_connect"):
        at_n = find_child(nc, "at")
        if at_n and len(at_n) >= 3:
            no_connects_out.append({"x": float(at_n[1]), "y": float(at_n[2])})

    res: dict[str, Any] = {
        "schematic": str(path),
        "uuid": _get_root_uuid(ast),
        "paper": str(paper_node[1]) if paper_node and len(paper_node) >= 2 else "A4",
        "symbol_count": len(symbols_out),
        "symbols": symbols_out,
        "wire_count": len(wires_out),
        "wires": wires_out,
        "labels": _extract_labels("label"),
        "global_labels": _extract_labels("global_label"),
        "no_connects": no_connects_out,
    }
    lock_warn = _check_lockfile(path)
    if lock_warn:
        res["warning"] = lock_warn
    return res


def _build_property(name: str, value: str, x: float, y: float, angle: float = 0.0, hide: bool = False) -> list[Any]:
    effects = [Symbol("effects"), [Symbol("font"), [Symbol("size"), 1.27, 1.27]]]
    if hide:
        effects.append([Symbol("hide"), Symbol("yes")])
    return [
        Symbol("property"),
        name,
        value,
        [Symbol("at"), _snap(x), _snap(y), angle],
        effects,
    ]


def add_symbol(
    sch_path: Path | str,
    lib_id: str,
    x: float,
    y: float,
    reference: str | None = None,
    value: str | None = None,
    footprint: str | None = None,
    angle: float = 0.0,
    mirror: str | None = None,
    unit: int = 1,
    project_name: str | None = None,
    snap_grid: float | None = 1.27,
) -> dict[str, Any]:
    """Embed `lib_id` if missing and place a symbol instance at (x, y) in the schematic."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    info = get_symbol_info(lib_id)
    x = _snap_grid(x, snap_grid)
    y = _snap_grid(y, snap_grid)

    # Ensure embedded symbol exists in lib_symbols
    lib_symbols = _ensure_lib_symbols_node(ast)
    already_embedded = any(
        len(item) >= 2 and str(item[1]) == lib_id
        for item in find_children(lib_symbols, "symbol")
    )
    if not already_embedded:
        lib_symbols.append(prepare_embedded_symbol(lib_id))

    if reference is None:
        prefix = info["reference_prefix"]
        if lib_id == "power:PWR_FLAG" and prefix == "#PWR":
            prefix = "#FLG"
        ref = _next_reference(ast, prefix)
    else:
        existing_refs = {get_prop(sym, "Reference") for sym in find_children(ast, "symbol")}
        if reference in existing_refs:
            raise ValueError(f"Duplicate reference {reference!r} already exists in {path.name}")
        ref = reference

    val = value if value is not None else info["value"]
    fp = footprint if footprint is not None else info["default_footprint"]
    root_uuid = _get_root_uuid(ast)
    proj_name = project_name or path.stem
    inst_uuid = _new_uuid()

    unit_pins = [p for p in info["pins"] if p["unit"] in (0, unit)]
    if not unit_pins and info["pins"]:
        raise ValueError(f"Symbol {lib_id!r} has no pins for unit {unit}; available units: {info['units']}")

    is_power = info["is_power"]
    sym_node: list[Any] = [
        Symbol("symbol"),
        [Symbol("lib_id"), lib_id],
        [Symbol("at"), _snap(x), _snap(y), angle],
    ]
    if mirror in ("x", "y"):
        sym_node.append([Symbol("mirror"), Symbol(mirror)])

    sym_node.extend(
        [
            [Symbol("unit"), int(unit)],
            [Symbol("exclude_from_sim"), Symbol("no")],
            [Symbol("in_bom"), Symbol("no") if is_power else Symbol("yes")],
            [Symbol("on_board"), Symbol("no") if is_power else Symbol("yes")],
            [Symbol("dnp"), Symbol("no")],
            [Symbol("fields_autoplaced"), Symbol("yes")],
            [Symbol("uuid"), inst_uuid],
            _build_property("Reference", ref, x, y - 3.81, hide=ref.startswith("#")),
            _build_property("Value", val, x, y + 3.81),
            _build_property("Footprint", fp, x, y, hide=True),
            _build_property("Datasheet", info["datasheet"], x, y, hide=True),
            _build_property("Description", info["description"], x, y, hide=True),
        ]
    )

    for p in unit_pins:
        sym_node.append([Symbol("pin"), str(p["number"]), [Symbol("uuid"), _new_uuid()]])

    sym_node.append(
        [
            Symbol("instances"),
            [
                Symbol("project"),
                proj_name,
                [
                    Symbol("path"),
                    f"/{root_uuid}",
                    [Symbol("reference"), ref],
                    [Symbol("unit"), int(unit)],
                ],
            ],
        ]
    )

    _insert_before_sheet_instances(ast, sym_node)
    _save_sch(path, ast)

    world_pins = _symbol_instance_pins(ast, sym_node)
    res: dict[str, Any] = {
        "reference": ref,
        "value": val,
        "lib_id": lib_id,
        "footprint": fp,
        "x": _snap(x),
        "y": _snap(y),
        "angle": angle,
        "mirror": mirror,
        "unit": unit,
        "uuid": inst_uuid,
        "pins": {p["number"]: p for p in world_pins},
    }
    lock_warn = _check_lockfile(path)
    if lock_warn:
        res["warning"] = lock_warn
    return res


def _make_wire_node(x1: float, y1: float, x2: float, y2: float) -> list[Any]:
    return [
        Symbol("wire"),
        [
            Symbol("pts"),
            [Symbol("xy"), _snap(x1), _snap(y1)],
            [Symbol("xy"), _snap(x2), _snap(y2)],
        ],
        [Symbol("stroke"), [Symbol("width"), 0], [Symbol("type"), Symbol("default")]],
        [Symbol("uuid"), _new_uuid()],
    ]


def _make_label_node(name: str, x: float, y: float, angle: float = 0.0, is_global: bool = False) -> list[Any]:
    if is_global:
        return [
            Symbol("global_label"),
            name,
            [Symbol("shape"), Symbol("bidirectional")],
            [Symbol("at"), _snap(x), _snap(y), angle],
            [Symbol("fields_autoplaced"), Symbol("yes")],
            [
                Symbol("effects"),
                [Symbol("font"), [Symbol("size"), 1.27, 1.27]],
                [Symbol("justify"), Symbol("left")],
            ],
            [Symbol("uuid"), _new_uuid()],
        ]
    return [
        Symbol("label"),
        name,
        [Symbol("at"), _snap(x), _snap(y), angle],
        [
            Symbol("effects"),
            [Symbol("font"), [Symbol("size"), 1.27, 1.27]],
            [Symbol("justify"), Symbol("left"), Symbol("bottom")],
        ],
        [Symbol("uuid"), _new_uuid()],
    ]


def _add_stub_and_label(
    ast: list[Any],
    pin_world: dict[str, Any],
    name: str,
    stub_length: float,
    is_global: bool,
) -> dict[str, Any]:
    px, py = pin_world["x"], pin_world["y"]
    dx, dy = pin_world["out_dx"], pin_world["out_dy"]
    ex = _snap(px + dx * stub_length)
    ey = _snap(py + dy * stub_length)
    if stub_length > 0:
        _insert_before_sheet_instances(ast, _make_wire_node(px, py, ex, ey))
    _insert_before_sheet_instances(ast, _make_label_node(name, ex, ey, angle=0.0, is_global=is_global))
    return {"wire": [[px, py], [ex, ey]], "label_pos": [ex, ey], "name": name, "global": is_global}


def connect_pins(
    sch_path: Path | str,
    from_ref: str,
    from_pin: str,
    to_ref: str,
    to_pin: str,
    style: str = "orthogonal",
    label: str | None = None,
    stub_length: float = 2.54,
) -> dict[str, Any]:
    """Connect two component pins with orthogonal/direct wires or net labels."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    p1 = _get_pin_world(ast, from_ref, from_pin)
    p2 = _get_pin_world(ast, to_ref, to_pin)

    wires_added: list[list[list[float]]] = []
    labels_added: list[dict[str, Any]] = []

    if style == "label":
        if not label:
            raise ValueError("`label` name is required when style='label'")
        labels_added.append(_add_stub_and_label(ast, p1, label, stub_length, is_global=False))
        labels_added.append(_add_stub_and_label(ast, p2, label, stub_length, is_global=False))
    else:
        x1, y1 = p1["x"], p1["y"]
        x2, y2 = p2["x"], p2["y"]
        if style == "direct" or x1 == x2 or y1 == y2:
            if (x1, y1) != (x2, y2):
                _insert_before_sheet_instances(ast, _make_wire_node(x1, y1, x2, y2))
                wires_added.append([[x1, y1], [x2, y2]])
        else:
            # L-shaped orthogonal route: (x1, y1) -> (x2, y1) -> (x2, y2)
            _insert_before_sheet_instances(ast, _make_wire_node(x1, y1, x2, y1))
            _insert_before_sheet_instances(ast, _make_wire_node(x2, y1, x2, y2))
            wires_added.append([[x1, y1], [x2, y1]])
            wires_added.append([[x2, y1], [x2, y2]])
        if label:
            lx = _snap((x1 + x2) / 2.0) if (style == "direct" or y1 == y2) else _snap((x1 + x2) / 2.0)
            ly = _snap((y1 + y2) / 2.0) if (style == "direct" or x1 == x2) else y1
            _insert_before_sheet_instances(ast, _make_label_node(label, lx, ly, angle=0.0, is_global=False))
            labels_added.append({"name": label, "pos": [lx, ly], "global": False})

    _save_sch(path, ast)
    return {
        "from": {"ref": from_ref, "pin": p1["number"], "x": p1["x"], "y": p1["y"]},
        "to": {"ref": to_ref, "pin": p2["number"], "x": p2["x"], "y": p2["y"]},
        "style": style,
        "wires_added": wires_added,
        "labels_added": labels_added,
    }


def add_label(
    sch_path: Path | str,
    name: str,
    ref: str,
    pin: str,
    is_global: bool = False,
    stub_length: float = 2.54,
) -> dict[str, Any]:
    """Attach a local or global net label to a symbol pin via an outgoing wire stub."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    p = _get_pin_world(ast, ref, pin)
    info = _add_stub_and_label(ast, p, name, stub_length, is_global=is_global)
    _save_sch(path, ast)
    return {"ref": ref, "pin": p["number"], **info}


def add_power_symbol(
    sch_path: Path | str,
    power_name: str,
    ref: str,
    pin: str,
    stub_length: float = 2.54,
    angle: float = 0.0,
) -> dict[str, Any]:
    """Attach a KiCad `power:<power_name>` symbol (e.g. GND, +5V, +3V3, PWR_FLAG) to a pin."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    p = _get_pin_world(ast, ref, pin)

    px, py = p["x"], p["y"]
    dx, dy = p["out_dx"], p["out_dy"]
    # Offset perpendicular slightly if placing PWR_FLAG on a pin that already has a stub,
    # or follow outgoing direction when stub_length > 0.
    if power_name == "PWR_FLAG" and stub_length > 0:
        # Place PWR_FLAG off a perpendicular/diagonal-safe orthogonal branch from the pin
        # so it does not collide with another power symbol placed along (dx, dy)
        ex = _snap(px + (-dy) * stub_length)
        ey = _snap(py + dx * stub_length)
    else:
        ex = _snap(px + dx * stub_length)
        ey = _snap(py + dy * stub_length)

    if stub_length > 0:
        _insert_before_sheet_instances(ast, _make_wire_node(px, py, ex, ey))
        _save_sch(path, ast)

    lib_id = f"power:{power_name}"
    placed = add_symbol(path, lib_id=lib_id, x=ex, y=ey, angle=angle, snap_grid=None)
    return {
        "power_symbol": placed["reference"],
        "lib_id": lib_id,
        "attached_to": {"ref": ref, "pin": p["number"], "x": px, "y": py},
        "wire": [[px, py], [ex, ey]] if stub_length > 0 else None,
        "symbol_pos": [ex, ey],
    }


def add_no_connect(sch_path: Path | str, ref: str, pin: str) -> dict[str, Any]:
    """Place a KiCad `no_connect` marker on an unused pin."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    p = _get_pin_world(ast, ref, pin)
    nc_node = [
        Symbol("no_connect"),
        [Symbol("at"), p["x"], p["y"]],
        [Symbol("uuid"), _new_uuid()],
    ]
    _insert_before_sheet_instances(ast, nc_node)
    _save_sch(path, ast)
    return {"ref": ref, "pin": p["number"], "x": p["x"], "y": p["y"]}


def update_or_remove_symbol(
    sch_path: Path | str,
    reference: str,
    action: str = "update",
    value: str | None = None,
    footprint: str | None = None,
    x: float | None = None,
    y: float | None = None,
    angle: float | None = None,
) -> dict[str, Any]:
    """Update properties/coordinates of a symbol or remove it from the schematic."""
    path = Path(sch_path).resolve()
    ast = _load_sch(path)
    sym = _find_symbol_instance(ast, reference)

    if action == "remove":
        ast.remove(sym)
        _save_sch(path, ast)
        return {"action": "removed", "reference": reference}

    if action != "update":
        raise ValueError(f"Unsupported action {action!r}; expected 'update' or 'remove'")

    if value is not None:
        set_prop(sym, "Value", value)
    if footprint is not None:
        set_prop(sym, "Footprint", footprint)

    at_node = find_child(sym, "at")
    if at_node and len(at_node) >= 3:
        old_x = float(at_node[1])
        old_y = float(at_node[2])
        old_a = float(at_node[3]) if len(at_node) >= 4 else 0.0
        new_x = _snap(x) if x is not None else old_x
        new_y = _snap(y) if y is not None else old_y
        new_a = float(angle) if angle is not None else old_a
        dx = new_x - old_x
        dy = new_y - old_y
        at_node[1] = new_x
        at_node[2] = new_y
        if len(at_node) >= 4:
            at_node[3] = new_a
        else:
            at_node.append(new_a)
        if dx != 0 or dy != 0:
            for prop in find_children(sym, "property"):
                pat = find_child(prop, "at")
                if pat and len(pat) >= 3:
                    pat[1] = _snap(float(pat[1]) + dx)
                    pat[2] = _snap(float(pat[2]) + dy)

    _save_sch(path, ast)
    return {
        "action": "updated",
        "reference": reference,
        "value": get_prop(sym, "Value"),
        "footprint": get_prop(sym, "Footprint"),
        "pins": _symbol_instance_pins(ast, sym),
    }
