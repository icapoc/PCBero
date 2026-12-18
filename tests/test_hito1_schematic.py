"""Unit and End-to-End tests for Hito 1 (KiCad 10 libraries, schematic editor, ERC, netlist, MCP)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pcbero_mcp.backends.cli_runner import export_sch_netlist, run_sch_erc
from pcbero_mcp.backends.status import get_kicad_status
from pcbero_mcp.schematic.editor import (
    add_power_symbol,
    add_symbol,
    connect_pins,
    create_project,
    inspect_schematic,
    update_or_remove_symbol,
)
from pcbero_mcp.schematic.library import (
    get_symbol_info,
    load_symbol_sexpr,
    search_footprints,
    search_symbols,
)
from pcbero_mcp.schematic.sexpr import dumps_sexpr, node_tag, parse_sexpr
from pcbero_mcp.server import mcp


def test_sexpr_roundtrip_prueba_and_symbols() -> None:
    prueba_sch = Path("/home/ica/Proyectos/pcbero/prueba/prueba.kicad_sch")
    parsed_sch = parse_sexpr(prueba_sch.read_text(encoding="utf-8"))
    reparsed_sch = parse_sexpr(dumps_sexpr(parsed_sch))
    assert parsed_sch == reparsed_sch
    assert node_tag(parsed_sch) == "kicad_sch"

    for lib_id in ("Device:R", "power:GND"):
        sym_ast = load_symbol_sexpr(lib_id)
        sym_reparsed = parse_sexpr(dumps_sexpr(sym_ast))
        assert sym_ast == sym_reparsed


def test_library_search_and_extends_resolution() -> None:
    r_matches = search_symbols("R", library="Device", limit=10)
    assert any(item["lib_id"] == "Device:R" for item in r_matches)

    led_matches = search_symbols("LED", library="Device", limit=15)
    assert any(item["lib_id"] == "Device:LED" for item in led_matches)

    gnd_matches = search_symbols("GND", library="power", limit=5)
    assert any(item["lib_id"] == "power:GND" for item in gnd_matches)

    flg_matches = search_symbols("PWR_FLAG", library="power", limit=5)
    assert any(item["lib_id"] == "power:PWR_FLAG" for item in flg_matches)

    fp_matches = search_footprints("R_0603_1608Metric", library="Resistor_SMD", limit=5)
    assert any(item["fp_id"] == "Resistor_SMD:R_0603_1608Metric" for item in fp_matches)

    # Device:Filter_EMI_C uses `(extends "C_Feedthrough")` in Device.kicad_sym
    emi_info = get_symbol_info("Device:Filter_EMI_C")
    assert len(emi_info["pins"]) >= 3
    assert emi_info["reference_prefix"] == "C"


def test_e2e_led_blink_erc_and_netlist(tmp_path: Path) -> None:
    proj = create_project(tmp_path, "led_blink")
    sch_path = Path(proj["kicad_sch"])
    assert sch_path.is_file()
    assert Path(proj["kicad_pro"]).is_file()
    assert Path(proj["kicad_pcb"]).is_file()

    # R1 on 1.27 mm grid (101.6, 101.6) rotated 90 deg -> pin 1 at left (97.79, 101.6), pin 2 at right (105.41, 101.6)
    r1 = add_symbol(
        sch_path,
        lib_id="Device:R",
        x=101.6,
        y=101.6,
        reference="R1",
        value="330",
        footprint="Resistor_SMD:R_0603_1608Metric",
        angle=90,
    )
    assert r1["pins"]["1"]["x"] == 97.79
    assert r1["pins"]["1"]["y"] == 101.6
    assert r1["pins"]["2"]["x"] == 105.41
    assert r1["pins"]["2"]["y"] == 101.6

    # D1 rotated 180 deg -> pin 2 (Anode) on LEFT facing R1:2, pin 1 (Cathode) on RIGHT
    d1 = add_symbol(
        sch_path,
        lib_id="Device:LED",
        x=121.92,
        y=101.6,
        reference="D1",
        value="Red",
        footprint="LED_SMD:LED_0603_1608Metric",
        angle=180,
    )
    assert "1" in d1["pins"] and "2" in d1["pins"]

    # Connect R1 pin 2 to D1 pin 2 (Anode) with wire + label "LED_A"
    conn = connect_pins(
        sch_path,
        from_ref="R1",
        from_pin="2",
        to_ref="D1",
        to_pin="2",
        style="orthogonal",
        label="LED_A",
    )
    assert len(conn["wires_added"]) >= 1

    # Power rails + PWR_FLAG on both +5V and GND so ERC is completely clean
    add_power_symbol(sch_path, "+5V", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="R1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "GND", ref="D1", pin="1", stub_length=2.54)
    add_power_symbol(sch_path, "PWR_FLAG", ref="D1", pin="1", stub_length=2.54)

    summary = inspect_schematic(sch_path)
    assert summary["symbol_count"] == 6

    # Run real KiCad 10 ERC
    erc = run_sch_erc(sch_path, severity_all=True)
    assert erc["error_count"] == 0, f"ERC errors: {erc['violations']}"
    assert erc["warning_count"] == 0, f"ERC warnings: {erc['violations']}"
    assert erc["ok"] is True

    # Run real KiCad 10 netlist export and verify connectivity
    netlist = export_sch_netlist(sch_path)
    nets = netlist["nets"]

    def _net_pairs(net_name: str) -> set[tuple[str, str]]:
        return {(n["ref"], n["pin"]) for n in nets.get(net_name, [])}

    assert ("R1", "1") in _net_pairs("+5V")
    assert ("D1", "1") in _net_pairs("GND")
    assert {("R1", "2"), ("D1", "2")}.issubset(_net_pairs("/LED_A"))

    comps = {c["ref"]: c for c in netlist["components"]}
    assert comps["R1"]["footprint"] == "Resistor_SMD:R_0603_1608Metric"
    assert comps["D1"]["footprint"] == "LED_SMD:LED_0603_1608Metric"

    # Also test update_or_remove_symbol
    upd = update_or_remove_symbol(sch_path, "R1", action="update", value="470")
    assert upd["value"] == "470"


def test_mcp_tools_registered_and_kicad_status() -> None:
    expected_tools = {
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
    }

    async def _list_names() -> set[str]:
        tools = await mcp.list_tools()
        return {t.name for t in tools}

    registered = asyncio.run(_list_names())
    assert expected_tools.issubset(registered), f"Missing tools: {expected_tools - registered}"

    status = get_kicad_status()
    assert status["kicad_cli_version"] == "10.0.9"
    assert status["pcbnew_available"] is True
    assert status["symbol_libraries"] > 0
    assert status["footprint_libraries"] > 0
