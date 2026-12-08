# labview-mcp-linux

**Zühlke's [labview-mcp](https://github.com/Zuehlke/labview-mcp), running on Linux with
LabVIEW 2026 Community Edition.**

Claude Code can read, generate, check and run LabVIEW VIs on a Linux machine.

🇪🇸 [Versión en español](README.es.md) · 📘 [Porting guide](docs/GUIDE.md) ·
📘 [Guía del port](docs/GUIA-CAMBIOS.md)

---

## Credit where it's due

This is **not** a new LabVIEW AI toolkit. It is a proof that an existing one also works
on Linux.

Nearly all of the work is by **[Zühlke Engineering](https://github.com/Zuehlke/labview-mcp)**
(MIT licence):

* the pylabview VI reader and composer, which converts VI ⇄ AIXML text;
* the research into the AIXML format;
* the helper VIs, the AIXML skeletons, the linter and the reference documentation.

Their plugin officially supports **Windows only**, because its server is a .NET
executable that talks to LabVIEW through a Windows gRPC add-on.

This repository adds only a **thin Linux bridge**:

* **≈ 4,800 lines** of Python and shell;
* Zühlke's engine has **≈ 57 000 lines** of Python, and this repository uses it
  **unchanged**;
* the bridge replaces the Windows-only layer with NI's own `LabVIEWCLI`;
* the result is a working setup on **Linux + LabVIEW 2026 Community Edition**.

| | Author |
|---|---|
| pylabview engine (`vi2aixml`, `aixml2vi`), parts catalogue, AIXML docs, skeletons, lint | **Zühlke** (built on [mefistotelis/pylabview](https://github.com/mefistotelis/pylabview)) |
| The helper VIs (run, exec state, classes, interfaces, accessors, libraries, LUnit, icons, diagram clean-up, run-for-N-ms), the LUnit and Caraya test shapes and runner, and the order of steps they need (throwaway project, field carrier VI, verify from the file) | **Zühlke** |
| The Word documentation: the generator `generate_labview_doc.py` (layout, structure and UML diagrams, `.docx`) and the recipe behind it (scope rules, parents, dynamic dispatch from the export, icon and connector pane through `Print.VI To HTML`) | **Zühlke** |
| DQMH: the wrappers around Delacor's scripting VIs (new module, events, tester wiring, placing a handler in a message frame), the rules for event types and the plan that wires a handler by name, and the measurements of what Delacor leaves unfinished | **Zühlke** |
| The DQMH scripting itself (templates, Event Scripter) | **Delacor** (DQMH 7.x, installed by you through VIPM) |
| The Workers 5 framework, its tools and its example projects | **Scarfe Controls** (installed by you through VIPM) |
| MCP server for Linux, LabVIEWCLI bridge, generic adapter of the helpers to `RunVI` (now also moving controls out of structures), Python port of the orchestration (including the documentation agent, as one tool, and the DQMH tools), the Workers tools (examples, new worker from the template and Linux path fix; Zühlke's plugin has none), PDF export through LibreOffice, install script | this repository |

The engine is **not redistributed** here. `setup.sh` downloads it from Zühlke's
official release, pinned at v3.3.6. If Zühlke ships official Linux support, use theirs.

This project is not affiliated with Zühlke or NI. LabVIEW is a trademark of National
Instruments (Emerson).

---

## How it works

```mermaid
flowchart LR
    C["Claude Code"] -- "MCP (stdio)" --> S["server.py<br/>51 tools"]

    subgraph Z["Zühlke labview-mcp v3.3.6 - unchanged, MIT"]
        E["pylabview engine<br/>vi2aixml / aixml2vi"]
        D["AIXML reference,<br/>skeletons, lint"]
    end

    subgraph B["This repository - Linux bridge"]
        L["lvenv.py<br/>LabVIEWCLI wrapper"]
        H["helpers/*.vi<br/>RunVI-compatible helpers"]
    end

    S -- "text only, no LabVIEW" --> E
    S --> D
    S -- "check / run / compile" --> L
    L -- "VI Server :3363 (localhost)" --> LV["LabVIEW 2026 Community<br/>headless, Linux"]
    LV -- "calls" --> H
    H -- "set inputs, run, read indicators" --> VI["your VI"]
```

* **Text side (no LabVIEW needed):** Zühlke's engine converts a VI to AIXML text and
  back.
* **LabVIEW side:** the first call starts LabVIEW **headless** through `LabVIEWCLI`,
  which takes about 30 s. LabVIEW then stays running on VI Server port 3363, so later
  calls take about 4 s.
* **Helper VIs:** `LabVIEWCLI RunVI` can only call a VI with one fixed connector pane
  (pattern 4815). `build_helpers.py` rewrites Zühlke's helpers to fit that pane. See
  the [guide](docs/GUIDE.md#43-helper-vis-for-labviewcli-runvi).

What happens when Claude runs a VI:

```mermaid
sequenceDiagram
    participant C as Claude
    participant S as server.py
    participant CLI as LabVIEWCLI
    participant LV as LabVIEW (headless)
    participant H as mcp_run_and_read.vi
    participant V as your VI

    C->>S: run_vi(path, {"a": "40", "b": "2"})
    S->>CLI: RunVI helper, Inputs = [path, names, values]
    CLI->>LV: VI Server :3363 (starts LabVIEW on first call)
    LV->>H: call by reference (pane 4815)
    H->>V: set controls by name, run
    V-->>H: indicator values
    H-->>CLI: Output = values XML + error XML, Return Code
    CLI-->>S: stdout (written to a file, not a pipe)
    S-->>C: {"ok": true, "values": {"a+b": 42.0}}
```

How Claude builds a new VI:

```mermaid
flowchart TD
    A["Claude writes AIXML"] --> B{"lint_aixml"}
    B -- "warnings" --> A
    B -- "ok" --> G["generate_vi<br/>Zühlke composer, aixml2vi"]
    G --> K["backup .bak-date<br/>if the VI exists"]
    K --> X{"check_vi<br/>mcp_exec_state.vi"}
    X -- "broken: error list" --> A
    X -- "runnable" --> R["run_vi<br/>verify the result"]
```

How Claude builds LVOOP classes (phase 1):

```mermaid
flowchart TD
    I["create_interface<br/>optional"] --> C["create_class<br/>fields 'type.name=default',<br/>parent class, interfaces, project"]
    C --> A["create_accessors<br/>read / write VIs per field"]
    A --> D["describe_class<br/>reads the .lvclass without LabVIEW"]
    C -. "change interfaces later" .-> S["set_class_interfaces"]
    A -. "VIs that use the class" .-> G["generate_vi + run_vi_for<br/>VIs that never stop: run N ms,<br/>press buttons, read, abort"]
```

How Claude organises libraries and tests them (phase 2):

```mermaid
flowchart TD
    L["create_library<br/>description, items, project"] --> M["add_to_library / move_to_library_folder /<br/>remove_from_library, scope private"]
    M --> T{"Which test framework?"}
    T -- "LUnit" --> U1["create_lunit_test_class"] --> U2["lunit_method_template"] --> U3["one AIXML per method<br/>add_lunit_test_methods"] --> U4["run_lunit_tests"]
    T -- "Caraya" --> K1["caraya_test_template"] --> K2["generate_vi"] --> K3["create_caraya_runner"] --> K4["run_caraya_tests<br/>verdict = JUnit report"]
    U4 --> N["break one case on purpose:<br/>the test must fail"]
    K4 --> N
```

How Claude writes Word documentation (phase 3, one tool):

```mermaid
flowchart TD
    T["document_labview<br/>.lvlib, .lvclass, .lvproj or folder"] --> P["structure, access scope, classes;<br/>LabVIEW prints icons and connector panes"]
    P --> Q{"VIs without a description?"}
    Q -- "yes: withoutDescription" --> W["Claude writes 1-2 neutral sentences per VI<br/>marked as derived"] --> T
    Q -- "no" --> D["Word .docx: structure and UML diagrams,<br/>table of contents, one section per public VI"]
    D -. "pdf=true" .-> F["PDF through LibreOffice"]
```

How Claude builds a DQMH module (phase 4; Delacor's scripting runs on **your** project, opened as the
active project and closed again after each call):

```mermaid
flowchart TD
    M["create_dqmh_module<br/>Delacor template, Modules / Testers folders"] --> E["add_dqmh_events<br/>argument carrier VIs, Event Scripter,<br/>tester wired, members saved"]
    E --> W["Claude writes one handler VI per request<br/>inputs = arguments, outputs = reply fields<br/>generate_vi + run_vi"]
    W --> P{"place_dqmh_handler<br/>dry_run: wiring plan by name"}
    P -- "names do not match" --> W
    P -- "plan ok" --> F["handler in the message frame,<br/>#35;CodeNeeded text deleted, Main.vi saved"]
    F --> R["check_vi Main.vi, run the module<br/>from a caller VI with run_vi"]
```

Workers 5 on Linux. Its own *Create Example Projects* dialog fails with error 7 because it
builds paths from text with Windows separators (`ProjectTemplates\Source\Workers\...`); on
Linux, Build Path takes that whole text as one file name. `create_workers_example` does the
same job in Python: it copies the example, rewrites the project links that leave the folder
(`../../../../../vi.lib/...`) as `/<vilib>/...` and checks every launcher VI.
`patch_workers_linux` changes `\` to `/` in place, through VI Scripting, in the path
constants of the Workers tool VIs that are **not** password protected (12 of 45), after a
dated backup. *Create New Worker* is protected too, so `create_worker` builds a worker from
Workers' own template (`vi.lib/addons/_Workers/Templates/Worker`): it saves a copy of the
template class under the new name, adds it to your project and starts it for 6 s to prove its
Main.vi runs. The installed template is read-only while LabVIEW works and is compared byte by
byte before and after.

What to use for Workers 5 on Linux (phase 5):

```mermaid
flowchart TD
    Q{"What do you want?"}
    Q -- "see or copy an example" --> L["list_workers_examples"] --> E["create_workers_example<br/>copy, fix links, check launchers"] --> R["open the .lvproj, run the entry VI"]
    Q -- "a new worker in my project" --> W["create_worker<br/>class from Workers' template,<br/>added to the .lvproj, started for 6 s"] --> M["open Main.vi, add your message cases"]
    Q -- "fix Workers' own tools" --> P["patch_workers_linux<br/>dry run first, dated backup"] --> X["12 VIs patched;<br/>33 password protected, untouched"]
    Q -. "do not use" .-> N["Tools - Workers - Create Example Projects /<br/>Create New Worker: error 7 on Linux"]:::bad
    classDef bad fill:#fbe9e7,stroke:#b3261e,color:#5c0f0a
```

## Quick start

**Requirements**

* Linux x86_64. Tested on Linux Mint 22, which is based on Ubuntu 24.04.
* LabVIEW 2026 for Linux, Community or Professional, with Examples and the
  `ni-labview-command-line-interface` package.
* Python ≥ 3.10, `curl`, `unzip`.
* For Word documentation: Google Chrome or Chromium (draws the diagrams); LibreOffice
  only for the optional PDF.
* For DQMH: DQMH 7.x installed through VIPM before `setup.sh` (it builds the DQMH helpers
  only if it finds DQMH).
* For Workers: Workers 5 installed through VIPM. On Linux install *Workers Framework Core*
  and *Workers Development Tools*; the *Workers SDK* meta-package and the *Debug Server* are
  Windows-only.
* [Claude Code](https://claude.com/claude-code).

```bash
git clone https://github.com/jesusvillar79/labview-mcp-linux.git ~/labview-mcp-linux
cd ~/labview-mcp-linux
./setup.sh --register    # download engine, create .venv, build helpers, register MCP server
claude mcp list          # labview-linux ... ✔ Connected
```

Enable VI Server and VI Scripting in `~/natinst/.config/LabVIEW-2026/labview.conf`:

```ini
server.tcp.enabled=True
server.tcp.access="+127.0.0.1:+localhost"
server.viscripting.showScriptingOperationsInEditor=True
```

If you installed Zühlke's plugin on Linux, disable it, because its Windows server cannot
start there:

```bash
claude plugin disable labview-mcp@zuehlke-labview
```

## Tools

| Tool | What it does | LabVIEW? |
|---|---|---|
| `lv_status` | Shows the environment status | no |
| `vi_to_aixml` | Converts a VI to AIXML text | no |
| `vi_terminals` | Lists a VI's controls and indicators and their connector-pane positions | no |
| `lint_aixml` | Checks AIXML before composing | no |
| `generate_vi` | Turns AIXML into a `.vi`, keeps a `.bak-<date>` backup, **keeps the existing icon**, optionally tidies the diagram, and verifies the result | yes |
| `tidy_diagram` | LabVIEW's own *Clean Up Diagram* on a VI | yes |
| `check_vi` | Says whether the VI is runnable and lists compile and linker errors | yes |
| `run_vi` | Runs the VI with inputs and returns all indicator values | yes |
| `run_vi_for` | Runs a VI that **never stops** (event or polling loop) for N ms, can press buttons through `signals`, reads every control and indicator, then aborts it | yes |
| `find_examples`, `find_vilib` | Searches NI examples and reusable `vi.lib` VIs | no |
| `node_usage`, `warm_example_cache` | Gives exact terminal names, learned from NI's shipping examples | no |
| `list_skeletons`, `get_skeleton` | Proven AIXML templates (Zühlke) | no |
| `aixml_reference` | AIXML format reference by section (Zühlke) | no |
| `describe_project` | Lists the contents of a `.lvproj` | no |
| `create_class` | Creates a `.lvclass` with private-data fields, parent class and interfaces, through NI's own class provider; verified from the file | yes |
| `create_interface` | Creates a LabVIEW interface | yes |
| `set_class_interfaces` | Changes the interfaces an existing class implements | yes |
| `create_accessors` | Read/Write accessor VIs for every field, with LabVIEW's own wizard | yes |
| `describe_class` | Reads a `.lvclass`: interface or class, parents, members, fields and types | no |
| `close_project` | Saves and closes the active project in LabVIEW | yes |
| `create_library` | Creates a `.lvlib` with NI's `Library.Create`, with a description and existing VIs/classes in it; lists it in your `.lvproj` | yes |
| `add_to_library` | Puts existing VIs, controls or classes in a library, optionally into a virtual folder and as **private** | yes |
| `move_to_library_folder` | Moves library members into a virtual folder (created if missing) | yes |
| `remove_from_library` | Takes VIs out of a library; the files stay | yes |
| `describe_library` | Reads a `.lvlib`: description, folders, members, public/private | no |
| `create_lunit_test_class` | Creates an LUnit test case class (child of LUnit's `Test Case.lvclass`) | yes |
| `lunit_method_template` | AIXML template of an LUnit test method | no |
| `add_lunit_test_methods` | Turns AIXML into test methods of the class (compose, retype class terminals, add as members, check) | yes |
| `run_lunit_tests` | Runs an LUnit suite and returns the JUnit report case by case (Expected/Actual on failure) | yes |
| `caraya_test_template` | AIXML template of a Caraya test VI | no |
| `create_caraya_runner` | Generates the runner VI of a Caraya suite (test paths relative to the runner) | yes |
| `run_caraya_tests` | Runs the runner and returns the JUnit report per suite and case | yes |
| `create_dqmh_module` | New **DQMH 7** module (Singleton or Cloneable) with Delacor's scripting; listed in your `.lvproj` (created if missing); Main.vi and tester verified runnable | yes |
| `add_dqmh_events` | Adds Request, Broadcast, Request and Wait for Reply or Round Trip events, arguments and reply as `type.name` lists; wires the tester; says what is left (`completionNeeded`) | yes |
| `place_dqmh_handler` | Puts your handler VI into the event's message frame in Main.vi and wires it **by name** (arguments, reply fields, error chain); `dry_run` shows the plan | yes |
| `remove_dqmh_event`, `rename_dqmh_event`, `remove_dqmh_do_something` | Delacor's remove, rename and *Remove Do Something*, with Main.vi and tester state before and after | yes |
| `describe_dqmh_module` | Reads a DQMH module: type, requests and broadcasts with arguments and reply, framework or yours | no |
| `list_workers_examples` | Lists the Workers 5 example projects (3 sample projects, 2 from the Worker User Library) and whether they are installed | no |
| `create_workers_example` | Creates a Workers example project in your folder (what Workers' own dialog does, which fails on Linux); links fixed, every launcher VI checked | yes |
| `create_worker` | Creates a new worker (class child of `Worker.lvclass`, Main.vi, Initialization Data, Response Cases) in your project from Workers' template, what Workers' *Create New Worker* does; Main.vi checked and started for 6 s | yes |
| `patch_workers_linux` | Fixes the Workers tool VIs that build Windows paths from text; dry run by default, dated backup before changing anything; password-protected VIs are listed, never touched | yes |
| `document_labview` | **Word documentation** (`.docx`) of a `.lvlib`, `.lvclass`, `.lvproj` or folder: structure diagram with access scope, UML class diagram, table of contents, and one section per public VI with the icon and connector pane drawn by LabVIEW, its description and terminal table. English, Spanish or German; optional PDF | optional |
| `mass_compile` | Compiles a folder | yes |
| `run_vi_analyzer` | Runs VI Analyzer, if installed | yes |
| `run_unit_tests` | Runs Unit Test Framework tests and writes a JUnit report | yes |
| `close_labview` | Closes the headless LabVIEW | yes |

## LabVIEW Community Edition

Everything was developed and tested with **LabVIEW 2026 Community Edition (64-bit) for
Linux**, version 26.3.1. In that package `labview` is a symlink to `labviewcommunity`.

* `LabVIEWCLI`, headless mode, VI Server and VI Scripting all work in Community.
* Community is free **for non-commercial use only**. With a Professional licence the
  server works the same way.
* For a broken VI, Community adds the note *"The full development version of LabVIEW is
  required to fix the errors"*. This is only a message: `check_vi` still returns the real
  error list.

## Limitations compared with Zühlke's Windows plugin

* **Editing an existing VI means regenerating it.** The icon is now kept and LabVIEW can tidy
  the new diagram, but your own hand-made layout and decorations are not preserved. A
  `.bak-<date>` backup is always written, and git is recommended.
* **Not yet:** VI Tester tests, and member VIs with class-typed
  terminals (methods), so LUnit/Caraya tests of **class accessors** (Zühlke's placeholder +
  swap route) are not ported yet; tests of ordinary VIs and library members work. Zühlke's
  helpers for all of these exist and can be added with the same generic adapter
  (`build_helpers.py`, `GENERIC`).
* `add_to_library` does not relink VIs **outside** the library that call the items you moved
  in: open and save them afterwards (Zühlke's plugin does this step).
* On Windows, LUnit can report error 1562 (class locked) until LabVIEW restarts. It did not
  happen on Linux; `add_lunit_test_methods` restarts the headless LabVIEW only if it does.
* Word documentation: type definitions (`.ctl`) are listed but not documented one by one, and
  the library's own icon is not drawn (same as Zühlke). Missing descriptions are reported, and
  Claude can supply them in a second call; they are marked as derived in the document.
* DQMH: Delacor's scripting does not finish everything, and the tools report it as
  `completionNeeded` instead of hiding it (Zühlke measured the same on Windows). A Broadcast
  with arguments leaves a loose call in Main.vi and an unwired node in the tester, both broken
  until you decide where the module fires it. **Removing** an event leaves dangling pieces in
  Main.vi and the tester. **Renaming** keeps the old name on the message frame. Module data
  fields, unit tests, templates and module rename/duplicate are not ported yet.
* Workers: 33 of the 45 Workers VIs that build Windows paths are password protected by their
  author, so `patch_workers_linux` does not touch them. On Linux, *Create Example Projects*,
  *Create New Worker*, *Create Launcher*, the `Workers.ini` settings and the **Error Log**
  (`Add Error Log`, in the run-time library) still fail until Scarfe Controls fixes them. The
  examples do not use the Error Log; for them use `create_workers_example`, and for a new
  worker `create_worker`.
* If you already have a LabVIEW window open, it also listens on port 3363 and the tools use
  that instance.

## Repository layout

```
server.py          MCP server (51 tools)
lvenv.py           paths, engine runner, LabVIEWCLI wrapper
lvclass.py         .lvproj / .lvclass / .lvlib files without LabVIEW (projects, field carrier, readers)
lvdoc.py           Word documentation data: structure, scope, classes, VIs (port of Zühlke's agent)
lvdqmh.py          DQMH without LabVIEW: names, event rules, handler wiring plan, module reader
lvworkers.py       Workers 5: example catalogue and copy, link rewrite, Linux path rule, backup, new worker from the template
docx2pdf_lo.py     .docx -> PDF with LibreOffice, table of contents updated
build_helpers.py   adapts Zühlke's helper VIs to the RunVI connector pane (generic adapter)
helpers-src/       AIXML of this project's own helper VIs (batch documentation printer;
                   for Workers: string-constant replacer, class save-as copy,
                   test launcher and run test of a new worker)
setup.sh           installer (downloads Zühlke's engine into engine/)
vendor/            Zühlke's original helper-VI AIXML + their MIT licence
test/              sample VIs: add, statistics, deliberately broken VI
docs/              porting guide (EN / ES)
```

## License

MIT, see [LICENSE](LICENSE). Zühlke's parts are under their own MIT licence, see
[vendor/LICENSE-labview-mcp](vendor/LICENSE-labview-mcp).
