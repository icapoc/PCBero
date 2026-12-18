"""Headless KiCad 10 PCB backend powered by native `pcbnew` Python bindings."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from ..schematic.library import get_footprint_dir, split_lib_id
from .cli_runner import export_sch_netlist


def _ensure_writable_xdg() -> None:
    cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kicad"
    probe = cfg
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not os.access(probe, os.W_OK):
        tmp_cfg = Path(tempfile.gettempdir()) / "pcbero_kicad_config"
        tmp_cfg.mkdir(parents=True, exist_ok=True)
        os.environ["XDG_CONFIG_HOME"] = str(tmp_cfg)


def _pcbnew():
    _ensure_writable_xdg()
    import pcbnew  # type: ignore

    return pcbnew


def _mm(pcbnew_mod: Any, val: float) -> int:
    return int(pcbnew_mod.FromMM(float(val)))


def _to_mm(pcbnew_mod: Any, val: int) -> float:
    return round(float(pcbnew_mod.ToMM(int(val))), 4)


def _check_pcb_lockfile(pcb_path: Path) -> str | None:
    lock1 = pcb_path.parent / f"~{pcb_path.name}.lck"
    lock2 = pcb_path.parent / f".~lock.{pcb_path.name}#"
    if lock1.exists() or lock2.exists():
        return (
            f"PCB {pcb_path.name} appears open in KiCad GUI (lockfile present); "
            "revert/reload in PCB Editor after headless edits."
        )
    return None


def _load_board(pcb_path: Path) -> tuple[Any, Any]:
    pcbnew_mod = _pcbnew()
    path = Path(pcb_path).resolve()
    if path.is_file():
        board = pcbnew_mod.LoadBoard(str(path))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        board = pcbnew_mod.CreateEmptyBoard()
    return pcbnew_mod, board


def _save_board(pcbnew_mod: Any, board: Any, pcb_path: Path) -> None:
    pcbnew_mod.SaveBoard(str(Path(pcb_path).resolve()), board)


def _resolve_kiid_path(comp: dict[str, Any]) -> str:
    sheet_ts = str(comp.get("sheet_tstamps") or "/").strip()
    comp_ts = str(comp.get("tstamps") or "").strip().lstrip("/")
    if not comp_ts:
        return "/"
    base = sheet_ts.rstrip("/")
    return f"{base}/{comp_ts}" if base else f"/{comp_ts}"


def _fp_summary(pcbnew_mod: Any, fp: Any) -> dict[str, Any]:
    pos = fp.GetPosition()
    pads = []
    for pad in fp.Pads():
        ppos = pad.GetPosition()
        pads.append(
            {
                "number": pad.GetNumber(),
                "net": pad.GetNetname(),
                "x": _to_mm(pcbnew_mod, ppos.x),
                "y": _to_mm(pcbnew_mod, ppos.y),
            }
        )
    return {
        "reference": fp.GetReference(),
        "value": fp.GetValue(),
        "fp_id": fp.GetFPIDAsString(),
        "path": fp.GetPath().AsString(),
        "x": _to_mm(pcbnew_mod, pos.x),
        "y": _to_mm(pcbnew_mod, pos.y),
        "angle": round(float(fp.GetOrientationDegrees()), 4),
        "side": "B.Cu" if fp.IsFlipped() else "F.Cu",
        "pads": pads,
    }


def _sync_fp_fields(fp: Any, comp: dict[str, Any]) -> None:
    """Sync Description, Datasheet, and schematic fields onto the PCB footprint."""
    fp.SetField("Description", str(comp.get("description") or ""))
    fp.SetField("Datasheet", str(comp.get("datasheet") or ""))
    for fname, fval in (comp.get("fields") or {}).items():
        if fname in ("Reference", "Value", "Footprint", "Description", "Datasheet"):
            continue
        fp.SetField(str(fname), str(fval))


def sync_from_schematic(
    sch_path: Path | str,
    pcb_path: Path | str,
    start_x: float = 110.0,
    start_y: float = 110.0,
    spacing_x: float = 12.0,
    spacing_y: float = 10.0,
    cols: int = 5,
    remove_orphans: bool = False,
) -> dict[str, Any]:
    """Export schematic netlist and synchronize footprints & nets onto `.kicad_pcb` preserving placement."""
    sch = Path(sch_path).resolve()
    pcb = Path(pcb_path).resolve()
    netlist = export_sch_netlist(sch)
    components = netlist["components"]

    missing_fp = [c["ref"] for c in components if not c.get("footprint")]
    if missing_fp:
        raise ValueError(
            f"Cannot sync PCB; components missing Footprint property in schematic: {missing_fp}"
        )

    pcbnew_mod, board = _load_board(pcb)
    fp_root = get_footprint_dir()

    added: list[str] = []
    updated: list[str] = []
    replaced: list[str] = []
    removed: list[str] = []

    expected_refs = {c["ref"] for c in components}
    new_idx = 0

    for comp in components:
        ref = comp["ref"]
        val = comp["value"]
        fp_id = comp["footprint"]
        kiid_str = _resolve_kiid_path(comp)
        lib_name, fp_name = split_lib_id(fp_id)
        pretty_dir = fp_root / f"{lib_name}.pretty"
        mod_file = pretty_dir / f"{fp_name}.kicad_mod"
        if not mod_file.is_file():
            raise FileNotFoundError(f"Footprint file not found: {mod_file}")

        existing = None
        if kiid_str != "/":
            existing = board.FindFootprintByPath(pcbnew_mod.KIID_PATH(kiid_str))
        if existing is None:
            existing = board.FindFootprintByReference(ref)

        if existing is not None:
            existing_fpid = existing.GetFPIDAsString()
            existing_fp_name = existing_fpid.split(":", 1)[-1]
            if existing_fpid == fp_id or existing_fp_name == fp_name:
                existing.SetFPID(pcbnew_mod.LIB_ID(lib_name, fp_name))
                existing.SetReference(ref)
                existing.SetValue(val)
                _sync_fp_fields(existing, comp)
                if kiid_str != "/":
                    existing.SetPath(pcbnew_mod.KIID_PATH(kiid_str))
                updated.append(ref)
            else:
                saved_pos = pcbnew_mod.VECTOR2I(existing.GetPosition())
                saved_angle = float(existing.GetOrientationDegrees())
                saved_flipped = bool(existing.IsFlipped())
                board.Remove(existing)

                fp = pcbnew_mod.FootprintLoad(str(pretty_dir), fp_name)
                fp.SetFPID(pcbnew_mod.LIB_ID(lib_name, fp_name))
                fp.SetReference(ref)
                fp.SetValue(val)
                _sync_fp_fields(fp, comp)
                if kiid_str != "/":
                    fp.SetPath(pcbnew_mod.KIID_PATH(kiid_str))
                fp.SetPosition(saved_pos)
                if saved_flipped:
                    fp.Flip(saved_pos, False)
                fp.SetOrientationDegrees(saved_angle)
                board.Add(fp)
                replaced.append(ref)
        else:
            fp = pcbnew_mod.FootprintLoad(str(pretty_dir), fp_name)
            fp.SetFPID(pcbnew_mod.LIB_ID(lib_name, fp_name))
            fp.SetReference(ref)
            fp.SetValue(val)
            _sync_fp_fields(fp, comp)
            if kiid_str != "/":
                fp.SetPath(pcbnew_mod.KIID_PATH(kiid_str))
            col = new_idx % max(1, cols)
            row = new_idx // max(1, cols)
            new_idx += 1
            pos = pcbnew_mod.VECTOR2I(
                _mm(pcbnew_mod, start_x + col * spacing_x),
                _mm(pcbnew_mod, start_y + row * spacing_y),
            )
            fp.SetPosition(pos)
            board.Add(fp)
            added.append(ref)

    if remove_orphans:
        for fp in list(board.GetFootprints()):
            if fp.GetReference() not in expected_refs:
                removed.append(fp.GetReference())
                board.Remove(fp)

    # Sync nets & pad net assignments
    for net_name in netlist["nets"]:
        if not net_name:
            continue
        if board.FindNet(net_name) is None:
            board.Add(pcbnew_mod.NETINFO_ITEM(board, net_name))
    board.BuildListOfNets()

    pad_net_map: dict[tuple[str, str], str] = {}
    for net_name, nodes in netlist["nets"].items():
        if not net_name:
            continue
        for node in nodes:
            pad_net_map[(node["ref"], str(node["pin"]))] = net_name

    for fp in board.GetFootprints():
        ref = fp.GetReference()
        for pad in fp.Pads():
            target_net = pad_net_map.get((ref, str(pad.GetNumber())))
            if target_net:
                net_obj = board.FindNet(target_net)
                if net_obj is not None:
                    pad.SetNet(net_obj)
            else:
                pad.SetNetCode(0)

    board.BuildConnectivity()
    _save_board(pcbnew_mod, board, pcb)

    res: dict[str, Any] = {
        "backend": "pcbnew_headless",
        "schematic": str(sch),
        "pcb": str(pcb),
        "added": added,
        "updated": updated,
        "replaced": replaced,
        "removed": removed,
        "footprint_count": len(board.GetFootprints()),
        "net_count": len([n for n in netlist["nets"] if n]),
        "unconnected_count": int(board.GetConnectivity().GetUnconnectedCount(False)),
    }
    lock_warn = _check_pcb_lockfile(pcb)
    if lock_warn:
        res["warning"] = lock_warn
    return res


def set_board_setup(
    pcb_path: Path | str,
    width_mm: float | None = None,
    height_mm: float | None = None,
    origin_x: float = 100.0,
    origin_y: float = 100.0,
    copper_layers: int | None = None,
    min_track_width_mm: float | None = None,
    min_clearance_mm: float | None = None,
    min_via_size_mm: float | None = None,
    min_via_drill_mm: float | None = None,
    copper_edge_clearance_mm: float | None = None,
    replace_outline: bool = True,
) -> dict[str, Any]:
    """Configure board outline (`Edge.Cuts`), copper layer count, and design rules."""
    pcb = Path(pcb_path).resolve()
    pcbnew_mod, board = _load_board(pcb)

    if width_mm is not None and height_mm is not None:
        if width_mm <= 0 or height_mm <= 0:
            raise ValueError("Board width_mm and height_mm must be positive")
        if replace_outline:
            for d in list(board.GetDrawings()):
                if d.GetLayer() == pcbnew_mod.Edge_Cuts:
                    board.Remove(d)
        rect = pcbnew_mod.PCB_SHAPE(board)
        rect.SetShape(pcbnew_mod.SHAPE_T_RECT)
        rect.SetLayer(pcbnew_mod.Edge_Cuts)
        rect.SetStart(pcbnew_mod.VECTOR2I(_mm(pcbnew_mod, origin_x), _mm(pcbnew_mod, origin_y)))
        rect.SetEnd(
            pcbnew_mod.VECTOR2I(
                _mm(pcbnew_mod, origin_x + width_mm),
                _mm(pcbnew_mod, origin_y + height_mm),
            )
        )
        rect.SetWidth(_mm(pcbnew_mod, 0.1))
        board.Add(rect)

    ds = board.GetDesignSettings()
    if copper_layers is not None:
        ds.SetCopperLayerCount(int(copper_layers))
    if min_track_width_mm is not None:
        ds.m_TrackMinWidth = _mm(pcbnew_mod, min_track_width_mm)
    if min_clearance_mm is not None:
        ds.m_MinClearance = _mm(pcbnew_mod, min_clearance_mm)
    if min_via_size_mm is not None:
        ds.m_ViasMinSize = _mm(pcbnew_mod, min_via_size_mm)
    if min_via_drill_mm is not None:
        ds.m_MinThroughDrill = _mm(pcbnew_mod, min_via_drill_mm)
    if copper_edge_clearance_mm is not None:
        ds.m_CopperEdgeClearance = _mm(pcbnew_mod, copper_edge_clearance_mm)

    _save_board(pcbnew_mod, board, pcb)
    return inspect_board(pcb)


def _edge_cuts_bbox_mm(pcbnew_mod: Any, board: Any) -> dict[str, float] | None:
    """Return centerline bounding box of Edge.Cuts drawings in mm."""
    xs0: list[int] = []
    ys0: list[int] = []
    xs1: list[int] = []
    ys1: list[int] = []
    for d in board.GetDrawings():
        if d.GetLayer() != pcbnew_mod.Edge_Cuts:
            continue
        db = d.GetBoundingBox()
        if db.GetWidth() <= 0 and db.GetHeight() <= 0:
            continue
        half_w = int(d.GetWidth()) // 2 if hasattr(d, "GetWidth") else 0
        xs0.append(db.GetX() + half_w)
        ys0.append(db.GetY() + half_w)
        xs1.append(db.GetRight() - half_w)
        ys1.append(db.GetBottom() - half_w)

    if xs0:
        x0, y0, x1, y1 = min(xs0), min(ys0), max(xs1), max(ys1)
        if x1 > x0 and y1 > y0:
            return {
                "origin_x": _to_mm(pcbnew_mod, x0),
                "origin_y": _to_mm(pcbnew_mod, y0),
                "width_mm": _to_mm(pcbnew_mod, x1 - x0),
                "height_mm": _to_mm(pcbnew_mod, y1 - y0),
            }

    bbox = board.GetBoardEdgesBoundingBox()
    if bbox.GetWidth() > 0 and bbox.GetHeight() > 0:
        return {
            "origin_x": _to_mm(pcbnew_mod, bbox.GetX()),
            "origin_y": _to_mm(pcbnew_mod, bbox.GetY()),
            "width_mm": _to_mm(pcbnew_mod, bbox.GetWidth()),
            "height_mm": _to_mm(pcbnew_mod, bbox.GetHeight()),
        }
    return None


def inspect_board(pcb_path: Path | str) -> dict[str, Any]:
    """Inspect a `.kicad_pcb`: Edge.Cuts bbox, rules, footprints, pads, nets, tracks, vias, zones."""
    pcb = Path(pcb_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    pcbnew_mod, board = _load_board(pcb)
    board.BuildConnectivity()

    outline_bbox = _edge_cuts_bbox_mm(pcbnew_mod, board)

    ds = board.GetDesignSettings()
    design_rules_mm = {
        "copper_layers": int(board.GetCopperLayerCount()),
        "min_track_width": _to_mm(pcbnew_mod, ds.m_TrackMinWidth),
        "min_clearance": _to_mm(pcbnew_mod, ds.m_MinClearance),
        "min_via_size": _to_mm(pcbnew_mod, ds.m_ViasMinSize),
        "min_through_drill": _to_mm(pcbnew_mod, ds.m_MinThroughDrill),
        "copper_edge_clearance": _to_mm(pcbnew_mod, ds.m_CopperEdgeClearance),
    }

    footprints = [_fp_summary(pcbnew_mod, fp) for fp in board.GetFootprints()]

    net_counts: dict[str, int] = {}
    for fp in footprints:
        for pad in fp["pads"]:
            n = pad["net"]
            if n:
                net_counts[n] = net_counts.get(n, 0) + 1

    tracks = 0
    vias = 0
    for t in board.GetTracks():
        if isinstance(t, pcbnew_mod.PCB_VIA):
            vias += 1
        else:
            tracks += 1

    zones = []
    for z in board.Zones():
        zones.append(
            {
                "net": z.GetNetname(),
                "layer": board.GetLayerName(z.GetLayer()),
                "priority": int(z.GetAssignedPriority()),
                "filled_area_mm2": round(float(z.GetFilledArea()) / 1e12, 4),
            }
        )

    res: dict[str, Any] = {
        "backend": "pcbnew_headless",
        "pcb": str(pcb),
        "outline_bbox_mm": outline_bbox,
        "design_rules_mm": design_rules_mm,
        "footprint_count": len(footprints),
        "footprints": footprints,
        "nets": net_counts,
        "track_count": tracks,
        "via_count": vias,
        "zone_count": len(zones),
        "zones": zones,
        "unconnected_count": int(board.GetConnectivity().GetUnconnectedCount(False)),
    }
    lock_warn = _check_pcb_lockfile(pcb)
    if lock_warn:
        res["warning"] = lock_warn
    return res


def place_footprint(
    pcb_path: Path | str,
    reference: str,
    x_mm: float,
    y_mm: float,
    angle_deg: float | None = None,
    side: str | None = None,
) -> dict[str, Any]:
    """Place, rotate, or flip a footprint on the PCB."""
    pcb = Path(pcb_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    pcbnew_mod, board = _load_board(pcb)
    fp = board.FindFootprintByReference(reference)
    if fp is None:
        raise KeyError(f"Footprint {reference!r} not found in {pcb.name}")

    pos = pcbnew_mod.VECTOR2I(_mm(pcbnew_mod, x_mm), _mm(pcbnew_mod, y_mm))
    fp.SetPosition(pos)

    if side is not None:
        if side not in ("F.Cu", "B.Cu"):
            raise ValueError(f"side must be 'F.Cu' or 'B.Cu', got {side!r}")
        want_flipped = side == "B.Cu"
        if bool(fp.IsFlipped()) != want_flipped:
            fp.Flip(fp.GetPosition(), False)

    if angle_deg is not None:
        fp.SetOrientationDegrees(float(angle_deg))

    board.BuildConnectivity()
    _save_board(pcbnew_mod, board, pcb)
    return {"backend": "pcbnew_headless", "footprint": _fp_summary(pcbnew_mod, fp)}


def add_zone(
    pcb_path: Path | str,
    net_name: str,
    layer: str = "B.Cu",
    points_mm: list[list[float]] | None = None,
    inset_mm: float = 0.3,
    clearance_mm: float = 0.25,
    min_thickness_mm: float = 0.2,
    priority: int = 0,
    refill: bool = True,
) -> dict[str, Any]:
    """Add a copper pour zone on `layer` attached to `net_name` and optionally refill all zones."""
    pcb = Path(pcb_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    pcbnew_mod, board = _load_board(pcb)

    net = board.FindNet(net_name)
    if net is None:
        raise KeyError(f"Net {net_name!r} not found in board")

    layer_id = board.GetLayerID(layer)
    if layer_id < 0:
        raise ValueError(f"Invalid layer name {layer!r}")

    if points_mm is None:
        outline_bbox = _edge_cuts_bbox_mm(pcbnew_mod, board)
        if not outline_bbox:
            raise ValueError("Define Edge.Cuts first or pass explicit points_mm")
        x0 = outline_bbox["origin_x"] + inset_mm
        y0 = outline_bbox["origin_y"] + inset_mm
        x1 = outline_bbox["origin_x"] + outline_bbox["width_mm"] - inset_mm
        y1 = outline_bbox["origin_y"] + outline_bbox["height_mm"] - inset_mm
        if x1 <= x0 or y1 <= y0:
            raise ValueError("inset_mm is too large for current Edge.Cuts bounding box")
        poly_pts = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    else:
        if len(points_mm) < 3:
            raise ValueError("points_mm requires at least 3 points")
        poly_pts = points_mm

    z = pcbnew_mod.ZONE(board)
    z.SetLayer(layer_id)
    z.SetNet(net)
    z.SetLocalClearance(_mm(pcbnew_mod, clearance_mm))
    z.SetMinThickness(_mm(pcbnew_mod, min_thickness_mm))
    z.SetAssignedPriority(int(priority))
    ol = z.Outline()
    ol.NewOutline()
    for pt in poly_pts:
        ol.Append(_mm(pcbnew_mod, pt[0]), _mm(pcbnew_mod, pt[1]))
    board.Add(z)

    if refill:
        board.BuildConnectivity()
        pcbnew_mod.ZONE_FILLER(board).Fill(board.Zones())

    _save_board(pcbnew_mod, board, pcb)
    return {
        "backend": "pcbnew_headless",
        "pcb": str(pcb),
        "net": net_name,
        "layer": layer,
        "priority": int(priority),
        "refilled": bool(refill),
        "filled_area_mm2": round(float(z.GetFilledArea()) / 1e12, 4),
        "zone_count": len(board.Zones()),
    }


def route_track_and_via(
    pcb_path: Path | str,
    net_name: str,
    points_mm: list[list[float]] | None = None,
    layer: str = "F.Cu",
    width_mm: float = 0.25,
    vias_mm: list[list[float]] | None = None,
    via_diameter_mm: float = 0.6,
    via_drill_mm: float = 0.3,
    locked: bool = False,
) -> dict[str, Any]:
    """Add manual track segments and/or through vias for `net_name`."""
    pcb = Path(pcb_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    if (not points_mm or len(points_mm) < 2) and not vias_mm:
        raise ValueError("Provide `points_mm` (at least 2 points) and/or `vias_mm`")

    pcbnew_mod, board = _load_board(pcb)
    net = board.FindNet(net_name)
    if net is None:
        raise KeyError(f"Net {net_name!r} not found in board")

    layer_id = board.GetLayerID(layer)
    if layer_id < 0:
        raise ValueError(f"Invalid layer name {layer!r}")

    tracks_added = 0
    if points_mm and len(points_mm) >= 2:
        for idx in range(len(points_mm) - 1):
            p0, p1 = points_mm[idx], points_mm[idx + 1]
            if (float(p0[0]), float(p0[1])) == (float(p1[0]), float(p1[1])):
                continue
            trk = pcbnew_mod.PCB_TRACK(board)
            trk.SetStart(pcbnew_mod.VECTOR2I(_mm(pcbnew_mod, p0[0]), _mm(pcbnew_mod, p0[1])))
            trk.SetEnd(pcbnew_mod.VECTOR2I(_mm(pcbnew_mod, p1[0]), _mm(pcbnew_mod, p1[1])))
            trk.SetWidth(_mm(pcbnew_mod, width_mm))
            trk.SetLayer(layer_id)
            trk.SetNet(net)
            trk.SetLocked(bool(locked))
            board.Add(trk)
            tracks_added += 1

    vias_added = 0
    if vias_mm:
        for vp in vias_mm:
            via = pcbnew_mod.PCB_VIA(board)
            via.SetPosition(pcbnew_mod.VECTOR2I(_mm(pcbnew_mod, vp[0]), _mm(pcbnew_mod, vp[1])))
            via.SetViaType(pcbnew_mod.VIATYPE_THROUGH)
            via.SetLayerPair(pcbnew_mod.F_Cu, pcbnew_mod.B_Cu)
            via.SetWidth(_mm(pcbnew_mod, via_diameter_mm))
            via.SetDrill(_mm(pcbnew_mod, via_drill_mm))
            via.SetNet(net)
            via.SetLocked(bool(locked))
            board.Add(via)
            vias_added += 1

    board.BuildConnectivity()
    _save_board(pcbnew_mod, board, pcb)
    return {
        "backend": "pcbnew_headless",
        "pcb": str(pcb),
        "net": net_name,
        "layer": layer,
        "tracks_added": tracks_added,
        "vias_added": vias_added,
        "unconnected_count": int(board.GetConnectivity().GetUnconnectedCount(False)),
    }


def clear_routes(
    pcb_path: Path | str,
    net_name: str | None = None,
    keep_locked: bool = True,
) -> dict[str, Any]:
    """Remove tracks and vias (optionally filtered by net_name, preserving locked routes)."""
    pcb = Path(pcb_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    pcbnew_mod, board = _load_board(pcb)

    tracks_removed = 0
    vias_removed = 0
    for item in list(board.GetTracks()):
        if net_name is not None and item.GetNetname() != net_name:
            continue
        if keep_locked and item.IsLocked():
            continue
        if isinstance(item, pcbnew_mod.PCB_VIA):
            vias_removed += 1
        else:
            tracks_removed += 1
        board.Remove(item)

    remaining_tracks = 0
    remaining_vias = 0
    for item in board.GetTracks():
        if isinstance(item, pcbnew_mod.PCB_VIA):
            remaining_vias += 1
        else:
            remaining_tracks += 1

    board.BuildConnectivity()
    _save_board(pcbnew_mod, board, pcb)
    return {
        "backend": "pcbnew_headless",
        "pcb": str(pcb),
        "net_filter": net_name,
        "keep_locked": keep_locked,
        "tracks_removed": tracks_removed,
        "vias_removed": vias_removed,
        "remaining_tracks": remaining_tracks,
        "remaining_vias": remaining_vias,
        "unconnected_count": int(board.GetConnectivity().GetUnconnectedCount(False)),
    }


def export_specctra_dsn(pcb_path: Path | str, dsn_path: Path | str) -> Path:
    """Export `.kicad_pcb` to Specctra DSN format for FreeRouting."""
    pcb = Path(pcb_path).resolve()
    dsn = Path(dsn_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    dsn.parent.mkdir(parents=True, exist_ok=True)
    pcbnew_mod, board = _load_board(pcb)
    ok = pcbnew_mod.ExportSpecctraDSN(board, str(dsn))
    if not ok or not dsn.is_file():
        raise RuntimeError(f"ExportSpecctraDSN failed for {pcb}")
    return dsn


def import_specctra_ses(
    pcb_path: Path | str,
    ses_path: Path | str,
    refill_zones: bool = True,
) -> dict[str, Any]:
    """Import routed Specctra SES session into `.kicad_pcb` and optionally refill zones."""
    pcb = Path(pcb_path).resolve()
    ses = Path(ses_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    if not ses.is_file():
        raise FileNotFoundError(f"SES file not found: {ses}")

    pcbnew_mod, board = _load_board(pcb)
    ok = pcbnew_mod.ImportSpecctraSES(board, str(ses))
    if not ok:
        raise RuntimeError(f"ImportSpecctraSES failed for {ses}")

    board.BuildConnectivity()
    if refill_zones and len(board.Zones()) > 0:
        pcbnew_mod.ZONE_FILLER(board).Fill(board.Zones())
        board.BuildConnectivity()

    tracks = 0
    vias = 0
    for item in board.GetTracks():
        if isinstance(item, pcbnew_mod.PCB_VIA):
            vias += 1
        else:
            tracks += 1

    _save_board(pcbnew_mod, board, pcb)
    return {
        "backend": "pcbnew_headless",
        "pcb": str(pcb),
        "track_count": tracks,
        "via_count": vias,
        "unconnected_count": int(board.GetConnectivity().GetUnconnectedCount(False)),
    }
