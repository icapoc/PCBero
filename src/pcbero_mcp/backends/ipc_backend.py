"""Live KiCad 10 IPC API backend powered by `kicad-python` (`kipy`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


class IPCUnavailableError(RuntimeError):
    """Raised when KiCad 10 GUI IPC is unavailable or does not match the target board."""


def _detect_ipc_sockets() -> list[str]:
    sockets: list[str] = []
    env_sock = os.environ.get("KICAD_API_SOCKET")
    if env_sock:
        sockets.append(env_sock)
    tmp_kicad = Path("/tmp/kicad")
    if tmp_kicad.is_dir():
        for p in sorted(tmp_kicad.glob("api*.sock")):
            uri = f"ipc://{p}"
            if uri not in sockets:
                sockets.append(uri)
    return sockets


def connect_live_board(pcb_path: Path | str | None = None) -> tuple[Any, Any]:
    """Connect to a live KiCad 10 GUI PCB document via IPC, or raise IPCUnavailableError."""
    try:
        from kipy import KiCad  # type: ignore
    except Exception as exc:
        raise IPCUnavailableError(f"kipy not available: {exc}") from exc

    sockets = _detect_ipc_sockets()
    if not sockets:
        raise IPCUnavailableError("No KiCad IPC socket detected in KICAD_API_SOCKET or /tmp/kicad")

    last_err: Exception | None = None
    for sock in sockets:
        try:
            client = KiCad(socket_path=sock)
            board = client.get_board()
            if pcb_path is not None:
                target = Path(pcb_path).resolve()
                doc_name = getattr(board.document, "board_filename", "") or ""
                doc_path = getattr(board.document, "project", None)
                if doc_name and Path(doc_name).name != target.name:
                    raise IPCUnavailableError(
                        f"Open KiCad board ({doc_name}) does not match target ({target.name})"
                    )
                _ = doc_path
            return client, board
        except IPCUnavailableError:
            raise
        except Exception as exc:
            last_err = exc
            continue

    raise IPCUnavailableError(f"Unable to connect to KiCad IPC socket: {last_err}")


def ipc_is_live_for(pcb_path: Path | str) -> bool:
    try:
        connect_live_board(pcb_path)
        return True
    except IPCUnavailableError:
        return False


def _to_mm(val_nm: int | float) -> float:
    from kipy.util.units import to_mm  # type: ignore

    return round(float(to_mm(int(val_nm))), 4)


def ipc_inspect_board(pcb_path: Path | str) -> dict[str, Any]:
    """Inspect an open PCB in KiCad GUI via IPC."""
    from kipy.board_types import BoardLayer  # type: ignore

    _, board = connect_live_board(pcb_path)
    footprints_raw = board.get_footprints()
    tracks_raw = board.get_tracks()
    vias_raw = board.get_vias()
    zones_raw = board.get_zones()
    shapes_raw = board.get_shapes()

    edge_shapes = [s for s in shapes_raw if s.layer == BoardLayer.BL_Edge_Cuts]
    outline_bbox = None
    if edge_shapes:
        boxes = board.get_item_bounding_box(edge_shapes)
        valid = [b for b in (boxes if isinstance(boxes, list) else [boxes]) if b is not None]
        if valid:
            min_x = min(b.pos.x for b in valid)
            min_y = min(b.pos.y for b in valid)
            max_x = max(b.pos.x + b.size.x for b in valid)
            max_y = max(b.pos.y + b.size.y for b in valid)
            outline_bbox = {
                "origin_x": _to_mm(min_x),
                "origin_y": _to_mm(min_y),
                "width_mm": _to_mm(max_x - min_x),
                "height_mm": _to_mm(max_y - min_y),
            }

    footprints = []
    net_counts: dict[str, int] = {}
    for fp in footprints_raw:
        pads_out = []
        defn = getattr(fp, "definition", None)
        for pad in (defn.pads if defn else []):
            net_name = pad.net.name if getattr(pad, "net", None) else ""
            if net_name:
                net_counts[net_name] = net_counts.get(net_name, 0) + 1
            pads_out.append(
                {
                    "number": pad.number,
                    "net": net_name,
                    "x": _to_mm(pad.position.x),
                    "y": _to_mm(pad.position.y),
                }
            )
        ref = fp.reference_field.text.value if getattr(fp, "reference_field", None) else ""
        val = fp.value_field.text.value if getattr(fp, "value_field", None) else ""
        fpid_obj = getattr(defn, "id", None) if defn else None
        fp_id = f"{fpid_obj.library}:{fpid_obj.name}" if fpid_obj and getattr(fpid_obj, "library", "") else ""
        side = "B.Cu" if fp.layer == BoardLayer.BL_B_Cu else "F.Cu"
        footprints.append(
            {
                "reference": ref,
                "value": val,
                "fp_id": fp_id,
                "path": str(getattr(fp, "sheet_path", "")),
                "x": _to_mm(fp.position.x),
                "y": _to_mm(fp.position.y),
                "angle": round(float(fp.orientation.degrees), 4),
                "side": side,
                "pads": pads_out,
            }
        )

    zones = []
    for z in zones_raw:
        layers = [board.get_layer_name(ly) for ly in getattr(z, "layers", [])]
        zones.append(
            {
                "net": z.net.name if getattr(z, "net", None) else "",
                "layer": layers[0] if layers else "",
                "priority": int(getattr(z, "priority", 0)),
                "filled": bool(getattr(z, "filled", False)),
            }
        )

    return {
        "backend": "ipc_live",
        "pcb": str(Path(pcb_path).resolve()),
        "outline_bbox_mm": outline_bbox,
        "copper_layers": int(board.get_copper_layer_count()),
        "footprint_count": len(footprints),
        "footprints": footprints,
        "nets": net_counts,
        "track_count": len(tracks_raw),
        "via_count": len(vias_raw),
        "zone_count": len(zones),
        "zones": zones,
    }


def ipc_place_footprint(
    pcb_path: Path | str,
    reference: str,
    x_mm: float,
    y_mm: float,
    angle_deg: float | None = None,
    side: str | None = None,
) -> dict[str, Any]:
    """Move, rotate, or flip a footprint in the live KiCad GUI session inside an undo commit."""
    from kipy.board_types import BoardLayer  # type: ignore
    from kipy.geometry import Angle, Vector2  # type: ignore

    _, board = connect_live_board(pcb_path)
    fps = board.get_footprints()
    target = next(
        (
            fp
            for fp in fps
            if getattr(fp, "reference_field", None) and fp.reference_field.text.value == reference
        ),
        None,
    )
    if target is None:
        raise KeyError(f"Footprint {reference!r} not found in live KiCad board")

    commit = board.begin_commit()
    try:
        target.position = Vector2.from_xy_mm(float(x_mm), float(y_mm))
        if angle_deg is not None:
            target.orientation = Angle.from_degrees(float(angle_deg))
        board.update_items([target])

        if side is not None:
            if side not in ("F.Cu", "B.Cu"):
                raise ValueError(f"side must be 'F.Cu' or 'B.Cu', got {side!r}")
            want_layer = BoardLayer.BL_B_Cu if side == "B.Cu" else BoardLayer.BL_F_Cu
            if target.layer != want_layer:
                board.flip_items([target])

        board.push_commit(commit, f"pcbero-mcp: place {reference}")
        board.save()
    except Exception:
        board.drop_commit(commit)
        raise

    return {
        "backend": "ipc_live",
        "footprint": {
            "reference": reference,
            "x": float(x_mm),
            "y": float(y_mm),
            "angle": float(angle_deg) if angle_deg is not None else round(float(target.orientation.degrees), 4),
            "side": side if side is not None else ("B.Cu" if target.layer == BoardLayer.BL_B_Cu else "F.Cu"),
        },
    }


def ipc_add_zone(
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
    """Create and optionally refill a copper zone in the live KiCad GUI session."""
    from kipy.board_types import BoardLayer, Zone  # type: ignore
    from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode  # type: ignore
    from kipy.util.units import from_mm  # type: ignore

    _, board = connect_live_board(pcb_path)
    nets = board.get_nets()
    net = next((n for n in nets if n.name == net_name), None)
    if net is None:
        raise KeyError(f"Net {net_name!r} not found in live KiCad board")

    layer_id = board.get_layer_by_name(layer)

    if points_mm is None:
        edge_shapes = [s for s in board.get_shapes() if s.layer == BoardLayer.BL_Edge_Cuts]
        if not edge_shapes:
            raise ValueError("Define Edge.Cuts first or pass explicit points_mm")
        boxes = board.get_item_bounding_box(edge_shapes)
        valid = [b for b in (boxes if isinstance(boxes, list) else [boxes]) if b is not None]
        if not valid:
            raise ValueError("Empty Edge.Cuts bounding box")
        x0 = _to_mm(min(b.pos.x for b in valid)) + inset_mm
        y0 = _to_mm(min(b.pos.y for b in valid)) + inset_mm
        x1 = _to_mm(max(b.pos.x + b.size.x for b in valid)) - inset_mm
        y1 = _to_mm(max(b.pos.y + b.size.y for b in valid)) - inset_mm
        poly_pts = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    else:
        poly_pts = points_mm

    poly = PolygonWithHoles()
    line = PolyLine()
    line.closed = True
    for pt in poly_pts:
        line.append(PolyLineNode.from_xy(from_mm(float(pt[0])), from_mm(float(pt[1]))))
    poly.outline = line

    zone = Zone()
    zone.net = net
    zone.layers = [layer_id]
    zone.clearance = from_mm(float(clearance_mm))
    zone.min_thickness = from_mm(float(min_thickness_mm))
    zone.priority = int(priority)
    zone.outline = poly

    commit = board.begin_commit()
    try:
        board.create_items([zone])
        board.push_commit(commit, f"pcbero-mcp: add {net_name} zone on {layer}")
    except Exception:
        board.drop_commit(commit)
        raise

    if refill:
        board.refill_zones()
    board.save()

    return {
        "backend": "ipc_live",
        "pcb": str(Path(pcb_path).resolve()),
        "net": net_name,
        "layer": layer,
        "priority": int(priority),
        "refilled": bool(refill),
        "zone_count": len(board.get_zones()),
    }


def ipc_route_track_and_via(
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
    """Create tracks and/or through vias in the live KiCad GUI session inside an undo commit."""
    from kipy.board_types import Track, Via, ViaType  # type: ignore
    from kipy.geometry import Vector2  # type: ignore
    from kipy.util.units import from_mm  # type: ignore

    if (not points_mm or len(points_mm) < 2) and not vias_mm:
        raise ValueError("Provide `points_mm` (at least 2 points) and/or `vias_mm`")

    _, board = connect_live_board(pcb_path)
    net = next((n for n in board.get_nets() if n.name == net_name), None)
    if net is None:
        raise KeyError(f"Net {net_name!r} not found in live KiCad board")

    layer_id = board.get_layer_by_name(layer)
    items: list[Any] = []
    tracks_added = 0
    vias_added = 0

    if points_mm and len(points_mm) >= 2:
        width_nm = from_mm(float(width_mm))
        for idx in range(len(points_mm) - 1):
            p0, p1 = points_mm[idx], points_mm[idx + 1]
            if (float(p0[0]), float(p0[1])) == (float(p1[0]), float(p1[1])):
                continue
            trk = Track()
            trk.start = Vector2.from_xy_mm(float(p0[0]), float(p0[1]))
            trk.end = Vector2.from_xy_mm(float(p1[0]), float(p1[1]))
            trk.width = width_nm
            trk.layer = layer_id
            trk.net = net
            trk.locked = bool(locked)
            items.append(trk)
            tracks_added += 1

    if vias_mm:
        diam_nm = from_mm(float(via_diameter_mm))
        drill_nm = from_mm(float(via_drill_mm))
        for vp in vias_mm:
            via = Via()
            via.position = Vector2.from_xy_mm(float(vp[0]), float(vp[1]))
            via.type = ViaType.VT_THROUGH
            via.diameter = diam_nm
            via.drill_diameter = drill_nm
            via.net = net
            via.locked = bool(locked)
            items.append(via)
            vias_added += 1

    if items:
        commit = board.begin_commit()
        try:
            board.create_items(items)
            board.push_commit(commit, f"pcbero-mcp: route {net_name}")
            board.save()
        except Exception:
            board.drop_commit(commit)
            raise

    return {
        "backend": "ipc_live",
        "pcb": str(Path(pcb_path).resolve()),
        "net": net_name,
        "layer": layer,
        "tracks_added": tracks_added,
        "vias_added": vias_added,
    }
