# Cómo hacer funcionar el plugin de Zühlke en Linux

Guía y resumen de los cambios: de **Zühlke labview-mcp**, que solo funciona en Windows, a
**labview-mcp-linux**, probado con **LabVIEW 2026 Community Edition para Linux**.

🇬🇧 [English version](GUIDE.md)

> **El mérito es de Zühlke.** El motor que entiende los VIs, el formato AIXML, los VIs
> auxiliares y la documentación son trabajo de
> [Zühlke labview-mcp](https://github.com/Zuehlke/labview-mcp) (MIT). Esta guía explica
> solo cómo se conectó ese trabajo con LabVIEW en Linux: unas 1 600 líneas propias frente a
> unas 57 000 de Zühlke, que se usan sin modificar.

---

## 1. El punto de partida: por qué el plugin no funciona en Linux

El plugin oficial se instala así:

```bash
claude plugin marketplace add Zuehlke/labview-mcp
claude plugin install labview-mcp@zuehlke-labview
```

En Linux se instala, pero no arranca. El error es
`EACCES: permission denied, posix_spawn`. Tiene tres piezas, y solo una de ellas es
portable:

| Pieza del plugin | Tecnología | ¿Funciona en Linux? |
|---|---|---|
| Servidor MCP `LabVIEWMCP.exe` | .NET / C#, compilado para Windows x64 | **No** |
| Conexión con LabVIEW | Add-on gRPC `lvai` de LabVIEW, solo para Windows, y scripts PowerShell | **No** |
| Motor **pylabview** (VI ⇄ texto AIXML), documentación, plantillas y *lint* | Python puro | **Sí** |

Los 7 agentes del plugin (generador de VIs, editor, clases, DQMH, tests Caraya, LUnit,
VI Tester y documentación Word) llaman a herramientas `lvai_*` del `.exe`. Por eso
tampoco funcionan.

**Idea clave:** se reaprovecha la parte en Python, sin modificarla, y se cambia la
conexión con LabVIEW: en lugar de gRPC se usa **LabVIEWCLI**, que NI sí distribuye para
Linux.

---

## 2. Arquitectura: antes y después

```
ZÜHLKE (Windows)                              LABVIEW-MCP-LINUX
────────────────                              ─────────────────
Claude ─MCP─► LabVIEWMCP.exe (.NET)           Claude ─MCP─► server.py (Python, SDK mcp 2.x)
                ├─ pylabview (Python)                         ├─ pylabview (Python)   ← mismo motor, sin cambios
                └─ gRPC ─► add-on lvai ─► LV                  └─ LabVIEWCLI ─VI Server :3363─► LabVIEW Community
                                                                   RunVI + helpers/*.vi        (sin ventana)
```

---

## 3. Qué se reutiliza tal cual (licencia MIT de Zühlke)

`setup.sh` lo descarga del release oficial **v3.3.6**
(`github.com/Zuehlke/labview-mcp/releases`). Este repositorio no lo redistribuye.

* `pylabview/app`: el lector y el compositor de archivos `.vi`. Es un fork de
  mefistotelis/pylabview.
* `scripts/aixml-pylabview`: `vi2aixml.py` y `aixml2vi.py`, junto con el catálogo de
  *parts*, que ocupa unos 48 MB.
* `scripts/aixml-skeletons`: plantillas AIXML probadas.
* `scripts/aixml_lint.py`: revisión de AIXML sin LabVIEW.
* `docs/`: referencia AIXML y tablas TSV.
* `lvai_run_and_read_typed.xml` y `lvai_exec_state.xml`: los VIs auxiliares de Zühlke en
  formato texto, que aquí se adaptan.

## 4. Qué se cambió o se añadió

### 4.1 Adaptar el motor a Linux, sin tocar su código

| Problema encontrado | Solución |
|---|---|
| `AttributeError: get_flattened_data`, porque Pillow 10.2 de Ubuntu/Mint es demasiado antiguo | Entorno virtual propio (`.venv`) con **Pillow ≥ 12.1** |
| `FileNotFoundError: docs/connector-pane-typecodes.tsv` y el error *"Spreadsheet String To Array not known"* | El motor busca sus archivos dos niveles por encima. Hay que mantener la disposición `engine/pylabview/app`, `engine/scripts/...` y `engine/docs` |
| `lvheap.py` busca un archivo `pylabview.cmd` (de Windows) para encontrar la raíz | `setup.sh` crea un `engine/pylabview/pylabview.cmd` vacío |
| La documentación viene con finales de línea CRLF | `setup.sh` la convierte a LF |
| `--labview-root` | Se lee de `/etc/natinst/labview-*/labview.dir`, o de la variable `LABVIEW_ROOT` |

### 4.2 Sustituir gRPC por LabVIEWCLI (`lvenv.py`)

| Problema encontrado | Solución |
|---|---|
| Error **-350004**: no conoce la ruta de LabVIEW | Pasar siempre `-LabVIEWPath /usr/local/natinst/LabVIEW-2026-64/labview` |
| Error **-350050**: *"-VIPath required"*, aunque se había pasado | `-Headless` tiene que ir **al final**. Si va antes, LabVIEWCLI deja de leer los argumentos de la operación |
| La llamada se queda colgada para siempre | LabVIEW hereda la salida del CLI y una *pipe* nunca se cierra. La salida va a un **archivo**, y además se usa `start_new_session=True` |
| Ruido de X11 (`keysym`, `xkbcomp`) en la salida | Se filtra |
| Arranque lento | LabVIEW queda abierto en el puerto **3363**. La primera llamada tarda unos 30 s y las siguientes unos 4 s |

### 4.3 VIs auxiliares compatibles con `LabVIEWCLI RunVI` (`build_helpers.py`)

`LabVIEWCLI -OperationName RunVI` solo sabe llamar a VIs con un conector fijo:
**patrón 4815**, con un *array de strings* en conIdx 11, un *string* en conIdx 2 y un
*int32* en conIdx 3.

Los auxiliares de Zühlke tienen controles sueltos. `build_helpers.py` reescribe su AIXML:

1. Elimina cada control de entrada y pone en su lugar un **Index Array** sobre el nuevo
   control `Inputs`. Ese Index Array produce el *mismo nombre de cable*, así que el resto
   del diagrama no cambia.
2. Concatena las salidas de texto en `Output` con el separador `\n@@LVMCP@@\n`.
3. Lleva el código de error a `Return Code`.
4. Marca los tres terminales como `recommended`. Si alguno es `required`, se produce el
   **error 1031** por discrepancia de conector.

```mermaid
flowchart LR
    subgraph O["Auxiliar de Zühlke (original)"]
        c1["control: VI Path"]
        c2["control: Input Names"]
        c3["control: Input Values"]
        o1["indicador: values xml"]
        o2["indicador: error xml"]
    end
    subgraph N["Auxiliar adaptado (conector 4815)"]
        IN["Inputs: array de strings<br/>conIdx 11"] --> I0["Index Array 0"] & I1["Index Array 1"] & I2["Index Array 2"]
        CAT["Concatenate Strings<br/>separador @@LVMCP@@"] --> OUT["Output: string<br/>conIdx 2"]
        RC["Return Code: int32<br/>conIdx 3"]
    end
    c1 -. "mismo nombre de cable" .-> I0
    c2 -.-> I1
    c3 -.-> I2
    o1 -.-> CAT
    o2 -.-> CAT
```

Con eso se obtienen:

* `mcp_run_and_read.vi`: asigna valores a los controles por nombre, ejecuta el VI y lee
  **todos** los indicadores en XML.
* `mcp_exec_state.vi`: dice si el VI es ejecutable e incluye errores de enlace, errores
  de compilación y detalles.

### 4.4 Servidor MCP nuevo (`server.py`)

* SDK `mcp` 2.3. En la versión 2 `FastMCP` pasó a llamarse
  `from mcp.server.mcpserver import MCPServer`.
* Tiene 27 herramientas (19 al principio y 8 más en la fase 1, §4.6), que se agrupan así:
  * Las de texto (AIXML, *lint*, plantillas y referencia) funcionan sin LabVIEW.
  * Las de ejecución (`generate_vi`, `check_vi`, `run_vi` y `mass_compile`) usan LabVIEW.
  * También hay herramientas de búsqueda: ejemplos, `vi.lib` y una caché de ejemplos
    exportados para aprender los nombres de terminales.
* `generate_vi` compone primero en un archivo temporal, hace una copia `.bak-<fecha>`,
  reemplaza el archivo y lo verifica con `mcp_exec_state.vi`.
* `node_usage` busca en los ejemplos de NI cómo se cablea una primitiva. Por ejemplo,
  `Greater?` tiene los terminales `x`, `y` y `x > y?`. Así se evita adivinar los
  nombres. La caché está en `~/.cache/labview-mcp-linux/aixml`; en este equipo se
  exportaron 1286 VIs de 1500.

### 4.5 Equivalencias con el plugin de Zühlke

| Zühlke (Windows) | labview-mcp-linux |
|---|---|
| `lvai_status`, `pylv_status` | `lv_status` |
| `lvai_convert_vi_to_aixml` | `vi_to_aixml` |
| `lvai_convert_aixml_to_vi`, `lvai_generate_vi` | `generate_vi` |
| `lvai_validate_aixml`, `lvai_check_aixml` | `lint_aixml` |
| `lvai_exec_state`, `lvai_error_list` | `check_vi` |
| `lvai_run_vi_and_read_values` | `run_vi` |
| `lvai_vi_terminals`, `lvai_connector_pane` | `vi_terminals` |
| `lvai_example_index`, `lvai_palette_index` | `find_examples`, `find_vilib`, `node_usage` |
| `lvai_aixml_reference` | `aixml_reference` |
| `lvai_describe_project` | `describe_project` |
| `lvai_layout_diagram` (la parte de ordenar) | `tidy_diagram`, `generate_vi tidy_diagram=true` |
| `lvai_set_vi_icon` (conservar el icono al editar) | `generate_vi keep_icon=true` (por defecto) |
| `lvai_run_vi_as_top_level` con tiempo límite | `run_vi_for` |
| `lvai_create_class`, `lvai_create_interface`, `lvai_set_class_interfaces`, `lvai_create_accessors` | los mismos nombres sin `lvai_` |
| `lvai_describe_class`, `lvai_close_active_project` | `describe_class`, `close_project` |
| `.lvlib`, DQMH, Caraya, LUnit, VI Tester, métodos de clase, Word | **No disponible todavía** |


### 4.6 Fase 1: adaptador general, iconos, VIs que no terminan y clases LVOOP

El release de Zühlke trae el AIXML de unos 140 VIs auxiliares. Casi todos tienen **solo
controles de texto**, a propósito, para poder asignarlos por VI Server. Por eso basta una regla
general para adaptarlos a `LabVIEWCLI RunVI` (`build_helpers.py`, lista `GENERIC`):

* cada control de texto del nivel raíz pasa a ser un Index Array sobre `Inputs`, con el mismo
  nombre de cable;
* `error in` pasa a ser una constante "sin error";
* cada indicador del nivel raíz va a `Output`: los de texto tal cual y los de otro tipo con
  *Flatten To XML*, que el servidor vuelve a convertir en valores de Python;
* los terminales que están dentro de una estructura se quedan donde están;
* el orden de entradas y salidas se guarda en `helpers/manifest.json`, así el servidor llama
  a cada auxiliar por el nombre de sus entradas (`_call`).

`setup.sh` copia todas las fuentes de los auxiliares de Zühlke a `engine/helpers-src/`. Añadir
otro auxiliar es una línea en `GENERIC` y una herramienta en `server.py`.

Lo que añade la fase 1, y lo que hubo que aprender en Linux:

| Función | Auxiliar(es) de Zühlke | Notas |
|---|---|---|
| Conservar el icono al regenerar un VI | `lvdoc_get_icon`, `lvdoc_set_icon` | Se guarda el icono en un PNG antes de componer y se vuelve a poner después. Si LabVIEW todavía tiene en memoria el VI ANTIGUO, poner el icono guardaría esa copia vieja encima del archivo nuevo; por eso se saca una huella del diagrama antes y después y, en ese caso, se deshace el cambio. |
| Ordenar el diagrama | `lvai_cleanup_diagram` | El *Clean Up Diagram* de LabVIEW, guardado en el mismo archivo. |
| Ejecutar un VI que no termina solo | `lvai_run_for_ms` | Lo ejecuta N ms, escribe `signals` con Value (Signaling), lee todos los terminales y lo aborta. Si una señal hizo que el VI terminara solo, el aborto responde error 1000, que no es un fallo. |
| Clases, interfaces y accessors | `lvai_open_project`, `lvai_create_class`, `lvai_create_interface`, `lvai_set_class_interfaces`, `lvai_create_accessors`, `lvai_close_active_project` | Los proveedores de clases de NI dan **error 1055** si no hay un proyecto activo. Como en el servidor de Zühlke, LabVIEW trabaja en un **proyecto desechable**, nunca en el tuyo: la clase se añade a tu `.lvproj` después, editando el texto. |

Cómo se ejecuta `create_class` (el orden es el de Zühlke, pasado desde `ClassTools.cs`):

```mermaid
flowchart TD
    A["cerrar el proyecto activo, si hay"] --> B["escribir un .lvproj desechable<br/>(con la clase padre, si hay)"]
    B --> C["lvai_open_project"]
    C --> D["componer un VI portador:<br/>un control por campo"]
    D --> E["lvai_create_class<br/>Add Class + Add Member Data de NI"]
    E --> F["cerrar el proyecto desechable"]
    F --> G["añadir la clase a TU .lvproj<br/>(editando el texto, sin LabVIEW)"]
    G --> H["verificar en el archivo .lvclass:<br/>campos, padres, si es interfaz"]
```

`describe_class` lee un `.lvclass` sin LabVIEW. El control de private data va dentro del
archivo de la clase como `NI.LVClass.FlattenedPrivateDataCTL`, codificado en texto de 6 bits.
Se decodifica, se extrae el `.ctl` con pylabview y los nombres y tipos de los campos se leen de
su tabla de tipos (VCTP, el cluster llamado *Cluster of class private data*).

Medido en LabVIEW 2026 Community para Linux:

* una interfaz, una clase con tres campos que la implementa y una clase hija, todas en un
  mismo proyecto: 40 s;
* seis accessors: 31 s;
* un VI con bucle ejecutado 1 s: se leyeron 49 iteraciones y luego se abortó;
* un ejemplo de NI regenerado conserva el icono idéntico byte a byte.

---

## 5. LabVIEW Community Edition

Todo esto se desarrolló y probó con **LabVIEW 2026 Community Edition (64-bit) para
Linux**, versión 26.3.1, paquete `ni-labview-2026-community`. En ese paquete
`/usr/local/natinst/LabVIEW-2026-64/labview` es un enlace a `labviewcommunity`.

* La edición **Community es gratuita para uso no comercial**. Para uso comercial
  necesitas una licencia Professional; el servidor funciona igual con ella.
* LabVIEWCLI (`ni-labview-command-line-interface`) funciona con Community, también en
  modo sin ventana (`-Headless`).
* **VI Server** y **VI Scripting** funcionan en Community. Hay que activarlos en
  `~/natinst/.config/LabVIEW-2026/labview.conf`:
  ```ini
  server.tcp.enabled=True
  server.tcp.access="+127.0.0.1:+localhost"
  server.viscripting.showScriptingOperationsInEditor=True
  ```
* Cuando un VI tiene errores, Community añade el aviso *"The full development version of
  LabVIEW is required to fix the errors"*. Es solo un texto; `check_vi` devuelve igualmente
  la lista real de errores.

## 6. Instalación paso a paso

**Requisitos:**
* Linux x86_64. Probado en Linux Mint 22 (base Ubuntu 24.04).
* LabVIEW 2026 para Linux (Community o Professional), con *Examples* y LabVIEWCLI.
* Python ≥ 3.10 con `venv`, además de `curl` y `unzip`.
* Claude Code.

```bash
git clone https://github.com/jesusvillar79/labview-mcp-linux.git ~/labview-mcp-linux
cd ~/labview-mcp-linux
./setup.sh --register        # descarga el motor, crea .venv, genera helpers y registra el MCP
claude mcp list              # debe mostrar: labview-linux ... ✔ Connected
```

Después, abre una sesión nueva de Claude Code. Si tenías instalado el plugin de Zühlke,
desactívalo para que no aparezca el error de arranque:

```bash
claude plugin disable labview-mcp@zuehlke-labview
```

## 7. Uso: ejemplos

Pídeselo a Claude con tus palabras:

* «Crea un VI que sume los elementos de un array y cuente cuántos superan un umbral».
  Claude escribe el AIXML, ejecuta `lint_aixml`, `generate_vi` y `run_vi`, y comprueba
  el resultado.
* «Explícame qué hace `~/Documents/LabVIEW/mi_vi.vi`». Usa
  `vi_to_aixml`.
* «¿Por qué está roto este VI?». Usa `check_vi`.

Formato de las entradas de `run_vi`:
* Escalares, booleanos, paths y enums: como texto.
* Arrays y clusters: como XML de LabVIEW **sin** `<LvVariant>`, por ejemplo:

```xml
<Array><Name>Values</Name><Dimsize>2</Dimsize>
  <DBL><Name></Name><Val>1</Val></DBL><DBL><Name></Name><Val>5</Val></DBL></Array>
```

## 8. Solución de problemas

| Síntoma | Causa y arreglo |
|---|---|
| `-350004` o `-350050` | Llamada a LabVIEWCLI incorrecta. Ver §4.2 |
| Error 1031 al ejecutar un auxiliar | `helpers/*.vi` no se generaron o están desactualizados. Ejecuta `.venv/bin/python build_helpers.py` |
| Error 1105 o 1103 en `run_vi` | Formato incorrecto de un array o cluster. Ver §7 |
| `run_vi` agota el tiempo | El VI no termina solo (bucle sin condición de parada) |
| Los VIs aparecen en tu LabVIEW con ventana | Tu LabVIEW (por ejemplo, vía xpra) ya escucha en 3363 y se usa esa instancia. Es normal |
| `get_flattened_data` | Se está usando el Python del sistema y no `.venv/bin/python` |

## 9. Limitaciones

* **Editar es regenerar.** Se conserva el icono (`keep_icon`) y LabVIEW puede ordenar el
  diagrama nuevo (`tidy_diagram`), pero se pierden la disposición y las decoraciones hechas a
  mano. Siempre se crea una copia `.bak-<fecha>`. Usa git.
* Todavía no hay soporte para:
  * librerías `.lvlib`;
  * DQMH;
  * VIs miembro con terminales de clase (métodos, overrides);
  * frameworks de pruebas, salvo Unit Test Framework con `run_unit_tests`;
  * documentación Word.

  Los auxiliares de Zühlke para todo eso existen; cada uno es una entrada más en `GENERIC` y
  su herramienta.
* VI Server con acceso `+*` expone LabVIEW a la red. Limítalo a localhost (ver §5).
