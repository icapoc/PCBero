"""End-to-End tests for Hito 3 (Manual routing, clear_routes, FreeRouting autorouting, DRC)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pcbero_mcp.backends import pcb_router
from pcbero_mcp.backends.cli_runner import run_sch_erc
from pcbero_mcp.backends.status import get_kicad_status
from pcbero_mcp.routing.freerouting import autoroute_board
from pcbero_mcp.schematic.editor import (
    add_power_symbol,
    add_symbol,
    connect_pins,
    create_project,
)
from pcbero_mcp.server import mcp


def test_e2e_manual_routing_and_clean_drc(tmp_path: Path) -> None:
    proj = create_project(tmp_path, "manual_led")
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
    connect_pins(sch_path, "R1", "2", "D1", "2", style="orthogonal", label="LED_A")
    add_power_symbol(sch_path, "+5V", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "GND", ref="D1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="D1", pin="1", stub_length=2.54)

    assert run_sch_erc(sch_path, severity_all=True)["ok"] is True

    pcb_router.pcb_sync_from_schematic(sch_path, pcb_path)
    pcb_router.pcb_set_board_setup(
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
    pcb_router.pcb_place_footprint(pcb_path, "R1", 110.0, 110.0, angle_deg=0.0)
    pcb_router.pcb_place_footprint(pcb_path, "D1", 120.0, 110.0, angle_deg=180.0)
    pcb_router.pcb_add_zone(
        pcb_path,
        net_name="GND",
        layer="B.Cu",
        inset_mm=0.5,
        clearance_mm=0.25,
        min_thickness_mm=0.2,
        refill=True,
    )

    insp = pcb_router.pcb_inspect(pcb_path, prefer_live=False)
    fps = {f["reference"]: f for f in insp["footprints"]}
    r1_pads = {p["number"]: p for p in fps["R1"]["pads"]}
    d1_pads = {p["number"]: p for p in fps["D1"]["pads"]}

    # Route /LED_A manually (locked) on F.Cu between R1:2 and D1:2
    trk_led = pcb_router.pcb_route_track_and_via(
        pcb_path,
        net_name="/LED_A",
        points_mm=[
            [r1_pads["2"]["x"], r1_pads["2"]["y"]],
            [d1_pads["2"]["x"], d1_pads["2"]["y"]],
        ],
        layer="F.Cu",
        width_mm=0.25,
        locked=True,
        prefer_live=False,
    )
    assert trk_led["tracks_added"] == 1

    # Fan-out D1:1 (GND) on F.Cu to a via connecting down to B.Cu GND plane
    via_x = round(d1_pads["1"]["x"] + 2.0, 4)
    via_y = d1_pads["1"]["y"]
    trk_gnd = pcb_router.pcb_route_track_and_via(
        pcb_path,
        net_name="GND",
        points_mm=[[d1_pads["1"]["x"], d1_pads["1"]["y"]], [via_x, via_y]],
        layer="F.Cu",
        width_mm=0.3,
        vias_mm=[[via_x, via_y]],
        via_diameter_mm=0.6,
        via_drill_mm=0.3,
        locked=False,
        prefer_live=False,
    )
    assert trk_gnd["tracks_added"] == 1
    assert trk_gnd["vias_added"] == 1

    drc = pcb_router.pcb_run_drc(
        pcb_path,
        schematic_parity=True,
        refill_zones=True,
        save_board=True,
    )
    assert drc["error_count"] == 0, f"DRC errors: {drc['violations']}"
    assert drc["unconnected_count"] == 0, f"Unconnected: {drc['unconnected_items']}"
    assert drc["schematic_parity_count"] == 0, f"Parity: {drc['schematic_parity']}"
    assert drc["ok"] is True

    # Verify selective clear_routes preserves locked /LED_A track and removes unlocked GND track/via
    cleared = pcb_router.pcb_clear_routes(pcb_path, keep_locked=True)
    assert cleared["tracks_removed"] == 1
    assert cleared["vias_removed"] == 1
    assert cleared["remaining_tracks"] == 1
    assert cleared["remaining_vias"] == 0


def test_e2e_freerouting_autoroute_multi_net(tmp_path: Path) -> None:
    proj = create_project(tmp_path, "autoroute_led")
    sch_path = Path(proj["kicad_sch"])
    pcb_path = Path(proj["kicad_pcb"])

    # J1 power header + R1 + D1 -> 3 multi-pad nets (+5V, /LED_A, GND)
    add_symbol(
        sch_path,
        lib_id="Connector_Generic:Conn_01x02",
        x=81.28,
        y=101.6,
        reference="J1",
        value="PWR_IN",
        footprint="Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
        angle=0,
    )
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

    connect_pins(sch_path, "R1", "2", "D1", "2", style="orthogonal", label="LED_A")
    add_power_symbol(sch_path, "+5V", ref="J1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "GND", ref="J1", pin="2", stub_length=2.54)
    add_power_symbol(sch_path, "+5V", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "GND", ref="D1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="D1", pin="1", stub_length=2.54)

    erc = run_sch_erc(sch_path, severity_all=True)
    assert erc["error_count"] == 0, f"ERC errors: {erc['violations']}"
    assert erc["warning_count"] == 0, f"ERC warnings: {erc['violations']}"

    pcb_router.pcb_sync_from_schematic(sch_path, pcb_path)
    pcb_router.pcb_set_board_setup(
        pcb_path,
        width_mm=40.0,
        height_mm=30.0,
        origin_x=100.0,
        origin_y=100.0,
        copper_layers=2,
        min_track_width_mm=0.2,
        min_clearance_mm=0.2,
        min_via_size_mm=0.6,
        min_via_drill_mm=0.3,
        copper_edge_clearance_mm=0.3,
    )
    pcb_router.pcb_place_footprint(pcb_path, "J1", 108.0, 114.0, angle_deg=0.0)
    pcb_router.pcb_place_footprint(pcb_path, "R1", 120.0, 112.0, angle_deg=0.0)
    pcb_router.pcb_place_footprint(pcb_path, "D1", 130.0, 115.0, angle_deg=180.0)

    before = pcb_router.pcb_inspect(pcb_path, prefer_live=False)
    assert before["unconnected_count"] >= 3

    routed = autoroute_board(
        pcb_path,
        max_passes=15,
        refill_zones=True,
        run_drc=True,
    )
    assert routed["backend"] == "freerouting_headless"
    assert routed["track_count"] >= 3
    assert routed["unconnected_count"] == 0

    drc = routed["drc"]
    assert drc["error_count"] == 0, f"DRC errors: {drc['violations']}"
    assert drc["unconnected_count"] == 0, f"Unconnected: {drc['unconnected_items']}"
    assert drc["schematic_parity_count"] == 0, f"Parity: {drc['schematic_parity']}"
    assert drc["ok"] is True


def test_mcp_server_registers_all_23_tools_and_status() -> None:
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
        # Hito 3 (3)
        "pcb_route_track_and_via",
        "pcb_clear_routes",
        "pcb_autoroute",
    }

    async def _list_names() -> set[str]:
        tools = await mcp.list_tools()
        return {t.name for t in tools}

    registered = asyncio.run(_list_names())
    assert expected_tools.issubset(registered), f"Missing: {expected_tools - registered}"
    assert len(registered) == 23

    status = get_kicad_status()
    assert status["java_path"] is not None
    assert status["freerouting_available"] is True
