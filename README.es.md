# labview-mcp-linux

**El [labview-mcp](https://github.com/Zuehlke/labview-mcp) de Zühlke, funcionando en
Linux con LabVIEW 2026 Community Edition.**

Con él, Claude Code puede leer, crear, verificar y ejecutar VIs de LabVIEW en Linux.

🇬🇧 [English version](README.md) · 📘 [Guía del port](docs/GUIA-CAMBIOS.md) ·
📘 [Porting guide](docs/GUIDE.md)

---

## El mérito es de Zühlke

Esto **no** es una herramienta nueva de IA para LabVIEW. Es la **demostración** de que
una herramienta que ya existe también funciona en Linux.

Casi todo el trabajo es de **[Zühlke Engineering](https://github.com/Zuehlke/labview-mcp)**,
con licencia MIT:

* el motor pylabview, que lee y compone VIs (VI ⇄ texto AIXML);
* la investigación del formato AIXML;
* los VIs auxiliares, las plantillas, el *lint* y la documentación.

Su plugin solo funciona oficialmente en **Windows**: el servidor es un ejecutable .NET y
se comunica con LabVIEW mediante un add-on gRPC de Windows.

Este repositorio solo añade un **puente fino para Linux**:

* son **≈ 4 800 líneas** de Python y shell;
* usa **sin modificar** el motor de Zühlke, que tiene **≈ 57 000 líneas** de Python;
* cambia la capa exclusiva de Windows por `LabVIEWCLI`, la herramienta de línea de
  comandos de NI;
* demuestra que funciona en **Linux con LabVIEW 2026 Community Edition**.

| | Autor |
|---|---|
| Motor pylabview (`vi2aixml`, `aixml2vi`), catálogo de *parts*, documentación AIXML, plantillas y *lint* | **Zühlke** (basado en [mefistotelis/pylabview](https://github.com/mefistotelis/pylabview)) |
| Los VIs auxiliares (ejecutar, estado, clases, interfaces, accessors, librerías, LUnit, iconos, ordenar diagrama, ejecutar N ms), la forma de las pruebas LUnit y Caraya y su runner, y el orden de pasos que necesitan (proyecto desechable, VI portador de campos, verificar en el archivo) | **Zühlke** |
| La documentación Word: el generador `generate_labview_doc.py` (maquetación, diagramas de estructura y UML, `.docx`) y la receta detrás (reglas de ámbito, padres, despacho dinámico desde la exportación, icono y panel de conectores con `Print.VI To HTML`) | **Zühlke** |
| DQMH: los envoltorios de los VIs de scripting de Delacor (módulo nuevo, eventos, cableado del tester, poner un handler en un frame de mensaje), las reglas de los tipos de evento, el plan que cablea un handler por nombre y las mediciones de lo que Delacor deja sin terminar | **Zühlke** |
| El scripting de DQMH en sí (plantillas, Event Scripter) | **Delacor** (DQMH 7.x, lo instalas tú con VIPM) |
| El framework Workers 5, sus herramientas y sus proyectos de ejemplo | **Scarfe Controls** (lo instalas tú con VIPM) |
| Servidor MCP para Linux, puente con LabVIEWCLI, adaptador general de los auxiliares a `RunVI` (ahora también saca controles de dentro de estructuras), paso de la orquestación a Python (incluido el agente de documentación, como una sola herramienta, y las herramientas DQMH), las herramientas de Workers (ejemplos, worker nuevo desde la plantilla y arreglo de rutas para Linux; el plugin de Zühlke no tiene), exportación a PDF con LibreOffice e instalador | este repositorio |

El motor **no se redistribuye aquí**. `setup.sh` lo descarga del release oficial de
Zühlke, fijado en la versión v3.3.6. Si Zühlke publica soporte oficial para Linux, usa
el suyo.

Este proyecto no está afiliado a Zühlke ni a NI. LabVIEW es una marca de National
Instruments (Emerson).

---

## Cómo funciona

```mermaid
flowchart LR
    C["Claude Code"] -- "MCP (stdio)" --> S["server.py<br/>51 herramientas"]

    subgraph Z["Zühlke labview-mcp v3.3.6 - sin cambios, MIT"]
        E["motor pylabview<br/>vi2aixml / aixml2vi"]
        D["referencia AIXML,<br/>plantillas, lint"]
    end

    subgraph B["Este repositorio - puente Linux"]
        L["lvenv.py<br/>llamadas a LabVIEWCLI"]
        H["helpers/*.vi<br/>auxiliares para RunVI"]
    end

    S -- "solo texto, sin LabVIEW" --> E
    S --> D
    S -- "verificar / ejecutar / compilar" --> L
    L -- "VI Server :3363 (localhost)" --> LV["LabVIEW 2026 Community<br/>sin ventana, Linux"]
    LV -- "llama" --> H
    H -- "asigna entradas, ejecuta, lee indicadores" --> VI["tu VI"]
```

Qué pasa cuando Claude ejecuta un VI:

```mermaid
sequenceDiagram
    participant C as Claude
    participant S as server.py
    participant CLI as LabVIEWCLI
    participant LV as LabVIEW (sin ventana)
    participant H as mcp_run_and_read.vi
    participant V as tu VI

    C->>S: run_vi(ruta, {"a": "40", "b": "2"})
    S->>CLI: RunVI del auxiliar, Inputs = [ruta, nombres, valores]
    CLI->>LV: VI Server :3363 (arranca LabVIEW la primera vez)
    LV->>H: llamada por referencia (conector 4815)
    H->>V: asigna controles por nombre y ejecuta
    V-->>H: valores de los indicadores
    H-->>CLI: Output = XML de valores + XML de error, Return Code
    CLI-->>S: salida (a un archivo, no a una tubería)
    S-->>C: {"ok": true, "values": {"a+b": 42.0}}
```

Cómo crea Claude un VI nuevo:

```mermaid
flowchart TD
    A["Claude escribe el AIXML"] --> B{"lint_aixml"}
    B -- "avisos" --> A
    B -- "ok" --> G["generate_vi<br/>compositor de Zühlke, aixml2vi"]
    G --> K["copia .bak-fecha<br/>si el VI ya existía"]
    K --> X{"check_vi<br/>mcp_exec_state.vi"}
    X -- "roto: lista de errores" --> A
    X -- "ejecutable" --> R["run_vi<br/>verifica el resultado"]
```

Cómo crea Claude clases LVOOP (fase 1):

```mermaid
flowchart TD
    I["create_interface<br/>opcional"] --> C["create_class<br/>campos 'tipo.nombre=valor',<br/>clase padre, interfaces, proyecto"]
    C --> A["create_accessors<br/>VIs de lectura / escritura por campo"]
    A --> D["describe_class<br/>lee el .lvclass sin LabVIEW"]
    C -. "cambiar interfaces después" .-> S["set_class_interfaces"]
    A -. "VIs que usan la clase" .-> G["generate_vi + run_vi_for<br/>VIs que no terminan: corre N ms,<br/>pulsa botones, lee y aborta"]
```

Cómo organiza Claude librerías y las prueba (fase 2):

```mermaid
flowchart TD
    L["create_library<br/>descripción, elementos, proyecto"] --> M["add_to_library / move_to_library_folder /<br/>remove_from_library, ámbito privado"]
    M --> T{"¿Qué framework de pruebas?"}
    T -- "LUnit" --> U1["create_lunit_test_class"] --> U2["lunit_method_template"] --> U3["un AIXML por método<br/>add_lunit_test_methods"] --> U4["run_lunit_tests"]
    T -- "Caraya" --> K1["caraya_test_template"] --> K2["generate_vi"] --> K3["create_caraya_runner"] --> K4["run_caraya_tests<br/>veredicto = informe JUnit"]
    U4 --> N["romper un caso a propósito:<br/>la prueba debe fallar"]
    K4 --> N
```

Cómo escribe Claude documentación Word (fase 3, una sola herramienta):

```mermaid
flowchart TD
    T["document_labview<br/>.lvlib, .lvclass, .lvproj o carpeta"] --> P["estructura, ámbito de acceso, clases;<br/>LabVIEW imprime iconos y paneles de conectores"]
    P --> Q{"¿VIs sin descripción?"}
    Q -- "sí: withoutDescription" --> W["Claude escribe 1-2 frases neutras por VI<br/>marcadas como derivadas"] --> T
    Q -- "no" --> D["Word .docx: diagramas de estructura y UML,<br/>índice, una sección por VI público"]
    D -. "pdf=true" .-> F["PDF con LibreOffice"]
```

Cómo construye Claude un módulo DQMH (fase 4; el scripting de Delacor trabaja sobre **tu** proyecto,
que se abre como proyecto activo y se vuelve a cerrar en cada llamada):

```mermaid
flowchart TD
    M["create_dqmh_module<br/>plantilla de Delacor, carpetas Modules / Testers"] --> E["add_dqmh_events<br/>VIs portadores de argumentos, Event Scripter,<br/>tester cableado, miembros guardados"]
    E --> W["Claude escribe un VI handler por petición<br/>entradas = argumentos, salidas = campos de respuesta<br/>generate_vi + run_vi"]
    W --> P{"place_dqmh_handler<br/>dry_run: plan de cableado por nombre"}
    P -- "los nombres no casan" --> W
    P -- "plan correcto" --> F["handler en el frame del mensaje,<br/>texto #35;CodeNeeded borrado, Main.vi guardado"]
    F --> R["check_vi de Main.vi y ejecutar el módulo<br/>desde un VI llamador con run_vi"]
```

Workers 5 en Linux. Su propio diálogo *Create Example Projects* falla con el error 7 porque
arma las rutas con texto y separadores de Windows (`ProjectTemplates\Source\Workers\...`); en
Linux, Build Path toma todo ese texto como un solo nombre de archivo. `create_workers_example`
hace lo mismo en Python: copia el ejemplo, reescribe los enlaces del proyecto que salen de la
carpeta (`../../../../../vi.lib/...`) como `/<vilib>/...` y comprueba cada VI launcher.
`patch_workers_linux` cambia `\` por `/` en el sitio, con VI Scripting, en las constantes de
ruta de los VIs de herramientas de Workers que **no** tienen contraseña (12 de 45), después de
un respaldo fechado. *Create New Worker* también tiene contraseña, así que `create_worker` arma
el worker con la propia plantilla de Workers (`vi.lib/addons/_Workers/Templates/Worker`): guarda
una copia de la clase plantilla con el nombre nuevo, la agrega a tu proyecto y la arranca 6 s
para demostrar que su Main.vi corre. La plantilla instalada queda de solo lectura mientras
LabVIEW trabaja y se compara byte a byte antes y después.

Qué usar para Workers 5 en Linux (fase 5):

```mermaid
flowchart TD
    Q{"¿Qué quieres hacer?"}
    Q -- "ver o copiar un ejemplo" --> L["list_workers_examples"] --> E["create_workers_example<br/>copia, arregla enlaces, comprueba launchers"] --> R["abre el .lvproj y ejecuta el VI de entrada"]
    Q -- "un worker nuevo en mi proyecto" --> W["create_worker<br/>clase desde la plantilla de Workers,<br/>agregada al .lvproj, arrancada 6 s"] --> M["abre Main.vi y agrega tus casos de mensajes"]
    Q -- "arreglar las herramientas de Workers" --> P["patch_workers_linux<br/>primero en seco, respaldo fechado"] --> X["12 VIs parcheados;<br/>33 con contraseña, sin tocar"]
    Q -. "no usar" .-> N["Tools - Workers - Create Example Projects /<br/>Create New Worker: error 7 en Linux"]:::bad
    classDef bad fill:#fbe9e7,stroke:#b3261e,color:#5c0f0a
```

## Instalación rápida

Requisitos:

* Linux x86_64. Se probó en Linux Mint 22, que está basado en Ubuntu 24.04.
* LabVIEW 2026 para Linux, Community o Professional, con los ejemplos y el paquete
  `ni-labview-command-line-interface`.
* Python ≥ 3.10, `curl` y `unzip`.
* Para la documentación Word: Google Chrome o Chromium (dibuja los diagramas); LibreOffice
  solo para el PDF opcional.
* Para DQMH: DQMH 7.x instalado con VIPM antes de `setup.sh` (los auxiliares DQMH solo se
  construyen si encuentra DQMH).
* Para Workers: Workers 5 instalado con VIPM. En Linux instala *Workers Framework Core* y
  *Workers Development Tools*; el metapaquete *Workers SDK* y el *Debug Server* son solo para
  Windows.
* Claude Code.

```bash
git clone https://github.com/jesusvillar79/labview-mcp-linux.git ~/labview-mcp-linux
cd ~/labview-mcp-linux
./setup.sh --register    # descarga el motor, crea .venv, genera helpers y registra el MCP
claude mcp list          # labview-linux ... ✔ Connected
```

Activa VI Server y VI Scripting en `~/natinst/.config/LabVIEW-2026/labview.conf`:

```ini
server.tcp.enabled=True
server.tcp.access="+127.0.0.1:+localhost"
server.viscripting.showScriptingOperationsInEditor=True
```

Si tienes instalado el plugin de Zühlke en Linux, desactívalo: su servidor de Windows no
puede arrancar en Linux.

```bash
claude plugin disable labview-mcp@zuehlke-labview
```

## Herramientas

| Herramienta | Qué hace | ¿LabVIEW? |
|---|---|---|
| `lv_status` | Muestra el estado del entorno | no |
| `vi_to_aixml` | Convierte un VI en texto AIXML | no |
| `vi_terminals` | Lista las entradas y salidas del VI y su posición en el conector | no |
| `lint_aixml` | Revisa el AIXML antes de componer el VI | no |
| `generate_vi` | Convierte el AIXML en `.vi`, guarda una copia `.bak-<fecha>`, **conserva el icono** del VI que ya existía, opcionalmente ordena el diagrama, y verifica el resultado | sí |
| `tidy_diagram` | Ordena el diagrama con el *Clean Up Diagram* de LabVIEW | sí |
| `check_vi` | Dice si el VI es ejecutable y qué errores tiene | sí |
| `run_vi` | Ejecuta el VI con las entradas indicadas y devuelve los indicadores | sí |
| `run_vi_for` | Ejecuta un VI que **no termina solo** (bucle de eventos o de sondeo) durante N ms, puede pulsar botones con `signals`, lee todos los controles e indicadores y lo aborta | sí |
| `find_examples`, `find_vilib` | Busca ejemplos de NI y VIs de `vi.lib` | no |
| `node_usage`, `warm_example_cache` | Da los nombres exactos de los terminales a partir de los ejemplos de NI | no |
| `list_skeletons`, `get_skeleton` | Plantillas AIXML probadas (de Zühlke) | no |
| `aixml_reference` | Referencia del formato AIXML, por secciones (de Zühlke) | no |
| `describe_project` | Muestra el contenido de un `.lvproj` | no |
| `create_class` | Crea un `.lvclass` con campos de private data, clase padre e interfaces, con el proveedor de clases de NI; se verifica en el archivo | sí |
| `create_interface` | Crea una interfaz LabVIEW | sí |
| `set_class_interfaces` | Cambia las interfaces que implementa una clase existente | sí |
| `create_accessors` | VIs accessor de lectura/escritura de cada campo, con el asistente de LabVIEW | sí |
| `describe_class` | Lee un `.lvclass`: clase o interfaz, padres, miembros, campos y tipos | no |
| `close_project` | Guarda y cierra el proyecto activo en LabVIEW | sí |
| `create_library` | Crea una `.lvlib` con `Library.Create` de NI, con descripción y con VIs/clases existentes dentro; la lista en tu `.lvproj` | sí |
| `add_to_library` | Mete VIs, controles o clases existentes en una librería, opcionalmente en una carpeta virtual y como **privados** | sí |
| `move_to_library_folder` | Mueve miembros de la librería a una carpeta virtual (la crea si no existe) | sí |
| `remove_from_library` | Saca VIs de una librería; los archivos se quedan | sí |
| `describe_library` | Lee una `.lvlib`: descripción, carpetas, miembros, public/private | no |
| `create_lunit_test_class` | Crea la clase de casos de prueba LUnit (hija de `Test Case.lvclass` de LUnit) | sí |
| `lunit_method_template` | Plantilla AIXML de un método de prueba LUnit | no |
| `add_lunit_test_methods` | Convierte AIXML en métodos de prueba de la clase (componer, cambiar los terminales a la clase, añadir como miembros, comprobar) | sí |
| `run_lunit_tests` | Ejecuta una suite LUnit y devuelve el informe JUnit caso por caso (Expected/Actual si falla) | sí |
| `caraya_test_template` | Plantilla AIXML de un VI de prueba Caraya | no |
| `create_caraya_runner` | Genera el VI runner de una suite Caraya (rutas de las pruebas relativas al runner) | sí |
| `run_caraya_tests` | Ejecuta el runner y devuelve el informe JUnit por suite y caso | sí |
| `create_dqmh_module` | Módulo **DQMH 7** nuevo (Singleton o Cloneable) con el scripting de Delacor; queda en tu `.lvproj` (se crea si no existe); se verifica que Main.vi y el tester sean ejecutables | sí |
| `add_dqmh_events` | Añade eventos Request, Broadcast, Request and Wait for Reply o Round Trip, con argumentos y respuesta como listas `tipo.nombre`; cablea el tester; dice lo que queda pendiente (`completionNeeded`) | sí |
| `place_dqmh_handler` | Pone tu VI handler en el frame del evento dentro de Main.vi y lo cablea **por nombre** (argumentos, campos de respuesta, cadena de error); `dry_run` enseña el plan | sí |
| `remove_dqmh_event`, `rename_dqmh_event`, `remove_dqmh_do_something` | Quitar y renombrar de Delacor y *Remove Do Something*, con el estado de Main.vi y del tester antes y después | sí |
| `describe_dqmh_module` | Lee un módulo DQMH: tipo, peticiones y broadcasts con argumentos y respuesta, del framework o tuyos | no |
| `list_workers_examples` | Lista los proyectos de ejemplo de Workers 5 (3 proyectos de muestra y 2 de la Worker User Library) y si están instalados | no |
| `create_workers_example` | Crea un proyecto de ejemplo de Workers en tu carpeta (lo que hace el diálogo de Workers, que en Linux falla); enlaces corregidos y cada VI launcher comprobado | sí |
| `create_worker` | Crea un worker nuevo (clase hija de `Worker.lvclass`, Main.vi, Initialization Data, Response Cases) en tu proyecto a partir de la plantilla de Workers, lo que hace *Create New Worker* de Workers; Main.vi comprobado y arrancado 6 s | sí |
| `patch_workers_linux` | Arregla los VIs de herramientas de Workers que arman rutas de Windows con texto; por defecto solo informa, respaldo fechado antes de cambiar nada; los VIs con contraseña se listan y no se tocan | sí |
| `document_labview` | **Documentación Word** (`.docx`) de una `.lvlib`, `.lvclass`, `.lvproj` o carpeta: diagrama de estructura con el ámbito de acceso, diagrama UML de clases, índice y una sección por VI público con el icono y el panel de conectores dibujados por LabVIEW, su descripción y la tabla de terminales. En inglés, español o alemán; PDF opcional | opcional |
| `mass_compile` | Compila una carpeta | sí |
| `run_vi_analyzer` | Ejecuta VI Analyzer, si está instalado | sí |
| `run_unit_tests` | Ejecuta las pruebas de Unit Test Framework y genera un informe JUnit | sí |
| `close_labview` | Cierra el LabVIEW sin ventana | sí |

## LabVIEW Community Edition

Todo se desarrolló y probó con **LabVIEW 2026 Community (64-bit) para Linux**, versión
26.3.1. En ese paquete, `labview` es un enlace a `labviewcommunity`.

* LabVIEWCLI, el modo sin ventana, VI Server y VI Scripting funcionan en Community.
* Community es gratuita **solo para uso no comercial**. Con una licencia Professional
  todo funciona igual.
* Si un VI tiene errores, Community añade el aviso *"The full development version of
  LabVIEW is required to fix the errors"*. Es solo un aviso: `check_vi` devuelve igual
  la lista real de errores.

## Limitaciones respecto al plugin de Windows

* **Editar un VI es regenerarlo.** Ahora se conserva el icono y LabVIEW puede ordenar el
  diagrama nuevo, pero no se mantiene la disposición ni las decoraciones que hiciste a mano.
  Siempre se guarda una copia `.bak-<fecha>`; conviene usar git.
* **Todavía no:** pruebas VI Tester y métodos (VIs miembro con
  terminales de clase); por eso las pruebas LUnit/Caraya de **accessors de clases** (la ruta de
  Zühlke con *placeholders* y *swap*) aún no están portadas. Las pruebas de VIs normales y de
  miembros de librerías sí funcionan. Los auxiliares de Zühlke para todo eso existen y se pueden
  añadir con el mismo adaptador general (`build_helpers.py`, `GENERIC`).
* `add_to_library` no re-enlaza los VIs de **fuera** de la librería que llaman a lo que metiste:
  ábrelos y guárdalos después (el plugin de Zühlke sí hace ese paso).
* En Windows, LUnit puede dar el error 1562 (clase bloqueada) hasta reiniciar LabVIEW. En Linux
  no pasó; `add_lunit_test_methods` reinicia el LabVIEW sin ventana solo si aparece.
* Documentación Word: las definiciones de tipo (`.ctl`) se listan pero no se documentan una por
  una, y no se dibuja el icono de la propia librería (igual que en Zühlke). Las descripciones que
  faltan se informan y Claude puede dárselas en una segunda llamada; el documento las marca como
  deducidas.
* DQMH: el scripting de Delacor no termina todo, y las herramientas lo informan como
  `completionNeeded` en vez de esconderlo (Zühlke midió lo mismo en Windows). Un Broadcast con
  argumentos deja una llamada suelta en Main.vi y un nodo sin cablear en el tester, los dos rotos
  hasta que decidas dónde lo emite el módulo. **Quitar** un evento deja restos en Main.vi y en el
  tester. **Renombrar** mantiene el nombre viejo en el frame del mensaje. Los campos de datos del
  módulo, las pruebas unitarias, las plantillas y renombrar o duplicar módulos aún no están
  portados.
* Workers: 33 de los 45 VIs de Workers que arman rutas de Windows tienen contraseña de su
  autor, y `patch_workers_linux` no los toca. En Linux, *Create Example Projects*, *Create New
  Worker*, *Create Launcher*, los ajustes de `Workers.ini` y el **Error Log** (`Add Error Log`,
  en la librería de ejecución) siguen fallando hasta que Scarfe Controls los arregle. Los
  ejemplos no usan el Error Log; para ellos usa `create_workers_example`, y para un worker
  nuevo `create_worker`.
* Si ya tienes LabVIEW abierto con ventana, también escucha en el puerto 3363 y las
  herramientas usarán esa instancia.

## Estructura del repositorio

```
server.py          servidor MCP (51 herramientas)
lvenv.py           rutas, ejecución del motor, envoltorio de LabVIEWCLI
lvclass.py         archivos .lvproj / .lvclass / .lvlib sin LabVIEW (proyectos, portador de campos, lectores)
lvdoc.py           datos de la documentación Word: estructura, ámbito, clases, VIs (port del agente de Zühlke)
lvdqmh.py          DQMH sin LabVIEW: nombres, reglas de eventos, plan de cableado del handler, lector de módulos
lvworkers.py       Workers 5: catálogo y copia de ejemplos, reescritura de enlaces, regla de rutas de Linux, respaldo, worker nuevo desde la plantilla
docx2pdf_lo.py     .docx -> PDF con LibreOffice, con el índice actualizado
build_helpers.py   adapta los VIs auxiliares de Zühlke al panel de conectores de RunVI (adaptador general)
helpers-src/       AIXML de los VIs auxiliares propios de este proyecto (impresión de documentación por lotes;
                   para Workers: reemplazo de constantes de texto, copia de una clase con otro nombre,
                   launcher de prueba y prueba de ejecución de un worker nuevo)
setup.sh           instalador (descarga el motor de Zühlke en engine/)
vendor/            AIXML original de los VIs auxiliares de Zühlke + su licencia MIT
test/              VIs de muestra: suma, estadística y un VI roto a propósito
docs/              guía del port (EN / ES)
```

## Licencia

MIT; ver [LICENSE](LICENSE). Las partes de Zühlke tienen su propia licencia MIT; ver
[vendor/LICENSE-labview-mcp](vendor/LICENSE-labview-mcp).
