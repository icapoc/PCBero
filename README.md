# pcbero-mcp

Servidor MCP híbrido para **KiCad 10 nativo en Linux** enfocado en diseño circuital (`eeschema`) y layout/ruteo de PCB (`pcbnew` + `kipy` + FreeRouting).

## Requisitos en Linux (Fedora)

- **KiCad 10 RPM nativo** (`kicad`, `kicad-cli`, módulo Python `pcbnew`, librerías en `/usr/share/kicad/{symbols,footprints}`).
- **Python 3.12+** (`.venv` creado con `--system-site-packages` para heredar `pcbnew` del sistema).
- **OpenJDK** (`java`) + **FreeRouting** en `tools/freerouting.jar` (o variable `FREEROUTING_JAR`).

## Instalación

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e ".[dev]"

# Opcional para modo vivo por socket IPC con KiCad 10 GUI abierto:
CFLAGS="-Wno-error=unterminated-string-initialization -Wno-error" \
CC="gcc -Wno-error=unterminated-string-initialization -Wno-error" \
  .venv/bin/pip install kicad-python
```

## Modo híbrido con KiCad 10 GUI

1. En KiCad 10: **Preferencias → Complementos (Plugins) → Activar API de KiCad**.
2. Cuando tengas abierto el mismo `.kicad_pcb` en el editor de placas de KiCad, herramientas como `pcb_inspect`, `pcb_place_footprint`, `pcb_add_zone` y `pcb_route_track_and_via` operan en vivo vía `kipy` con soporte Undo/Redo (`begin_commit` / `push_commit`).
3. Si KiCad no está abierto (o el socket no coincide), el router cae automáticamente al backend headless (`pcbnew` + `kicad-cli`).

## Configuración en cliente MCP (`stdio`)

```json
{
  "mcpServers": {
    "pcbero-mcp": {
      "command": "/home/ica/Proyectos/pcbero/.venv/bin/pcbero-mcp"
    }
  }
}
```

## Herramientas disponibles (23)

| Etapa | Herramientas |
| :--- | :--- |
| **Estado, Proyecto y Librerías** | `kicad_status`, `project_create`, `lib_search_symbols`, `lib_get_symbol_pins`, `lib_search_footprints` |
| **Editor de Esquemáticos** | `sch_inspect`, `sch_add_symbol`, `sch_connect_pins`, `sch_add_label`, `sch_add_power_symbol`, `sch_add_no_connect`, `sch_update_or_remove_symbol`, `sch_run_erc`, `sch_export_netlist` |
| **Sync y Editor de PCB** | `pcb_sync_from_schematic`, `pcb_inspect`, `pcb_set_board_setup`, `pcb_place_footprint`, `pcb_add_zone` |
| **Ruteo y Verificación DRC** | `pcb_route_track_and_via`, `pcb_clear_routes`, `pcb_autoroute`, `pcb_run_drc` |

## Pruebas

```bash
.venv/bin/pytest -v
```
