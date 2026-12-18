"""FastMCP server for KiCad 10 schematic design and PCB layout/routing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from fastmcp import FastMCP
except ImportError:  # pragma: no cover
    from mcp.server.fastmcp import FastMCP  # type: ignore

from .backends.cli_runner import export_sch_netlist, run_sch_erc
from .backends.pcb_router import (
    pcb_add_zone as _pcb_add_zone,
    pcb_clear_routes as _pcb_clear_routes,
    pcb_inspect as _pcb_inspect,
    pcb_place_footprint as _pcb_place_footprint,
    pcb_route_track_and_via as _pcb_route_track_and_via,
    pcb_run_drc as _pcb_run_drc,
    pcb_set_board_setup as _pcb_set_board_setup,
    pcb_sync_from_schematic as _pcb_sync_from_schematic,
)
from .backends.status import get_kicad_status
from .routing.freerouting import autoroute_board as _autoroute_board
from .schematic.editor import (
    add_label,
    add_no_connect,
    add_power_symbol,
    add_symbol,
    connect_pins,
    create_project,
    inspect_schematic,
    update_or_remove_symbol,
)
from .schematic.library import get_symbol_info, search_footprints, search_symbols

mcp = FastMCP("pcbero-mcp")


@mcp.tool
def kicad_status() -> dict[str, Any]:
    """Detect KiCad CLI, pcbnew Python bindings, live IPC sockets, and local libraries."""
    return get_kicad_status()


@mcp.tool
def project_create(project_dir: str, name: str, paper: str = "A4") -> dict[str, Any]:
    """Create a new KiCad 10 project (.kicad_pro, .kicad_sch, .kicad_pcb)."""
    return create_project(Path(project_dir), name=name, paper=paper)


@mcp.tool
def lib_search_symbols(
    query: str, library: str | None = None, limit: int = 25
) -> list[dict[str, str]]:
    """Search local KiCad symbol libraries (.kicad_sym) by name, description, or keywords."""
    return search_symbols(query=query, library=library, limit=limit)


@mcp.tool
def lib_get_symbol_pins(lib_id: str) -> dict[str, Any]:
    """Get symbol metadata and exact pin list (number, name, type, coordinates) for `Lib:Symbol`."""
    return get_symbol_info(lib_id)


@mcp.tool
def lib_search_footprints(
    query: str, library: str | None = None, limit: int = 25
) -> list[dict[str, Any]]:
    """Search local KiCad footprint libraries (.pretty) by name, description, or tags."""
    return search_footprints(query=query, library=library, limit=limit)


@mcp.tool
def sch_inspect(sch_path: str) -> dict[str, Any]:
    """Inspect a .kicad_sch file: symbols, exact pin sheet coordinates, wires, labels, and flags."""
    return inspect_schematic(sch_path)


@mcp.tool
def sch_add_symbol(
    sch_path: str,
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
    """Add a symbol instance to a KiCad 10 schematic, embedding its definition and returning pin coordinates."""
    return add_symbol(
        sch_path=sch_path,
        lib_id=lib_id,
        x=x,
        y=y,
        reference=reference,
        value=value,
        footprint=footprint,
        angle=angle,
        mirror=mirror,
        unit=unit,
        project_name=project_name,
        snap_grid=snap_grid,
    )


@mcp.tool
def sch_connect_pins(
    sch_path: str,
    from_ref: str,
    from_pin: str,
    to_ref: str,
    to_pin: str,
    style: str = "orthogonal",
    label: str | None = None,
    stub_length: float = 2.54,
) -> dict[str, Any]:
    """Connect two component pins with orthogonal/direct wires or net labels (`style='label'`)."""
    return connect_pins(
        sch_path=sch_path,
        from_ref=from_ref,
        from_pin=from_pin,
        to_ref=to_ref,
        to_pin=to_pin,
        style=style,
        label=label,
        stub_length=stub_length,
    )


@mcp.tool
def sch_add_label(
    sch_path: str,
    name: str,
    ref: str,
    pin: str,
    is_global: bool = False,
    stub_length: float = 2.54,
) -> dict[str, Any]:
    """Attach a local or global net label to a pin via an outgoing wire stub."""
    return add_label(
        sch_path=sch_path,
        name=name,
        ref=ref,
        pin=pin,
        is_global=is_global,
        stub_length=stub_length,
    )


@mcp.tool
def sch_add_power_symbol(
    sch_path: str,
    power_name: str,
    ref: str,
    pin: str,
    stub_length: float = 2.54,
    angle: float = 0.0,
) -> dict[str, Any]:
    """Attach a power symbol from `power:*` (e.g. GND, +5V, +3V3, PWR_FLAG) to a component pin."""
    return add_power_symbol(
        sch_path=sch_path,
        power_name=power_name,
        ref=ref,
        pin=pin,
        stub_length=stub_length,
        angle=angle,
    )


@mcp.tool
def sch_add_no_connect(sch_path: str, ref: str, pin: str) -> dict[str, Any]:
    """Place a no-connect (`X`) marker on an unused pin to satisfy ERC."""
    return add_no_connect(sch_path=sch_path, ref=ref, pin=pin)


@mcp.tool
def sch_update_or_remove_symbol(
    sch_path: str,
    reference: str,
    action: str = "update",
    value: str | None = None,
    footprint: str | None = None,
    x: float | None = None,
    y: float | None = None,
    angle: float | None = None,
) -> dict[str, Any]:
    """Update a symbol's value/footprint/position or remove it (`action='remove'`)."""
    return update_or_remove_symbol(
        sch_path=sch_path,
        reference=reference,
        action=action,
        value=value,
        footprint=footprint,
        x=x,
        y=y,
        angle=angle,
    )


@mcp.tool
def sch_run_erc(sch_path: str, severity_all: bool = True) -> dict[str, Any]:
    """Run KiCad ERC (`kicad-cli sch erc --format json`) and return structured violations."""
    return run_sch_erc(Path(sch_path), severity_all=severity_all)


@mcp.tool
def sch_export_netlist(sch_path: str, output_path: str | None = None) -> dict[str, Any]:
    """Export schematic netlist via `kicad-cli` and parse components and nets."""
    out = Path(output_path) if output_path else None
    return export_sch_netlist(Path(sch_path), output_path=out)


@mcp.tool
def pcb_sync_from_schematic(
    sch_path: str,
    pcb_path: str,
    start_x: float = 110.0,
    start_y: float = 110.0,
    spacing_x: float = 12.0,
    spacing_y: float = 10.0,
    cols: int = 5,
    remove_orphans: bool = False,
) -> dict[str, Any]:
    """Sync footprints and nets from schematic to `.kicad_pcb`, preserving existing placement."""
    return _pcb_sync_from_schematic(
        sch_path=sch_path,
        pcb_path=pcb_path,
        start_x=start_x,
        start_y=start_y,
        spacing_x=spacing_x,
        spacing_y=spacing_y,
        cols=cols,
        remove_orphans=remove_orphans,
    )


@mcp.tool
def pcb_inspect(pcb_path: str, prefer_live: bool = True) -> dict[str, Any]:
    """Inspect PCB outline, rules, footprints, pads, nets, tracks, vias, and copper zones."""
    return _pcb_inspect(pcb_path=pcb_path, prefer_live=prefer_live)


@mcp.tool
def pcb_set_board_setup(
    pcb_path: str,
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
    """Configure PCB `Edge.Cuts` rectangular outline, copper layers, and design rules."""
    return _pcb_set_board_setup(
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


@mcp.tool
def pcb_place_footprint(
    pcb_path: str,
    reference: str,
    x_mm: float,
    y_mm: float,
    angle_deg: float | None = None,
    side: str | None = None,
    prefer_live: bool = True,
) -> dict[str, Any]:
    """Move, rotate, or flip (`F.Cu` / `B.Cu`) a footprint on the PCB (live IPC if open)."""
    return _pcb_place_footprint(
        pcb_path=pcb_path,
        reference=reference,
        x_mm=x_mm,
        y_mm=y_mm,
        angle_deg=angle_deg,
        side=side,
        prefer_live=prefer_live,
    )


@mcp.tool
def pcb_add_zone(
    pcb_path: str,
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
    """Add a copper pour zone on `layer` for `net_name` and optionally refill zones."""
    return _pcb_add_zone(
        pcb_path=pcb_path,
        net_name=net_name,
        layer=layer,
        points_mm=points_mm,
        inset_mm=inset_mm,
        clearance_mm=clearance_mm,
        min_thickness_mm=min_thickness_mm,
        priority=priority,
        refill=refill,
        prefer_live=prefer_live,
    )


@mcp.tool
def pcb_run_drc(
    pcb_path: str,
    schematic_parity: bool = True,
    refill_zones: bool = False,
    save_board: bool = False,
) -> dict[str, Any]:
    """Run KiCad DRC (`kicad-cli pcb drc --format json`) with optional schematic parity & zone refill."""
    return _pcb_run_drc(
        pcb_path=pcb_path,
        schematic_parity=schematic_parity,
        refill_zones=refill_zones,
        save_board=save_board,
    )


@mcp.tool
def pcb_route_track_and_via(
    pcb_path: str,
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
    """Route manual track segments and/or through vias for `net_name` (live IPC if open)."""
    return _pcb_route_track_and_via(
        pcb_path=pcb_path,
        net_name=net_name,
        points_mm=points_mm,
        layer=layer,
        width_mm=width_mm,
        vias_mm=vias_mm,
        via_diameter_mm=via_diameter_mm,
        via_drill_mm=via_drill_mm,
        locked=locked,
        prefer_live=prefer_live,
    )


@mcp.tool
def pcb_clear_routes(
    pcb_path: str,
    net_name: str | None = None,
    keep_locked: bool = True,
) -> dict[str, Any]:
    """Remove tracks and vias (optionally filtered by `net_name`, keeping locked routes by default)."""
    return _pcb_clear_routes(
        pcb_path=pcb_path,
        net_name=net_name,
        keep_locked=keep_locked,
    )


@mcp.tool
def pcb_autoroute(
    pcb_path: str,
    jar_path: str | None = None,
    max_passes: int = 20,
    ignore_nets: list[str] | None = None,
    threads: int | None = None,
    clear_unlocked_first: bool = False,
    refill_zones: bool = True,
    run_drc: bool = True,
    timeout_s: int = 180,
) -> dict[str, Any]:
    """Run headless FreeRouting (DSN -> FreeRouting JAR -> SES) and optionally refill zones + run DRC."""
    return _autoroute_board(
        pcb_path=pcb_path,
        jar_path=jar_path,
        max_passes=max_passes,
        ignore_nets=ignore_nets,
        threads=threads,
        clear_unlocked_first=clear_unlocked_first,
        refill_zones=refill_zones,
        run_drc=run_drc,
        timeout_s=timeout_s,
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
