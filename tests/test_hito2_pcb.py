"""Unit and End-to-End tests for Hito 2 (Schematic->PCB sync, hybrid router, placement, zones, DRC)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pcbero_mcp.backends import ipc_backend, pcb_router
from pcbero_mcp.backends.cli_runner import run_sch_erc
from pcbero_mcp.schematic.editor import (
    add_power_symbol,
    add_symbol,
    connect_pins,
    create_project,
)
from pcbero_mcp.server import mcp


def _build_led_blink_schematic(tmp_path: Path) -> tuple[Path, Path]:
    proj = create_project(tmp_path, "led_blink")
    sch_path = Path(proj["kicad_sch"])
    pcb_path = Path(proj["kicad_pcb"])

    add_symbol(
        sch_path,
        lib_id="Device:R",
        x=101.6,
        y=101.6,
        reference="R1",
        value="330",
        footprint="Resistor_SMD:R_0603_1608Metric",
        angle=90,
    )
    add_symbol(
        sch_path,
        lib_id="Device:LED",
        x=121.92,
        y=101.6,
        reference="D1",
        value="Red",
        footprint="LED_SMD:LED_0603_1608Metric",
        angle=180,
    )
    connect_pins(
        sch_path,
        from_ref="R1",
        from_pin="2",
        to_ref="D1",
        to_pin="2",
        style="orthogonal",
        label="LED_A",
    )
    add_power_symbol(sch_path, "+5V", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "GND", ref="D1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="D1", pin="1", stub_length=2.54)

    erc = run_sch_erc(sch_path, severity_all=True)
    assert erc["ok"] is True
    return sch_path, pcb_path


def test_e2e_schematic_to_pcb_sync_placement_zone_and_drc(tmp_path: Path) -> None:
    sch_path, pcb_path = _build_led_blink_schematic(tmp_path)

    # 1. Initial Schematic -> PCB sync
    sync1 = pcb_router.pcb_sync_from_schematic(sch_path, pcb_path)
    assert sync1["backend"] == "pcbnew_headless"
    assert set(sync1["added"]) == {"R1", "D1"}
    assert sync1["footprint_count"] == 2
    assert sync1["net_count"] >= 3

    # 2. Board outline + design rules
    setup = pcb_router.pcb_set_board_setup(
        pcb_path,
        width_mm=30.0,
        height_mm=20.0,
        origin_x=100.0,
        origin_y=100.0,
        copper_layers=2,
        min_track_width_mm=0.2,
        min_clearance_mm=0.2,
        min_via_size_mm=0.6,
        min_via_drill_mm=0.3,
        copper_edge_clearance_mm=0.3,
    )
    assert setup["outline_bbox_mm"] == {
        "origin_x": 100.0,
        "origin_y": 100.0,
        "width_mm": 30.0,
        "height_mm": 20.0,
    }
    assert setup["design_rules_mm"]["copper_layers"] == 2
    assert setup["design_rules_mm"]["min_track_width"] == 0.2

    # 3. Placement
    p_r1 = pcb_router.pcb_place_footprint(pcb_path, "R1", 110.0, 110.0, angle_deg=0.0)
    assert p_r1["footprint"]["x"] == 110.0
    assert p_r1["footprint"]["y"] == 110.0
    assert p_r1["footprint"]["angle"] == 0.0

    p_d1 = pcb_router.pcb_place_footprint(pcb_path, "D1", 120.0, 110.0, angle_deg=180.0)
    assert p_d1["footprint"]["x"] == 120.0
    assert p_d1["footprint"]["y"] == 110.0

    # 4. Idempotent re-sync must preserve positions
    sync2 = pcb_router.pcb_sync_from_schematic(sch_path, pcb_path)
    assert sync2["added"] == []
    assert set(sync2["updated"]) == {"R1", "D1"}

    insp_after_resync = pcb_router.pcb_inspect(pcb_path, prefer_live=False)
    fps_by_ref = {f["reference"]: f for f in insp_after_resync["footprints"]}
    assert fps_by_ref["R1"]["x"] == 110.0 and fps_by_ref["R1"]["y"] == 110.0
    assert fps_by_ref["D1"]["x"] == 120.0 and fps_by_ref["D1"]["y"] == 110.0

    # 5. Flip to B.Cu and back to F.Cu
    flipped = pcb_router.pcb_place_footprint(pcb_path, "R1", 110.0, 110.0, side="B.Cu")
    assert flipped["footprint"]["side"] == "B.Cu"
    unflipped = pcb_router.pcb_place_footprint(pcb_path, "R1", 110.0, 110.0, side="F.Cu")
    assert unflipped["footprint"]["side"] == "F.Cu"

    # 6. Copper zone on B.Cu for GND
    zone = pcb_router.pcb_add_zone(
        pcb_path,
        net_name="GND",
        layer="B.Cu",
        inset_mm=0.5,
        clearance_mm=0.25,
        min_thickness_mm=0.2,
        refill=True,
    )
    assert zone["zone_count"] == 1
    assert zone["filled_area_mm2"] > 0.0

    # 7. Inspect board pads & nets
    insp = pcb_router.pcb_inspect(pcb_path, prefer_live=False)
    assert insp["zone_count"] == 1
    assert insp["unconnected_count"] >= 1
    fps = {f["reference"]: f for f in insp["footprints"]}
    r1_pads = {p["number"]: p["net"] for p in fps["R1"]["pads"]}
    d1_pads = {p["number"]: p["net"] for p in fps["D1"]["pads"]}
    assert r1_pads == {"1": "+5V", "2": "/LED_A"}
    assert d1_pads == {"1": "GND", "2": "/LED_A"}

    # 8. Real KiCad 10 DRC with schematic parity + zone refill
    drc = pcb_router.pcb_run_drc(
        pcb_path,
        schematic_parity=True,
        refill_zones=True,
        save_board=True,
    )
    assert drc["schematic_parity_count"] == 0, f"Parity issues: {drc['schematic_parity']}"
    assert drc["error_count"] == 0, f"DRC errors: {drc['violations']}"


def test_hybrid_router_prefers_live_ipc_and_falls_back(monkeypatch, tmp_path: Path) -> None:
    sch_path, pcb_path = _build_led_blink_schematic(tmp_path)
    pcb_router.pcb_sync_from_schematic(sch_path, pcb_path)

    # Simulate live IPC session
    monkeypatch.setattr(
        ipc_backend,
        "ipc_inspect_board",
        lambda p: {"backend": "ipc_live", "pcb": str(p), "footprint_count": 2},
    )
    monkeypatch.setattr(
        ipc_backend,
        "ipc_place_footprint",
        lambda pcb_path, reference, x_mm, y_mm, angle_deg=None, side=None: {
            "backend": "ipc_live",
            "footprint": {"reference": reference, "x": x_mm, "y": y_mm},
        },
    )

    live_insp = pcb_router.pcb_inspect(pcb_path, prefer_live=True)
    assert live_insp["backend"] == "ipc_live"

    live_place = pcb_router.pcb_place_footprint(pcb_path, "R1", 112.0, 112.0, prefer_live=True)
    assert live_place["backend"] == "ipc_live"

    # Simulate IPC unavailable -> transparent fallback to pcbnew_headless
    def _raise_unavail(*_args, **_kwargs):
        raise ipc_backend.IPCUnavailableError("No KiCad GUI socket")

    monkeypatch.setattr(ipc_backend, "ipc_inspect_board", _raise_unavail)
    monkeypatch.setattr(ipc_backend, "ipc_place_footprint", _raise_unavail)

    fb_insp = pcb_router.pcb_inspect(pcb_path, prefer_live=True)
    assert fb_insp["backend"] == "pcbnew_headless"

    fb_place = pcb_router.pcb_place_footprint(pcb_path, "R1", 112.0, 112.0, prefer_live=True)
    assert fb_place["backend"] == "pcbnew_headless"
    assert fb_place["footprint"]["x"] == 112.0


def test_mcp_server_registers_all_20_tools() -> None:
    expected_tools = {
        # Hito 1 (14)
        "kicad_status",
        "project_create",
        "lib_search_symbols",
        "lib_get_symbol_pins",
        "lib_search_footprints",
        "sch_inspect",
        "sch_add_symbol",
        "sch_connect_pins",
        "sch_add_label",
        "sch_add_power_symbol",
        "sch_add_no_connect",
        "sch_update_or_remove_symbol",
        "sch_run_erc",
        "sch_export_netlist",
        # Hito 2 (6)
        "pcb_sync_from_schematic",
        "pcb_inspect",
        "pcb_set_board_setup",
        "pcb_place_footprint",
        "pcb_add_zone",
        "pcb_run_drc",
    }

    async def _list_names() -> set[str]:
        tools = await mcp.list_tools()
        return {t.name for t in tools}

    registered = asyncio.run(_list_names())
    assert expected_tools.issubset(registered), f"Missing: {expected_tools - registered}"
    assert len(registered) >= 20
