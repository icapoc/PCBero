"""Subprocess wrapper for KiCad 10 `kicad-cli`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..schematic.sexpr import find_child, find_children, parse_sexpr


def find_kicad_cli() -> str:
    """Return path to `kicad-cli` executable or raise FileNotFoundError."""
    path = shutil.which("kicad-cli")
    if not path:
        raise FileNotFoundError("`kicad-cli` not found in PATH")
    return path


def _seed_kicad_lib_tables(kicad_cfg_root: Path) -> None:
    """Ensure sym-lib-table and fp-lib-table exist in redirected KiCad 10 config dir."""
    ver_dir = kicad_cfg_root / "kicad" / "10.0"
    ver_dir.mkdir(parents=True, exist_ok=True)
    user_ver_dir = Path.home() / ".config" / "kicad" / "10.0"
    template_dir = Path("/usr/share/kicad/template")

    for table_name in ("sym-lib-table", "fp-lib-table"):
        dst = ver_dir / table_name
        if dst.exists():
            continue
        for src in (user_ver_dir / table_name, template_dir / table_name):
            if src.is_file():
                shutil.copyfile(src, dst)
                break


def _build_kicad_env() -> dict[str, str]:
    """Ensure KiCad config/data dirs are writable even in sandboxed or CI environments."""
    env = os.environ.copy()
    cfg_dir = Path(env.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kicad"
    data_dir = Path(env.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "kicad"

    def _is_writable(target: Path) -> bool:
        probe = target
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        return os.access(probe, os.W_OK)

    if not _is_writable(cfg_dir):
        tmp_cfg = Path(tempfile.gettempdir()) / "pcbero_kicad_config"
        tmp_cfg.mkdir(parents=True, exist_ok=True)
        _seed_kicad_lib_tables(tmp_cfg)
        env["XDG_CONFIG_HOME"] = str(tmp_cfg)
    if not _is_writable(data_dir):
        tmp_data = Path(tempfile.gettempdir()) / "pcbero_kicad_data"
        tmp_data.mkdir(parents=True, exist_ok=True)
        env["XDG_DATA_HOME"] = str(tmp_data)
    return env


def _run_cli(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    cli = find_kicad_cli()
    return subprocess.run(
        [cli, *args],
        capture_output=True,
        text=True,
        env=_build_kicad_env(),
        timeout=timeout,
    )


def get_kicad_version() -> str:
    """Return `kicad-cli --version` string."""
    res = _run_cli(["--version"])
    if res.returncode != 0:
        raise RuntimeError(f"kicad-cli --version failed: {res.stderr.strip()}")
    return res.stdout.strip()


def run_sch_erc(sch_path: Path, severity_all: bool = True) -> dict[str, Any]:
    """Run `kicad-cli sch erc` and return a structured JSON summary."""
    sch_path = Path(sch_path).resolve()
    if not sch_path.is_file():
        raise FileNotFoundError(f"Schematic file not found: {sch_path}")

    with tempfile.TemporaryDirectory(prefix="pcbero_erc_") as tmp_dir:
        out_json = Path(tmp_dir) / "erc.json"
        cmd = ["sch", "erc", "--format", "json", "--units", "mm", "-o", str(out_json)]
        if severity_all:
            cmd.append("--severity-all")
        cmd.append(str(sch_path))

        res = _run_cli(cmd)
        if not out_json.is_file():
            raise RuntimeError(
                f"ERC did not produce JSON report (rc={res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
            )
        report = json.loads(out_json.read_text(encoding="utf-8"))

    error_count = 0
    warning_count = 0
    violations: list[dict[str, Any]] = []

    for sheet in report.get("sheets", []):
        sheet_path = sheet.get("path", "/")
        for v in sheet.get("violations", []):
            sev = v.get("severity", "unknown")
            if sev == "error":
                error_count += 1
            elif sev == "warning":
                warning_count += 1
            violations.append(
                {
                    "sheet": sheet_path,
                    "type": v.get("type", ""),
                    "severity": sev,
                    "description": v.get("description", ""),
                    "excluded": v.get("excluded", False),
                    "items": [
                        {
                            "description": item.get("description", ""),
                            "pos": item.get("pos"),
                            "uuid": item.get("uuid", ""),
                        }
                        for item in v.get("items", [])
                    ],
                }
            )

    return {
        "ok": error_count == 0 and warning_count == 0,
        "schematic": str(sch_path),
        "kicad_version": report.get("kicad_version", ""),
        "error_count": error_count,
        "warning_count": warning_count,
        "total_violations": len(violations),
        "violations": violations,
    }


def _parse_kicadsexpr_netlist(net_text: str) -> dict[str, Any]:
    """Parse a KiCad S-expression netlist (`.net`) into components and nets."""
    root = parse_sexpr(net_text)
    components: list[dict[str, Any]] = []
    comps_node = find_child(root, "components")
    if comps_node:
        for comp in find_children(comps_node, "comp"):
            ref_node = find_child(comp, "ref")
            val_node = find_child(comp, "value")
            fp_node = find_child(comp, "footprint")
            lib_node = find_child(comp, "libsource")
            spath_node = find_child(comp, "sheetpath")
            tstamps_node = find_child(comp, "tstamps")
            desc_node = find_child(comp, "description")
            fields_node = find_child(comp, "fields")
            fields_map: dict[str, str] = {}
            if fields_node:
                for fld in find_children(fields_node, "field"):
                    fname_node = find_child(fld, "name")
                    if fname_node and len(fname_node) >= 2:
                        fname = str(fname_node[1])
                        fval = str(fld[2]) if len(fld) >= 3 and not isinstance(fld[2], list) else ""
                        fields_map[fname] = fval
            spath_names = find_child(spath_node, "names") if spath_node else None
            spath_tstamps = find_child(spath_node, "tstamps") if spath_node else None
            components.append(
                {
                    "ref": str(ref_node[1]) if ref_node and len(ref_node) >= 2 else "",
                    "value": str(val_node[1]) if val_node and len(val_node) >= 2 else "",
                    "footprint": str(fp_node[1]) if fp_node and len(fp_node) >= 2 else "",
                    "description": (
                        str(desc_node[1])
                        if desc_node and len(desc_node) >= 2
                        else fields_map.get("Description", "")
                    ),
                    "datasheet": fields_map.get("Datasheet", ""),
                    "fields": fields_map,
                    "lib": (
                        f"{lib_node[1][1]}:{lib_node[2][1]}"
                        if lib_node and len(lib_node) >= 3 and isinstance(lib_node[1], list) and isinstance(lib_node[2], list)
                        else ""
                    ),
                    "sheetpath": str(spath_names[1]) if spath_names and len(spath_names) >= 2 else "/",
                    "sheet_tstamps": str(spath_tstamps[1]) if spath_tstamps and len(spath_tstamps) >= 2 else "/",
                    "tstamps": str(tstamps_node[1]) if tstamps_node and len(tstamps_node) >= 2 else "",
                }
            )

    nets: dict[str, list[dict[str, str]]] = {}
    nets_node = find_child(root, "nets")
    if nets_node:
        for net in find_children(nets_node, "net"):
            name_node = find_child(net, "name")
            net_name = str(name_node[1]) if name_node and len(name_node) >= 2 else ""
            pins: list[dict[str, str]] = []
            for n_item in find_children(net, "node"):
                ref_n = find_child(n_item, "ref")
                pin_n = find_child(n_item, "pin")
                pfunc_n = find_child(n_item, "pinfunction")
                ptype_n = find_child(n_item, "pintype")
                pins.append(
                    {
                        "ref": str(ref_n[1]) if ref_n and len(ref_n) >= 2 else "",
                        "pin": str(pin_n[1]) if pin_n and len(pin_n) >= 2 else "",
                        "pinfunction": str(pfunc_n[1]) if pfunc_n and len(pfunc_n) >= 2 else "",
                        "pintype": str(ptype_n[1]) if ptype_n and len(ptype_n) >= 2 else "",
                    }
                )
            nets[net_name] = pins

    return {"components": components, "nets": nets}


def export_sch_netlist(sch_path: Path, output_path: Path | None = None) -> dict[str, Any]:
    """Export schematic netlist via `kicad-cli sch export netlist` and parse components/nets."""
    sch_path = Path(sch_path).resolve()
    if not sch_path.is_file():
        raise FileNotFoundError(f"Schematic file not found: {sch_path}")

    out_path = Path(output_path).resolve() if output_path else sch_path.with_suffix(".net")
    cmd = ["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out_path), str(sch_path)]
    res = _run_cli(cmd)
    if res.returncode != 0 or not out_path.is_file():
        raise RuntimeError(
            f"Netlist export failed (rc={res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
        )

    parsed = _parse_kicadsexpr_netlist(out_path.read_text(encoding="utf-8"))
    return {
        "netlist_path": str(out_path),
        "component_count": len(parsed["components"]),
        "net_count": len(parsed["nets"]),
        **parsed,
    }


def run_pcb_drc(
    pcb_path: Path,
    schematic_parity: bool = True,
    refill_zones: bool = False,
    save_board: bool = False,
) -> dict[str, Any]:
    """Run `kicad-cli pcb drc` and return a structured JSON report."""
    pcb_path = Path(pcb_path).resolve()
    if not pcb_path.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb_path}")

    with tempfile.TemporaryDirectory(prefix="pcbero_drc_") as tmp_dir:
        out_json = Path(tmp_dir) / "drc.json"
        cmd = [
            "pcb",
            "drc",
            "--format",
            "json",
            "--units",
            "mm",
            "--severity-all",
            "--all-track-errors",
            "-o",
            str(out_json),
        ]
        if schematic_parity:
            cmd.append("--schematic-parity")
        if refill_zones:
            cmd.append("--refill-zones")
            if save_board:
                cmd.append("--save-board")
        cmd.append(str(pcb_path))

        res = _run_cli(cmd)
        if not out_json.is_file():
            raise RuntimeError(
                f"DRC did not produce JSON report (rc={res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
            )
        report = json.loads(out_json.read_text(encoding="utf-8"))

    violations = report.get("violations", [])
    unconnected = report.get("unconnected_items", [])
    parity = report.get("schematic_parity", [])
    error_count = sum(1 for v in violations if v.get("severity") == "error")
    warning_count = sum(1 for v in violations if v.get("severity") == "warning")

    return {
        "ok": error_count == 0 and len(unconnected) == 0 and len(parity) == 0,
        "pcb": str(pcb_path),
        "error_count": error_count,
        "warning_count": warning_count,
        "unconnected_count": len(unconnected),
        "schematic_parity_count": len(parity),
        "violations": violations,
        "unconnected_items": unconnected,
        "schematic_parity": parity,
    }
