"""Hybrid KiCad 10 environment and IPC status detector."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from ..schematic.library import get_footprint_dir, get_symbol_dir
from .cli_runner import get_kicad_version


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


def get_kicad_status() -> dict[str, Any]:
    """Inspect native KiCad CLI, pcbnew Python bindings, IPC availability, and local libraries."""
    cli_path = shutil.which("kicad-cli")
    cli_version: str | None = None
    cli_error: str | None = None
    if cli_path:
        try:
            cli_version = get_kicad_version()
        except Exception as exc:
            cli_error = str(exc)

    pcbnew_available = False
    pcbnew_version: str | None = None
    try:
        import pcbnew  # type: ignore

        pcbnew_available = True
        pcbnew_version = str(pcbnew.Version())
    except Exception:
        pass

    kipy_installed = False
    kipy_live = False
    kipy_version: str | None = None
    kipy_error: str | None = None
    try:
        import kipy  # type: ignore

        kipy_installed = True
        kipy_version = getattr(kipy, "__version__", None)
    except Exception as exc:
        kipy_error = str(exc)

    ipc_sockets = _detect_ipc_sockets()
    if kipy_installed and ipc_sockets:
        try:
            from kipy import KiCad  # type: ignore

            client = KiCad(socket_path=ipc_sockets[0])
            kipy_version = str(client.get_version())
            kipy_live = True
        except Exception as exc:
            kipy_error = str(exc)

    sym_dir = get_symbol_dir()
    fp_dir = get_footprint_dir()
    sym_count = len(list(sym_dir.glob("*.kicad_sym"))) if sym_dir.is_dir() else 0
    fp_count = len(list(fp_dir.glob("*.pretty"))) if fp_dir.is_dir() else 0

    java_path = shutil.which("java")
    freerouting_jar: str | None = None
    try:
        from ..routing.freerouting import find_freerouting_jar

        freerouting_jar = str(find_freerouting_jar())
    except FileNotFoundError:
        pass

    return {
        "mode": "hybrid_live" if kipy_live else "headless",
        "kicad_cli_path": cli_path,
        "kicad_cli_version": cli_version,
        "kicad_cli_error": cli_error,
        "pcbnew_available": pcbnew_available,
        "pcbnew_version": pcbnew_version,
        "kipy_installed": kipy_installed,
        "kipy_live": kipy_live,
        "kipy_version": kipy_version,
        "kipy_error": kipy_error,
        "ipc_sockets": ipc_sockets,
        "java_path": java_path,
        "freerouting_jar": freerouting_jar,
        "freerouting_available": bool(java_path and freerouting_jar),
        "symbol_dir": str(sym_dir),
        "symbol_libraries": sym_count,
        "footprint_dir": str(fp_dir),
        "footprint_libraries": fp_count,
    }
