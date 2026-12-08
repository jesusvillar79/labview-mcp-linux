# Cómo hacer funcionar el plugin de Zühlke en Linux

Guía y resumen de los cambios: de **Zühlke labview-mcp**, que solo funciona en Windows, a
**labview-mcp-linux**, probado con **LabVIEW 2026 Community Edition para Linux**.

🇬🇧 [English version](GUIDE.md)

> **El mérito es de Zühlke.** El motor que entiende los VIs, el formato AIXML, los VIs
> auxiliares y la documentación son trabajo de
> [Zühlke labview-mcp](https://github.com/Zuehlke/labview-mcp) (MIT). Esta guía explica
> solo cómo se conectó ese trabajo con LabVIEW en Linux: unas 4 400 líneas propias frente a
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
* Tiene 51 herramientas (19 al principio, 8 más en la fase 1, §4.6, 12 en la fase 2, §4.7, 1 en la fase 3, §4.8, 7 en la fase 4, §4.9, y 4 en la fase 5, §4.10), que se agrupan así:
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
| `lvai_create_library`, `lvai_add_to_library`, `lvai_remove_from_library` | los mismos nombres sin `lvai_` |
| `lvai_move_to_folder` (en una librería) | `move_to_library_folder` |
| `lvai_lunit_add_test_method`, `lvai_run_lunit_tests` | `add_lunit_test_methods`, `run_lunit_tests` (y `create_lunit_test_class`, `lunit_method_template`) |
| `lvai_generate_caraya_test_runner`, `lvai_run_caraya_tests` | `create_caraya_runner`, `run_caraya_tests` (y `caraya_test_template`) |
| Agente `labview-doc-generator` (documentación Word) | `document_labview` (todo el agente en una herramienta) |
| `lvai_dqmh_new_module` | `create_dqmh_module` |
| `lvai_dqmh_new_event` (un evento o un lote) | `add_dqmh_events` (siempre una lista) |
| `lvai_dqmh_place_handler` | `place_dqmh_handler` |
| `lvai_dqmh_remove_event`, `lvai_dqmh_rename_event`, `lvai_dqmh_remove_do_something` | `remove_dqmh_event`, `rename_dqmh_event`, `remove_dqmh_do_something` |
| leer un módulo (varias respuestas `lvai_dqmh_*`) | `describe_dqmh_module` (sin LabVIEW) |
| (no tiene herramientas de Workers) | `list_workers_examples`, `create_workers_example`, `create_worker`, `patch_workers_linux` (§4.10) |
| Datos del módulo DQMH, pruebas unitarias, plantillas, convertir y duplicar eventos, renombrar módulos; VI Tester; métodos de clase (y las pruebas que los necesitan) | **No disponible todavía** |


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

### 4.7 Fase 2: librerías `.lvlib`, LUnit y Caraya

**Entradas con tipo en los auxiliares.** La mayoría de los auxiliares de librerías de Zühlke
reciben un `path`, un número, un booleano o un array, no solo strings. Ahora el adaptador
convierte cada uno de esos controles en una constante del mismo tipo más *Unflatten From XML*:
el servidor manda el valor como XML de LabVIEW (`<Path>`, `<I32>`, `<Boolean>`, `<Array>`,
lo escribe `_py_to_lv_xml`) y el auxiliar lo convierte de vuelta. `helpers/manifest.json`
guarda el tipo de cada entrada. Si un auxiliar tiene un indicador llamado `Output` o
`Return Code`, se renombra, porque esos nombres son del conector de RunVI.

| Función | Auxiliar(es) de Zühlke | Notas |
|---|---|---|
| Librerías | `lvai_create_library`, `lvai_add_one_to_library`, `lvai_move_to_folder_library`, `lvai_remove_one_from_library`, `lvai_set_library_description` | El mismo patrón de proyecto desechable que las clases. Al añadir un elemento también se guardan los miembros (*Save All This Library* de NI) y quedan re-enlazados. Los elementos que ahora llegan por la librería se quitan de tu `.lvproj` como texto. |
| Sacar un VI de una librería | `lvai_remove_one_from_library` | `DisconnectFromLibrary` de NI borra el enlace del propio VI, pero **el guardado de la librería lo sigue listando** (lo midió Zühlke y se repitió aquí). Así que, como en su servidor, después se quita su `<Item>` del archivo `.lvlib`, y también la carpeta que haya quedado vacía por esa llamada. El enlace del VI se comprueba en la cabecera de su archivo. |
| LUnit | `lvlu_add_test_method`, `lvlu_run_tests` | Los métodos de prueba se escriben con terminales `path` provisionales para la clase (`<Clase> In` / `<Clase> Out`); el auxiliar los cambia al tipo de la clase, añade el VI como miembro y guarda VI y clase **en ese orden**. |
| Caraya | ninguno: Zühlke genera el runner en C# | Se pasó `CarayaRunnerAixml` a Python: el runner construye la ruta de cada prueba relativa a sí mismo y llama a `Run Tests.vi` con Interactive FALSE (TRUE abre un informe modal). |

Los VIs de prueba llaman al código bajo prueba **por nombre**. pylabview busca el destino de
un `Call` junto al VI nuevo y en las carpetas de `search_dirs` (`--search`), así que una prueba
puede llamar a `Sumar.vi` o a un miembro de librería, `Utils.lvlib\3ASumar.vi`.

```mermaid
flowchart LR
    subgraph L["LUnit"]
        L1["create_lunit_test_class<br/>hija de Test Case.lvclass"] --> L2["lunit_method_template<br/>Claude escribe el AIXML"]
        L2 --> L3["add_lunit_test_methods<br/>componer, cambiar tipo, añadir miembro"]
        L3 --> L4["run_lunit_tests<br/>informe JUnit"]
    end
    subgraph C["Caraya"]
        C1["caraya_test_template<br/>Claude escribe el AIXML"] --> C2["generate_vi<br/>search_dirs"]
        C2 --> C3["create_caraya_runner"]
        C3 --> C4["run_caraya_tests<br/>informe JUnit"]
    end
```

Lo que hubo que aprender en Linux:

* **Nunca recomponer un método de prueba que ya es miembro.** El archivo nuevo no tiene el
  enlace a su clase, LabVIEW ve que clase y VI no coinciden y marca **toda la clase como
  rota** (notas de LUnit de Zühlke, §4.4; aquí también pasó). `add_lunit_test_methods` primero
  quita la entrada vieja del `.lvclass` (texto, con LabVIEW cerrado) y vuelve a añadir el
  método.
* **El error 1562 no apareció.** En Windows, Zühlke midió que una clase creada en una sesión de
  LabVIEW queda bloqueada hasta reiniciar LabVIEW. En Linux se añadieron métodos a una clase de
  prueba recién creada, en la misma sesión, varias veces. La herramienta solo reinicia y
  reintenta si de verdad recibe 1562.
* **No cerrar LabVIEW con la operación `CloseLabVIEW` de LabVIEWCLI.** Arrancó un segundo
  LabVIEW (`_LabVIEWCLI_StopService.vi`) sin `-Headless`, que abrió ventana y podía quedarse con
  el puerto. Después, el LabVIEW sin ventana que tenía el puerto 3363 dejó de contestar y
  LabVIEWCLI lanzó **un LabVIEW nuevo en cada llamada**, cada uno sin el proyecto activo (por
  eso el siguiente auxiliar devolvía 1055). Ahora el LabVIEW sin ventana se cierra con SIGTERM,
  que atiende limpiamente, y `run_cli` se detiene si el CLI lanza un LabVIEW mientras el nuestro
  está abierto: cierra las instancias sin ventana y devuelve un error claro en vez de
  acumularlas.
* **El primer arranque sin ventana después de una sesión que ejecutó LUnit o Caraya no contesta**
  en los 60 s de LabVIEWCLI (medido todas las veces). La operación no se ejecutó, así que
  `run_cli` cierra esa instancia y reintenta una vez; la llamada tarda unos 70 s en vez de 10.
* LUnit no sobrescribe un informe: escribe `informe (1).xml`. Antes de cada ejecución se borran
  el informe viejo y sus copias numeradas. El runner de Caraya devuelve el error 7002 cuando
  falla una prueba: ese es el veredicto, por eso se lee el informe JUnit.

Medido en LabVIEW 2026 Community para Linux, desde una carpeta vacía:

| Paso | Tiempo |
|---|---|
| `create_library` con descripción y dos VIs, listada en un `.lvproj` nuevo | 30 s (la primera llamada arranca LabVIEW) |
| `add_to_library`: un VI como **privado**, en una carpeta nueva | 15 s |
| `move_to_library_folder` | 12 s |
| `remove_from_library` (el VI privado; su carpeta, ya vacía, también se quita) | 12 s |
| `create_lunit_test_class` | 9 s |
| `add_lunit_test_methods`: dos métodos, uno llama a un miembro de librería | 28 s |
| `run_lunit_tests`: `tests 2, failures 0` | 10 s |
| VI de prueba Caraya con dos casos (`generate_vi`) | 8 s |
| `create_caraya_runner` | 7 s |
| `run_caraya_tests`: `tests 2, failures 0` | 9 s |
| **Total**: 41 llamadas a LabVIEW, una sola instancia de LabVIEW en todo momento | **144 s** |

Después se rompieron las dos suites a propósito: LUnit informó `Expected: 39, Actual: 38` en el
caso roto, Caraya nombró el caso que falló por su etiqueta, y las dos volvieron a verde al
restaurarlas.

### 4.8 Fase 3: documentación Word

En Windows, el plugin de Zühlke documenta el código con un **agente** (`labview-doc-generator`):
Claude sigue una receta larga, llama a una herramienta por VI, escribe un JSON de datos y
ejecuta el generador en Python de Zühlke, `generate_labview_doc.py`, que arma el `.docx` con
`python-docx`. Aquí toda la receta es una sola herramienta, `document_labview`, porque el
servidor ya es Python:

```mermaid
flowchart LR
    T[".lvlib / .lvclass /<br/>.lvproj / carpeta"] --> P["lvdoc.py<br/>estructura, ámbito,<br/>clases, padres"]
    P --> X["vi2aixml (pylabview)<br/>descripciones, terminales,<br/>despacho dinámico<br/>en paralelo, sin LabVIEW"]
    P --> I["lvmcp_print_docs.vi<br/>Print.VI To HTML<br/>una llamada a LabVIEW"]
    X --> J["JSON de datos"]
    I -- "PNG del panel de conectores + icono" --> J
    J --> G["generate_labview_doc.py<br/>(Zühlke, sin cambios)"]
    G -- "diagramas: SVG a PNG" --> C["Chrome / Chromium<br/>sin ventana"]
    G --> D[".docx"]
    D -. "pdf=true" .-> L["LibreOffice (UNO)<br/>índice actualizado, .pdf"]
```

| Paso | Zühlke (agente en Windows) | Aquí |
|---|---|---|
| Estructura y ámbito de acceso | El agente lee el XML | `lvdoc.py` con las mismas reglas: el ámbito propio de un elemento manda sobre el de su carpeta; los miembros de clase usan `NI.ClassItem.MethodScope`; un miembro de una librería o clase no pública no es público |
| Padres | Bloque `Parent Libraries` o `ParentClassLinkInfo` decodificado | Igual; un padre fuera del objetivo se dibuja como clase externa |
| Descripciones, terminales | `lvai_convert_vi_to_aixml`, una llamada por VI | `vi2aixml` sin LabVIEW, **8 VIs en paralelo**; el despacho dinámico sale de `connection="dynamic"` |
| Icono y panel de conectores | `lvdoc_print.vi` de Zühlke (método `Print.VI To HTML`), una ejecución por VI | Auxiliar propio `helpers-src/lvmcp_print_docs.xml`: el mismo método en un bucle For, **todos los VIs en una llamada a LabVIEW** |
| Descripciones que faltan | Las escribe el agente | La herramienta las lista (`withoutDescription`); Claude las escribe y vuelve a llamar con `descriptions`, y quedan marcadas como deducidas |
| Diagramas | Edge o Chrome en Windows | Chrome o Chromium en Linux (`--browser`), buscados en el `PATH` |
| Idiomas | `en`, `de` | `en`, `de` y **`es`** (las etiquetas en español se pasan en `labels`) |
| PDF | – | `pdf=true`: LibreOffice sin ventana, con su propio perfil, actualiza el índice y exporta un PDF |

Lo que se encontró:

* **`Print.VI To HTML` funciona en Linux** con LabVIEW sin ventana: `<nombre>c.png` es el
  panel de conectores con el icono dentro y los nombres de los terminales alrededor.
* El texto estándar de NI en `error in` / `error out` (con etiquetas `<B>`) es igual en todos
  los VIs; se quita de la tabla de terminales. Las demás etiquetas HTML se eliminan.
* Un terminal de clase se exporta como `ref{UDClassInst}`, sin el nombre de la clase; en un
  terminal de despacho se muestra la clase dueña.
* Leer los VIs es lo lento (pylabview, de 1 a 4 s por VI); hacer 8 exportaciones a la vez es lo
  que hace práctica una librería grande. LabVIEW imprime más o menos un VI por segundo.
* El `.docx` lleva un campo de índice real de Word. Word lo rellena al abrir el archivo;
  LibreOffice necesita *Herramientas > Actualizar > Actualizar todo*, o usa `pdf=true`.

Medido en LabVIEW 2026 Community para Linux:

| Objetivo | Resultado | Tiempo |
|---|---|---|
| `.lvproj` de demostración: una librería (2 VIs públicos, 1 privado) y dos clases con accessors, en español, con PDF | 6 páginas, 4 paneles de conectores, UML con el despacho dinámico en cursiva | 13 s |
| Solo la librería, en inglés, con una descripción dada | marcada «(derived)» | 5 s |
| Solo la clase hija, en alemán | el padre aparece como clase externa | 6 s |
| La carpeta, `include_images=false` (sin LabVIEW) | encuentra la librería dentro de la carpeta | 2 s |
| `Caraya.lvlib` de JKI en `vi.lib`: 214 VIs públicos, 179 no públicos, 34 clases, en inglés, con PDF | 100 páginas, 214 paneles de conectores, todos los títulos distintos (los nombres repetidos como `Export.vi` llevan su clase); aviso: UML al 13 %, estructura al 33 % | VIs leídos en 102 s (8 a la vez; unos 8 min uno por uno), LabVIEW imprime unos 6 min: unos 8 min en total |

Una librería grande da un documento grande: el generador de Zühlke encoge los diagramas para
que quepan en la página, y por debajo del 35 % la herramienta devuelve `warnings` sugiriendo
documentar las sub-librerías o clases por separado.

### 4.9 Fase 4: DQMH

DQMH es el framework de Delacor (se instala con VIPM). Cualquier cambio DQMH (un módulo nuevo,
un evento nuevo) lo hacen **los VIs de scripting de Delacor**, los que están detrás de sus
diálogos. Zühlke escribió **envoltorios** AIXML que llaman a esos VIs como subVIs, sin diálogo
(`lvdqmh_*_dqmh7.xml`), y midió lo que dejan sin terminar. Esta fase compone esos envoltorios en
Linux y pasa a Python la orquestación de alrededor (`lvdqmh.py` y siete herramientas en
`server.py`).

```mermaid
sequenceDiagram
    participant S as server.py
    participant LV as LabVIEW (sin ventana)
    participant D as VIs de scripting de Delacor
    participant P as tu .lvproj

    S->>LV: lvai_open_project (tu proyecto pasa a ser el proyecto ACTIVO)
    S->>LV: lvdqmh_dirty_members (rechaza si el módulo tiene cambios sin guardar)
    S->>S: VIs portadores de argumentos (un control por argumento, aixml2vi)
    S->>LV: lvdqmh_script_new_event_dqmh7 (módulo "Heater.lvlib", portadores)
    LV->>D: Event Scripter: VIs, .ctl, frame de Main.vi, botón del tester
    S->>LV: lvdqmh_wire_tester_event, lvdqmh_dirty_members save?=TRUE
    S->>LV: lvai_close_active_project (guarda el proyecto)
    S->>P: barrido: quita entradas de auxiliares o portadores que LabVIEW adoptó
    S->>LV: mcp_exec_state de Main.vi y del tester
```

| Paso | Zühlke (Windows) | Aquí |
|---|---|---|
| Construir los envoltorios | los genera LabVIEW por gRPC la primera vez que una herramienta los necesita | `build_helpers.py` los compone con pylabview buscando los VIs de Delacor en `LabVIEW/project/Delacor/DQMH`; **solo si DQMH está instalado** |
| Seis sub-envoltorios (`close_modules`, `pick_event`, `find_testers`, `lvbd_fill_unwired_inputs`, `lvbd_connect_by_names`, `lvbd_splice_by_names`) | se componen tal cual | igual, compuestos **primero y sin cambios**: los otros envoltorios los llaman por nombre con su propio conector |
| Entradas dentro de frames de un case o de bucles | se ponen por nombre con VI Server, estén donde estén | el adaptador general ahora saca ese control al diagrama raíz y añade túneles hasta donde estaba (`hoist_nested_controls`) |
| Entradas enum (`Event Type`, `Request Scoping`) | texto | XML `<EW>` para `Unflatten From XML`; las herramientas aceptan el nombre o el índice |
| Proyecto activo | el usuario lo abre con `lvai_open_file` | cada herramienta abre **tu** `.lvproj`, trabaja, guarda los miembros sucios del módulo y lo vuelve a cerrar |
| Argumentos y respuesta | lista JSON de `{name, type}` | listas `tipo.nombre`, el mismo formato que los campos de una clase (`"double.Setpoint,string.Unit"`) |
| Plan de cableado del handler | `DqmhFrameTools.Plan` (C#) | `lvdqmh.plan` (Python), mismas reglas; los campos de datos del módulo aún no |

Lo que se encontró:

* Delacor identifica un módulo por su **librería**: `Heater` responde `Module Index -1` y
  `Heater.lvlib` funciona. Quitar y renombrar nombran el evento **con** `.vi` (`Overheated.vi`);
  un evento nuevo y el nombre nuevo de un renombrado van **sin** él.
* El adaptador general pasa **todas** las entradas, así que se pierden los valores por defecto de
  los envoltorios. Las herramientas pasan explícitamente los de Zühlke (`Arg Source Class` =
  `NamedUnbundler`, `Reply Sink Class` = `NamedBundler`, `Merge Sink Class` = `Bundler`,
  `Dry Run`).
* Tras un evento quedan miembros sin guardar (`Request Events--cluster.ctl`, `Start Module.vi`,
  `Obtain Broadcast Events for Registration.vi`). El *Match Pattern* de LabVIEW no admite `|`,
  así que el módulo y su tester se guardan con dos patrones, `^Heater\.lvlib:` y
  `^Test Heater API\.vi$`; nunca se guarda nada de fuera del módulo.
* Un `.lvproj` escribe las URL relativas al **archivo**, no a su carpeta:
  `../Libraries/Heater/...` empieza quitando el nombre del archivo.
* Delacor borra los portadores después de cada evento, así que cada evento usa unos nuevos. El
  barrido del proyecto no encontró nada que quitar en estas pruebas, pero se queda: Zühlke vio en
  Windows portadores y auxiliares adoptados en el `.lvproj`.
* Un **Request and Wait for Reply** deja Main.vi roto (`Merge Errors` y `Bundle By Name` con un
  terminal sin cablear) hasta que `place_dqmh_handler` rellena el frame: el `error out` del
  handler va al campo `error` de la respuesta y a Merge Errors.
* Un **Broadcast con argumentos** deja en Main.vi una llamada suelta `#CodeNeeded` con sus
  entradas sin cablear, y DQMH 7 añade al tester un frame cuyo `Format Into String` queda sin
  cablear: los dos rotos hasta que quien escribe el módulo decida dónde se emite. Zühlke tampoco
  lo automatiza; las herramientas lo dicen en `completionNeeded`.
* **Quitar** un evento borra sus archivos pero no sus huellas: la llamada suelta del broadcast en
  Main.vi (que ahora apunta a un VI que falta), un case de eventos sin evento, el frame del
  tester. Incluso quitar un Request normal dejó roto el Main.vi y el tester de Pump, que eran
  ejecutables. Las herramientas leen Main.vi y el tester antes y después, y solo dan
  `completionNeeded` cuando se rompieron en esa llamada.
* **Renombrar** cambia el nombre de los VIs y `.ctl`, pero el frame del mensaje mantiene el
  selector viejo; `place_dqmh_handler` encuentra el frame por el nombre viejo.

Medido con LabVIEW 2026 Community para Linux y DQMH 7.1.2:

| Paso | Resultado | Tiempo |
|---|---|---|
| `create_dqmh_module` Heater, Singleton, con Do Something, proyecto vacío creado | 60 archivos; Main.vi y tester ejecutables; el `.lvproj` recibe las carpetas *Modules* y *Testers* | 108 s |
| `create_dqmh_module` Pump, sin Do Something | Main.vi y tester ejecutables | 147 s |
| `add_dqmh_events`: Request (`double.Setpoint,string.Unit`), Request and Wait for Reply (respuesta `double.Temperature`), Broadcast (`double.Temperature`) | 2 + 3 + 2 archivos nuevos, tester cableado para `Setpoint` y `Unit`; `completionNeeded` por los dos handlers, la llamada suelta del broadcast y su frame en el tester | 89 s |
| `add_dqmh_events`: Request `Set Speed` + Request and Wait for Reply `Get Speed` | Main.vi roto solo por el frame de la respuesta; tester ejecutable | 75 s |
| `place_dqmh_handler` con `dry_run` | plan: argumentos `Setpoint`, `Unit`; cadena de error en serie; aviso por una salida de más del handler | 34 s |
| `place_dqmh_handler` Set Speed y luego Get Speed | handler dentro del frame, texto `#CodeNeeded` borrado; tras Get Speed, **Main.vi ejecutable** | 46 s, 51 s |
| Un VI llamador (`generate_vi`) que llama a `Pump.lvlib:Start Module.vi`, `Synchronize Module Events.vi`, `Set Speed.vi`, `Get Speed.vi`, `Stop Module.vi` | `Speed = 1450` (el valor del handler), `timed out? = false`, sin error | `run_vi`, unos segundos |
| `remove_dqmh_event` Overheated (Broadcast) | 2 archivos borrados, librería guardada; Main.vi y tester siguen rotos (restos de Delacor) | 50 s |
| `rename_dqmh_event`, `remove_dqmh_do_something` | 2 archivos renombrados; 8 archivos de Do Something borrados; sin errores nuevos | 50 s cada uno (en la instalación limpia) |
| `describe_dqmh_module` (19 VIs de la API, sin caché) | tipo, argumentos y respuesta de cada evento, origen framework / example / user | 15 s |
| Instalación limpia: `setup.sh` en una copia nueva y después módulo Mixer, Request + Request and Wait for Reply, dos handlers, VI llamador, Remove Do Something y renombrar | 27 auxiliares (15 DQMH) en 2 min 59 s, mismo manifiesto; Main.vi y tester ejecutables en todo momento; el módulo devuelve `Rate = 3.5`; el `.lvproj` solo lista el módulo y su tester | módulo 117 s, eventos 63 s, handlers 40 s cada uno, ejecución del llamador 4 s |

Controles negativos (todos rechazados antes de cualquier scripting, salvo donde se indica): un
nombre de evento que ya existe, un nombre con `/`, un tipo de evento desconocido, un Round Trip
sin el nombre de su broadcast, una respuesta en un Request normal, un argumento `cluster`, un
módulo que el proyecto no lista, una carpeta de módulo que ya existe, un tipo de módulo
desconocido (la respuesta lista `Singleton` y `Cloneable`, leídos del catálogo de Delacor),
quitar un evento que no existe, renombrar con un nombre ya usado; y con LabVIEW: un frame que no
existe (la respuesta lista los frames), un frame que ya tiene un subVI y un handler cuya entrada
`Speed` no es un argumento del mensaje (`Count`).

### 4.10 Fase 5: Workers en Linux

Workers 5 es el framework de actores de Scarfe Controls (se instala con VIPM). El plugin de
Zühlke no tiene herramientas de Workers. En Linux el framework se instala (el núcleo y las
herramientas de desarrollo declaran `Windows NT,Linux`; el metapaquete *Workers SDK* y el *Debug
Server* son solo para Windows), pero sus herramientas fallan: *Tools > Workers > Create Example
Projects* se para con el **error 7 en `Project:Open`**.

La causa es un mismo patrón repetido en los VIs de herramientas: una constante de **texto** con
una ruta relativa de Windows, como `ProjectTemplates\Source\Workers\` o
`vi.lib\addons\_Workers\Workers.ini`, conectada a *Build Path*. En Windows, Build Path la parte
por `\`. En Linux el separador es `/`, así que todo el texto se vuelve **un solo** nombre de
archivo con barras invertidas dentro, y el archivo no se encuentra.

```mermaid
flowchart LR
    A["constante de texto<br/>'Fundamentals Sample Project\Fundamentals Sample Project.lvproj'"] --> B["Build Path"]
    B -- Windows --> C["...\Workers\Fundamentals Sample Project\....lvproj"]
    B -- Linux --> D[".../Workers/'Fundamentals Sample Project\Fun....lvproj'<br/>un solo nombre: error 7"]
```

Cuánto afecta, exportando los 1 416 VIs que instala Workers (`vi_to_aixml`, sin LabVIEW): 81
constantes de texto con barra invertida en 54 VIs. Clasificadas según a qué van conectadas:

| Tipo | Cantidad | Acción |
|---|---|---|
| Ruta relativa a Build Path, por un túnel o un Select, o en un formato de ruta (`%s\\%s.ctl`) o un patrón (`vi.lib\\addons\\_Workers`) | 74 en 45 VIs | cambiar `\` por `/` |
| Códigos de formato (`%d\n`), la `\` sola que Workers usa como separador de WID | 7 | no se tocan |
| Rutas absolutas `C:\SC\...` del PC del autor, el `.exe` del Debug Server | (constantes de ruta) | no se tocan |

De esos 45 VIs, **33 tienen contraseña** de su autor: VI Scripting responde el error 1040 al
leer su diagrama. Entre ellos están `Create new Example Project.vi`, *Create New Worker*, *Create
Launcher*, todos los que leen o escriben `Workers.ini` y `Dynamically Call Error Log.vi`, de la
librería de ejecución. No se tocan: quitar la protección de un autor no le corresponde a este
proyecto. Así que esta fase hace dos cosas:

* `create_workers_example` hace en Python lo que hace el diálogo. Los proyectos de ejemplo en
  sí están bien en Linux: los enlaces de su `.lvproj` son relativos y usan `/`, y todos los que
  salen de la carpeta del ejemplo suben a la carpeta de LabVIEW
  (`../../../../../vi.lib/addons/_Workers/Library/Workers.lvlib`). La herramienta copia la
  carpeta (`<base>/<nombre>/<nombre>.lvproj`, como el diálogo), reescribe esos enlaces como
  `/<vilib>/...` para que la copia abra desde cualquier carpeta y comprueba cada VI de
  `Launchers/`.
* `patch_workers_linux` arregla en el sitio los 12 VIs de herramientas que no tienen
  contraseña. Un auxiliar nuevo (`helpers-src/lvworkers_replace_string_constants.xml`) abre el
  VI, recorre su diagrama con *Traverse for GObjects* (clase `Constant`), lee el valor de cada
  constante como texto y escribe el valor nuevo solo donde coincide; el VI se guarda solo si
  cambió algo. El VI **nunca se recompone**: su diagrama, su icono y su protección quedan como
  estaban. Por defecto solo informa; con `apply=True` guarda antes un `.tgz` fechado de las
  cuatro carpetas de Workers.

Medido con LabVIEW 2026 Community para Linux, Workers 5.0 (núcleo 5.0.0.14, herramientas de
desarrollo 5.0.0.9):

| Paso | Resultado | Tiempo |
|---|---|---|
| `create_workers_example` Workers Fundamentals | 48 archivos, 2 enlaces reescritos, `Launcher - Worker A.vi` ejecutable | 5,0 s |
| Continuous Measurement and Logging | 79 archivos, `Launcher - UI.vi` ejecutable | 5,5 s |
| DMM HAL Demo Project | 37 archivos, 2 launchers ejecutables | 9,5 s |
| Message Pump (Worker User Library) | 27 archivos, 1 launcher ejecutable | 4,8 s |
| TCP Server and Client (Worker User Library) | 130 archivos, 5 launchers ejecutables | 25,6 s |
| `run_vi_for` 8 s sobre `Launcher - Worker A.vi` | corre, sin error; después se cierra el LabVIEW sin ventana (los workers siguen corriendo) | 8 s |
| `patch_workers_linux` en seco | 12 por arreglar, 33 protegidos, 0 fallos | 127 s (después del arreglo: 0 por arreglar, 12 ya arreglados) |
| `patch_workers_linux apply=True` | 12 VIs guardados, todos ejecutables, ninguna ruta con barra invertida; la herramienta volvió a arreglar un VI restaurado del respaldo | respaldo de 25 MB |
| `Workers Paths.vi` después del arreglo | `.../vi.lib/addons/_Workers/Templates` y `.../Library`, carpetas reales | `run_vi`, unos segundos |
| Build Path en Linux con `../../../../../ProjectTemplates/...` desde `Open Example Project.vi` | sube hasta la carpeta de LabVIEW, igual que en Windows | `run_vi` |
| Instalación limpia: `setup.sh` en una copia nueva, luego `create_workers_example` Fundamentals y el auxiliar nuevo sobre un VI protegido | 28 auxiliares construidos (uno más que en la fase 4); 48 archivos, launcher ejecutable; el auxiliar responde 1040 | setup 3 min 27 s, ejemplo 5,6 s |

Controles negativos: un ejemplo que no existe (la respuesta lista los cinco), una carpeta de
proyecto que ya existe, un nombre con `/`, una carpeta base que no existe; los códigos de formato
`%d\n`, `\n\n` y el separador de WID `\` se dejan como están. Ningún ejemplo llama a `Add Error
Log`, así que el `Dynamically Call Error Log.vi` protegido no les afecta.

**Worker nuevo (`create_worker`).** El diálogo *Create New Worker* de Workers tiene contraseña,
pero su plantilla no: `vi.lib/addons/_Workers/Templates/Worker` contiene `Worker
Template.lvclass` (hija de `Workers.lvlib:Worker.lvclass`), `Main.vi`, `Main NR.vi`,
`Initialization Data.ctl` y `Response Cases.ctl`. Todos los workers de los ejemplos de Workers
tienen un solo `Main.vi` y esos dos typedefs, así que la herramienta conserva esos y deja fuera
`Main NR.vi`. Lo que se midió al construirla:

* LabVIEW no renombra una clase que está en `vi.lib`: *Save* de `{LV.Library}` a otra ruta solo
  escribe una copia y los miembros conservan el nombre de la plantilla. Por eso primero se copia
  el archivo de la clase a una carpeta temporal junto a la nueva, con las URLs de sus miembros
  apuntando a copias a su lado.
* Los datos privados de la clase enlazan `Response Cases.ctl` por su ruta de `vi.lib`, así que
  LabVIEW carga **ese** archivo como miembro, no la copia. *Rename And Move Entire Library By
  Path.vi* de NI guardó entonces el archivo instalado de la plantilla con el nombre de la clase
  nueva, en su sitio (se restauró del respaldo de la fase). Precargar la copia no ayuda.
* Lo que funciona es la mitad de solo copia del VI de NI, en un auxiliar nuevo
  (`helpers-src/lvworkers_save_class_as.xml`): abre la clase temporal, toma la *VI Reference*
  de cada miembro desde la propia clase (esté donde LabVIEW lo haya cargado), guarda la clase en
  la ruta nueva (eso la renombra en memoria), guarda en la carpeta nueva cada miembro que existe
  en disco y se salta los datos privados embebidos. No borra nada.
* Esa primera pasada solo **copia** `Response Cases.ctl`, porque se cargó desde `vi.lib` (lo
  muestra la salida *Loaded Paths* del auxiliar), así que `Initialization Data.ctl` seguía
  enlazado al `Response Cases.ctl` de la plantilla. Se encontró en v0.6.1 al abrir en un
  LabVIEW con ventana el proyecto de un worker nuevo: *Dependency loaded from new path*.
  Guardar los miembros una segunda vez en la misma llamada no sirve (intentó escribir el
  archivo de la plantilla y la protección de solo lectura lo detuvo con el error 8). Por eso
  la herramienta ejecuta el auxiliar dos veces: la segunda sobre la clase nueva, abierta desde
  su propia carpeta (en un LabVIEW sin ventana recién abierto), y guarda cada miembro en su
  lugar.
* El *Save* final de la clase deja las URLs de los miembros apuntando a las copias temporales;
  la herramienta las reescribe como `../<archivo>` (las URLs de un `.lvclass` son relativas al
  archivo de la clase) y agrega la clase al `.lvproj` bajo *My Computer*, como listan las suyas
  los ejemplos de Workers.
* Protecciones: la carpeta de la plantilla y sus archivos quedan de solo lectura mientras
  LabVIEW trabaja (así, la ruta mala de arriba se detiene con el error 8 en vez de escribir),
  sus bytes se comparan antes y después y se reescriben si algo cambió, y la herramienta
  comprueba que cada archivo nuevo tenga como dueña a la clase nueva y que ninguno siga
  nombrando la carpeta de la plantilla (`_Workers` + `Templates`) ni la carpeta temporal.
* La prueba de ejecución usa dos auxiliares más: `lvworkers_worker_launcher.vi` carga la clase
  por ruta (*Get LV Class Default Value.vi*), la convierte a `Worker.lvclass` y llama al propio
  *Worker Launcher Template.vi* de Workers; `lvworkers_try_worker.vi` ejecuta ese launcher sin
  esperar, espera 6 s y lee su estado con la referencia de ejecución (2 = sigue corriendo, o sea
  que el Main.vi del worker está vivo). La prueba se omite si hay un LabVIEW con ventana abierto,
  porque el worker se quedaría corriendo en él.

```mermaid
flowchart TD
    V["comprobaciones: Workers instalado, nombre válido,<br/>el proyecto existe, carpeta y clase nuevas"] --> S["copia la clase plantilla y sus miembros<br/>a una carpeta temporal fuera de vi.lib"]
    S --> R["carpeta de la plantilla en solo lectura;<br/>se guardan sus bytes para comparar"]
    R --> H["lvworkers_save_class_as.vi:<br/>la clase se guarda con el nombre nuevo,<br/>cada miembro cargado se guarda en la carpeta nueva"]
    H --> U["URLs de los miembros reescritas como ../archivo,<br/>carpeta temporal borrada"]
    U --> H2["segunda pasada: la clase nueva se abre desde su carpeta,<br/>cada miembro se guarda en su lugar"]
    H2 --> O{"¿cada archivo es de la clase nueva,<br/>sin enlaces a la plantilla?"}
    O -- "no" --> X["se borra la carpeta nueva, error:<br/>cierra LabVIEW sin guardar y repite"]
    O -- "sí" --> P["clase agregada al .lvproj<br/>bajo My Computer"]
    P --> C["check_vi de Main.vi"] --> T["prueba de ejecución: el launcher arranca el worker<br/>como Head Worker, ¿sigue corriendo a los 6 s?"]
    T --> B["plantilla comparada byte a byte,<br/>se reescribe si algo cambió"]
```

| Paso | Resultado | Tiempo |
|---|---|---|
| `create_worker` *Sensor Temperatura* en una copia de Workers Fundamentals | clase y 3 miembros en `Workers/Sensor Temperatura/`, cada archivo a nombre de la clase nueva, el proyecto la lista, Main.vi ejecutable, plantilla sin cambios | 9,3 s |
| Clase cargada de nuevo: rutas de los miembros según LabVIEW | los 3 desde la carpeta nueva; ningún VI de `Worker Template` en memoria | `run_vi` |
| Worker nuevo arrancado como Head Worker con el launcher plantilla de Workers | el launcher sigue corriendo a los 6 s, sin error | 6 s |
| `create_worker` *Sensor Presion* con la prueba de ejecución | `runTest.ok`, el launcher en *Run top level* a los 6 s, plantilla sin cambios | 18,6 s |
| v0.6.2, proyecto con un worker de v0.6.1 abierto en un LabVIEW con ventana | *Dependency loaded from new path*; `Initialization Data.ctl` enlazaba la plantilla (la comprobación nueva lo detecta) | — |
| v0.6.2 `create_worker` *Sensor Presion*, sin ventana, dos pasadas | sin enlaces a la plantilla, `runTest.ok`, plantilla sin cambios | 45 s |
| ese proyecto abierto en el LabVIEW con ventana | sin aviso, proyecto sin cambios, Main.vi ejecutable | — |
| v0.6.2 `create_worker` *Sensor Flujo* a través del LabVIEW con ventana | sin enlaces a la plantilla, Main.vi ejecutable, plantilla sin cambios | 14,4 s |

Controles negativos: una ruta de clase que no existe (el launcher termina: *Idle*), una carpeta
de worker que ya existe (también un worker existente como `Worker A`), un nombre con `/`, un
proyecto que no existe.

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
* Opcional: DQMH 7.x con VIPM, instalado **antes** de `setup.sh` (o vuelve a ejecutarlo
  después), para las herramientas DQMH.
* Opcional: Workers 5 con VIPM (*Workers Framework Core* y *Workers Development Tools*; el
  metapaquete SDK y el Debug Server son solo para Windows), para las herramientas de Workers.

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
* «Documenta `Calc.lvlib` en español, con PDF». Usa `document_labview`, y una segunda
  llamada con `descriptions` si a algunos VIs les falta la descripción.
* «En `~/App/App.lvproj`, crea un módulo DQMH Pump con una petición Set Speed (double Speed)
  y una petición con respuesta Get Speed que devuelva la velocidad». Usa
  `create_dqmh_module`, `add_dqmh_events`, `generate_vi` para los dos handlers,
  `place_dqmh_handler` y `check_vi` de Main.vi.
* «Crea el ejemplo Workers Fundamentals en `~/Documents/LabVIEW`». Usa
  `create_workers_example`. «Agrega un worker llamado Sensor a `~/App/App.lvproj`». Usa
  `create_worker`. «Arregla las herramientas de Workers para Linux». Usa
  `patch_workers_linux`, primero en seco.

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
| La primera llamada después de `close_labview` tarda unos 70 s | Tras una sesión que ejecutó LUnit o Caraya, el siguiente LabVIEW sin ventana no contesta la primera vez (medido). `run_cli` lo cierra y reintenta una vez solo |
| `-350001` "el LabVIEW sin ventana dejó de responder" | LabVIEWCLI arrancó un segundo LabVIEW porque el nuestro no contestaba. Se cerraron las instancias sin ventana; repite la llamada |
| `document_labview`: "hace falta Google Chrome o Chromium" | Instala Chrome o Chromium; los diagramas los dibuja un navegador sin ventana |
| `document_labview`: el índice sale vacío | Es normal en LibreOffice: *Herramientas > Actualizar > Actualizar todo*, o usa `pdf=true`. Word lo rellena al abrir |
| Herramienta DQMH: "DQMH no está disponible" | DQMH no está instalado, o se instaló después de `setup.sh`. Instálalo con VIPM y vuelve a ejecutar `./setup.sh` |
| Herramienta DQMH: "el módulo tiene cambios sin guardar" | Un VI del módulo tiene cambios sin guardar (a menudo en tu LabVIEW con ventana). Guárdalo o descártalo y repite |
| `place_dqmh_handler`: "los nombres del handler no casan" | `problems` lista cada entrada del handler que no es un argumento y cada campo de respuesta sin una salida con ese nombre. Cambia los nombres de los controles e indicadores del handler |
| Main.vi o el tester rotos tras `add_dqmh_events` o `remove_dqmh_event` | Lee `completionNeeded`: falta poner un handler, falta emitir un broadcast o hay que borrar restos de Delacor (§4.9) |
| Workers *Create New Worker*: error 7 | La misma causa, VI con contraseña. Usa `create_worker` (§4.10) |
| Workers *Create Example Projects*: error 7 en `Project:Open` | Workers arma la ruta con texto y `\`, y ese VI tiene contraseña. Usa `create_workers_example` (§4.10) |
| `patch_workers_linux`: VIs en `protected` | Error 1040: su autor los protegió con contraseña. Se dejan como están; avisa a Scarfe Controls |
| Un método de prueba o la clase dicen "Refers to a broken LabVIEW class" | Se recompuso un VI miembro fuera de `add_lunit_test_methods`. Vuelve a ejecutar `add_lunit_test_methods` para ese método |

## 9. Limitaciones

* **Editar es regenerar.** Se conserva el icono (`keep_icon`) y LabVIEW puede ordenar el
  diagrama nuevo (`tidy_diagram`), pero se pierden la disposición y las decoraciones hechas a
  mano. Siempre se crea una copia `.bak-<fecha>`. Usa git.
* DQMH (§4.9): Delacor deja trabajo sin terminar tras un Broadcast con argumentos, al quitar y
  al renombrar, y las herramientas lo informan como `completionNeeded`. Aún no están portados los
  campos de datos del módulo, las pruebas unitarias, las plantillas, convertir o duplicar
  eventos, los helper loops, el tester RT ni renombrar o duplicar un módulo.
* Workers (§4.10): 33 de los 45 VIs de herramientas que arman rutas de Windows tienen
  contraseña y no se arreglan, así que *Create Example Projects*, *Create New Worker*, *Create
  Launcher*, los ajustes de `Workers.ini` y el Error Log siguen fallando en Linux. Los ejemplos
  funcionan con `create_workers_example` y los workers nuevos con `create_worker`; agregar
  mensajes y subWorkers a un worker sigue siendo a mano.
* Todavía no hay soporte para:
  * VIs miembro con terminales de clase (métodos, overrides) y, por tanto, pruebas LUnit o
    Caraya de accessors de clases (la ruta de Zühlke con *placeholders* y *swap*);
  * VI Tester.
* `add_to_library` no re-enlaza los VIs de fuera de la librería que llaman a lo que se metió;
  ábrelos y guárdalos después.

  Los auxiliares de Zühlke para todo eso existen; cada uno es una entrada más en `GENERIC` y
  su herramienta.
* VI Server con acceso `+*` expone LabVIEW a la red. Limítalo a localhost (ver §5).
