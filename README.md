# LabVIEW MCP para Linux

**Claude Code + LabVIEW 2026 en Linux (probado con Community Edition).** Lee, crea,
verifica y ejecuta VIs desde Claude.

> *English:* MCP server that lets Claude read, generate, check and run LabVIEW VIs on
> **Linux**, tested with **LabVIEW 2026 Community Edition**. It reuses the pure-Python
> pylabview/AIXML engine of [Zühlke labview-mcp](https://github.com/Zuehlke/labview-mcp),
> which is Windows-only, and replaces its .NET/gRPC bridge with NI's `LabVIEWCLI`.

El plugin oficial de Zühlke (`labview-mcp`) solo funciona en Windows: su servidor es un
`.exe` de .NET y habla con LabVIEW por un add-on gRPC. Este proyecto conserva su motor
en Python, que convierte VI ⇄ texto AIXML, y conecta con LabVIEW mediante **LabVIEWCLI**.

📘 **Guía completa de los cambios y de la instalación:** [docs/GUIA-CAMBIOS.md](docs/GUIA-CAMBIOS.md)

## Cómo funciona

```
Claude ──MCP(stdio)──► server.py
                         ├─ motor pylabview (Python, sin LabVIEW)   VI ⇄ texto AIXML
                         └─ LabVIEWCLI ──VI Server :3363 (localhost)──► LabVIEW (sin ventana)
                               RunVI + VIs auxiliares (helpers/)       verificar / ejecutar
```

## Instalación rápida

Necesitas LabVIEW 2026 para Linux (Community o Professional) con LabVIEWCLI, Python
≥ 3.10, `curl`, `unzip` y Claude Code.

```bash
git clone https://github.com/jesusvillar79/labview-mcp-linux.git ~/labview-mcp-linux
cd ~/labview-mcp-linux
./setup.sh --register
```

`setup.sh` hace cuatro cosas:

* descarga el motor de Zühlke v3.3.6 desde su release oficial (licencia MIT);
* crea `.venv`;
* genera `helpers/*.vi`;
* registra el servidor `labview-linux` en Claude Code.

En `~/natinst/.config/LabVIEW-2026/labview.conf` deben estar estas líneas:

```ini
server.tcp.enabled=True
server.tcp.access="+127.0.0.1:+localhost"
server.viscripting.showScriptingOperationsInEditor=True
```

## Herramientas

| Herramienta | Qué hace | ¿LabVIEW? |
|---|---|---|
| `lv_status` | Estado del entorno | No |
| `vi_to_aixml` | Convierte un VI en texto | No |
| `vi_terminals` | Entradas y salidas de un VI y su posición en el conector | No |
| `lint_aixml` | Revisa un AIXML | No |
| `generate_vi` | Convierte un AIXML en `.vi`, hace copia `.bak-<fecha>` y lo verifica | Sí |
| `check_vi` | Indica si el VI es ejecutable y qué errores tiene | Sí |
| `run_vi` | Ejecuta el VI con entradas y devuelve los indicadores | Sí |
| `find_examples`, `find_vilib` | Busca ejemplos de NI y VIs reutilizables | No |
| `node_usage`, `warm_example_cache` | Da los nombres exactos de terminales a partir de ejemplos reales | No |
| `list_skeletons`, `get_skeleton` | Plantillas AIXML probadas | No |
| `aixml_reference` | Referencia del formato, por secciones | No |
| `describe_project` | Contenido de un `.lvproj` | No |
| `mass_compile` | Compila una carpeta | Sí |
| `run_vi_analyzer` | VI Analyzer (si está instalado) | Sí |
| `run_unit_tests` | Unit Test Framework con informe JUnit | Sí |
| `close_labview` | Cierra LabVIEW | Sí |

## LabVIEW Community Edition

Se desarrolló y probó con **LabVIEW 2026 Community (64-bit) para Linux**, versión
26.3.1. LabVIEWCLI, VI Server y VI Scripting funcionan en Community. Community es
gratuita **solo para uso no comercial**. Con una licencia Professional el servidor
funciona igual.

## Limitaciones

* **Editar un VI existente es regenerarlo:** se pierde la disposición del diagrama y
  puede perderse el icono. Siempre se hace copia de seguridad. Trabaja con git.
* Todavía no hay herramientas para clases o interfaces LVOOP, `.lvlib`, DQMH,
  Caraya/LUnit, iconos ni documentación Word.
* `run_vi` necesita que el VI termine solo.
* Si tienes LabVIEW abierto con ventana, también escucha en el puerto 3363 y se usa esa
  instancia.

## Estructura

```
server.py          servidor MCP (19 herramientas)
lvenv.py           rutas, motor pylabview y llamadas a LabVIEWCLI
build_helpers.py   adapta los VIs auxiliares de Zühlke al conector de RunVI
setup.sh           instalación
vendor/            XML de los auxiliares originales (MIT, Zühlke)
test/              VIs de prueba (suma, estadística, VI roto)
docs/              guía de cambios
engine/            (lo descarga setup.sh) motor pylabview de Zühlke
```

## Créditos y licencia

* Licencia MIT ([LICENSE](LICENSE)).
* El motor pylabview, los VIs auxiliares, las plantillas y la documentación AIXML son de
  [Zühlke labview-mcp](https://github.com/Zuehlke/labview-mcp) (MIT,
  [vendor/LICENSE-labview-mcp](vendor/LICENSE-labview-mcp)), que a su vez usa
  [mefistotelis/pylabview](https://github.com/mefistotelis/pylabview).
* Este proyecto no está afiliado a Zühlke ni a NI. LabVIEW es una marca de National
  Instruments / Emerson.
