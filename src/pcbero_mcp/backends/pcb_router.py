"""Hybrid PCB router: uses live KiCad IPC when available, falling back to headless `pcbnew`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import cli_runner, ipc_backend, pcbnew_backend


def pcb_sync_from_schematic(
    sch_path: Path | str,
    pcb_path: Path | str,
    start_x: float = 110.0,
    start_y: float = 110.0,
    spacing_x: float = 12.0,
    spacing_y: float = 10.0,
    cols: int = 5,
    remove_orphans: bool = False,
) -> dict[str, Any]:
    res = pcbnew_backend.sync_from_schematic(
        sch_path=sch_path,
        pcb_path=pcb_path,
        start_x=start_x,
        start_y=start_y,
        spacing_x=spacing_x,
        spacing_y=spacing_y,
        cols=cols,
        remove_orphans=remove_orphans,
    )
    if ipc_backend.ipc_is_live_for(pcb_path):
        res["gui_notice"] = (
            "Board is open in KiCad GUI; use File -> Revert in PCB Editor to reload synced netlist/footprints."
        )
    return res


def pcb_set_board_setup(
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
    res = pcbnew_backend.set_board_setup(
        pcb_path=pcb_path,
        width_mm=width_mm,
        height_mm=height_mm,
        origin_x=origin_x,
        origin_y=origin_y,
        copper_layers=copper_layers,
        min_track_width_mm=min_track_width_mm,
        min_clearance_mm=min_clearance_mm,
        min_via_size_mm=min_via_size_mm,
        min_via_drill_mm=min_via_drill_mm,
        copper_edge_clearance_mm=copper_edge_clearance_mm,
        replace_outline=replace_outline,
    )
    if ipc_backend.ipc_is_live_for(pcb_path):
        res["gui_notice"] = (
            "Board setup updated on disk; revert/reload in PCB Editor if open."
        )
    return res


def pcb_inspect(pcb_path: Path | str, prefer_live: bool = True) -> dict[str, Any]:
    if prefer_live:
        try:
            return ipc_backend.ipc_inspect_board(pcb_path)
        except ipc_backend.IPCUnavailableError:
            pass
    return pcbnew_backend.inspect_board(pcb_path)


def pcb_place_footprint(
    pcb_path: Path | str,
    reference: str,
    x_mm: float,
    y_mm: float,
    angle_deg: float | None = None,
    side: str | None = None,
    prefer_live: bool = True,
) -> dict[str, Any]:
    if prefer_live:
        try:
            return ipc_backend.ipc_place_footprint(
                pcb_path=pcb_path,
                reference=reference,
                x_mm=x_mm,
                y_mm=y_mm,
                angle_deg=angle_deg,
                side=side,
            )
        except ipc_backend.IPCUnavailableError:
            pass
    return pcbnew_backend.place_footprint(
        pcb_path=pcb_path,
        reference=reference,
        x_mm=x_mm,
        y_mm=y_mm,
        angle_deg=angle_deg,
        side=side,
    )


def pcb_add_zone(
    pcb_path: Path | str,
    net_name: str,
    layer: str = "B.Cu",
    points_mm: list[list[float]] | None = None,
    inset_mm: float = 0.3,
    clearance_mm: float = 0.25,
    min_thickness_mm: float = 0.2,
    priority: int = 0,
    refill: bool = True,
    prefer_live: bool = True,
) -> dict[str, Any]:
    if prefer_live:
        try:
            return ipc_backend.ipc_add_zone(
                pcb_path=pcb_path,
                net_name=net_name,
                layer=layer,
                points_mm=points_mm,
                inset_mm=inset_mm,
                clearance_mm=clearance_mm,
                min_thickness_mm=min_thickness_mm,
                priority=priority,
                refill=refill,
            )
        except ipc_backend.IPCUnavailableError:
            pass
    return pcbnew_backend.add_zone(
        pcb_path=pcb_path,
        net_name=net_name,
        layer=layer,
        points_mm=points_mm,
        inset_mm=inset_mm,
        clearance_mm=clearance_mm,
        min_thickness_mm=min_thickness_mm,
        priority=priority,
        refill=refill,
    )


def pcb_run_drc(
    pcb_path: Path | str,
    schematic_parity: bool = True,
    refill_zones: bool = False,
    save_board: bool = False,
) -> dict[str, Any]:
    return cli_runner.run_pcb_drc(
        pcb_path=Path(pcb_path),
        schematic_parity=schematic_parity,
        refill_zones=refill_zones,
        save_board=save_board,
    )


def pcb_route_track_and_via(
    pcb_path: Path | str,
    net_name: str,
    points_mm: list[list[float]] | None = None,
    layer: str = "F.Cu",
    width_mm: float = 0.25,
    vias_mm: list[list[float]] | None = None,
    via_diameter_mm: float = 0.6,
    via_drill_mm: float = 0.3,
    locked: bool = False,
    prefer_live: bool = True,
) -> dict[str, Any]:
    if prefer_live:
        try:
            return ipc_backend.ipc_route_track_and_via(
                pcb_path=pcb_path,
                net_name=net_name,
                points_mm=points_mm,
                layer=layer,
                width_mm=width_mm,
                vias_mm=vias_mm,
                via_diameter_mm=via_diameter_mm,
                via_drill_mm=via_drill_mm,
                locked=locked,
            )
        except ipc_backend.IPCUnavailableError:
            pass
    return pcbnew_backend.route_track_and_via(
        pcb_path=pcb_path,
        net_name=net_name,
        points_mm=points_mm,
        layer=layer,
        width_mm=width_mm,
        vias_mm=vias_mm,
        via_diameter_mm=via_diameter_mm,
        via_drill_mm=via_drill_mm,
        locked=locked,
    )


def pcb_clear_routes(
    pcb_path: Path | str,
    net_name: str | None = None,
    keep_locked: bool = True,
) -> dict[str, Any]:
    res = pcbnew_backend.clear_routes(
        pcb_path=pcb_path,
        net_name=net_name,
        keep_locked=keep_locked,
    )
    if ipc_backend.ipc_is_live_for(pcb_path):
        res["gui_notice"] = "Routes cleared on disk; use File -> Revert in PCB Editor if open."
    return res
