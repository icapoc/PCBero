"""Headless FreeRouting orchestrator (Specctra DSN -> FreeRouting JAR -> SES -> KiCad DRC)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..backends import cli_runner, ipc_backend, pcbnew_backend


def find_freerouting_jar(jar_path: str | Path | None = None) -> Path:
    """Locate the FreeRouting executable JAR from explicit path, env var, or standard dirs."""
    candidates: list[Path] = []
    if jar_path is not None:
        candidates.append(Path(jar_path))
    env_jar = os.environ.get("FREEROUTING_JAR")
    if env_jar:
        candidates.append(Path(env_jar))
    project_root = Path(__file__).resolve().parents[3]
    candidates.extend(
        [
            project_root / "tools" / "freerouting.jar",
            Path.home() / ".local" / "share" / "pcbero" / "freerouting.jar",
            Path("/usr/share/freerouting/freerouting.jar"),
        ]
    )
    for c in candidates:
        if c.is_file():
            return c.resolve()
    tried = [str(c) for c in candidates]
    raise FileNotFoundError(f"FreeRouting JAR not found. Checked: {tried}")


def autoroute_board(
    pcb_path: Path | str,
    jar_path: str | Path | None = None,
    max_passes: int = 20,
    ignore_nets: list[str] | None = None,
    threads: int | None = None,
    clear_unlocked_first: bool = False,
    refill_zones: bool = True,
    run_drc: bool = True,
    timeout_s: int = 180,
) -> dict[str, Any]:
    """Export `.kicad_pcb` to DSN, run FreeRouting headlessly via Java, import SES, and run DRC."""
    pcb = Path(pcb_path).resolve()
    if not pcb.is_file():
        raise FileNotFoundError(f"PCB file not found: {pcb}")

    java_bin = shutil.which("java")
    if not java_bin:
        raise FileNotFoundError("`java` executable not found in PATH")

    jar = find_freerouting_jar(jar_path)

    if clear_unlocked_first:
        pcbnew_backend.clear_routes(pcb, keep_locked=True)

    with tempfile.TemporaryDirectory(prefix="pcbero_freerouting_") as tmp_dir:
        tmp = Path(tmp_dir)
        fr_home = tmp / "home"
        fr_home.mkdir(parents=True, exist_ok=True)
        dsn_path = tmp / f"{pcb.stem}.dsn"
        ses_path = tmp / f"{pcb.stem}.ses"

        pcbnew_backend.export_specctra_dsn(pcb, dsn_path)

        cmd = [
            java_bin,
            "-Djava.awt.headless=true",
            f"-Duser.home={fr_home}",
            "-jar",
            str(jar),
            "--gui.enabled=false",
            "-de",
            str(dsn_path),
            "-do",
            str(ses_path),
            "-mp",
            str(int(max_passes)),
        ]
        if threads is not None:
            cmd.extend(["-mt", str(int(threads))])
        if ignore_nets:
            cmd.extend(["-inc", ",".join(ignore_nets)])

        res = subprocess.run(
            cmd,
            cwd=str(tmp),
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        if res.returncode != 0 or not ses_path.is_file():
            raise RuntimeError(
                f"FreeRouting failed (rc={res.returncode}):\n"
                f"STDOUT:\n{res.stdout[-2000:]}\nSTDERR:\n{res.stderr[-2000:]}"
            )

        imported = pcbnew_backend.import_specctra_ses(
            pcb,
            ses_path,
            refill_zones=refill_zones,
        )

    out: dict[str, Any] = {
        "backend": "freerouting_headless",
        "pcb": str(pcb),
        "jar_used": str(jar),
        "max_passes": int(max_passes),
        "track_count": imported["track_count"],
        "via_count": imported["via_count"],
        "unconnected_count": imported["unconnected_count"],
    }

    if run_drc:
        out["drc"] = cli_runner.run_pcb_drc(
            pcb,
            schematic_parity=True,
            refill_zones=refill_zones,
            save_board=refill_zones,
        )

    if ipc_backend.ipc_is_live_for(pcb):
        out["gui_notice"] = (
            "Autorouting finished on disk; use File -> Revert in KiCad PCB Editor to display routed tracks."
        )

    return out
