# Running Zühlke's labview-mcp on Linux

This guide summarizes how **Zühlke labview-mcp** (Windows only) was bridged to
**labview-mcp-linux**. The result was tested with **LabVIEW 2026 Community Edition for
Linux**.

🇪🇸 [Versión en español](GUIA-CAMBIOS.md)

> **Credit goes to Zühlke.** The following are all
> [Zühlke labview-mcp](https://github.com/Zuehlke/labview-mcp)'s work (MIT):
>
> * the engine that understands VIs;
> * the AIXML format;
> * the helper VIs;
> * the documentation.
>
> This guide only explains how that work was connected to LabVIEW on Linux. The bridge is
> about 4,400 lines of our own code. It drives about 57,000 lines of Zühlke's code, which
> are used unchanged.

---

## 1. Starting point: why the plugin does not run on Linux

The official plugin is installed with:

```bash
claude plugin marketplace add Zuehlke/labview-mcp
claude plugin install labview-mcp@zuehlke-labview
```

On Linux it installs but cannot start: `EACCES: permission denied, posix_spawn`. It has
three parts, and only one of them is portable:

| Plugin part | Technology | Linux? |
|---|---|---|
| MCP server `LabVIEWMCP.exe` | .NET / C#, built for Windows x64 | **No** |
| Bridge to LabVIEW | LabVIEW gRPC add-on `lvai` (Windows only) + PowerShell | **No** |
| **pylabview** engine (VI ⇄ AIXML text), docs, skeletons, lint | pure Python | **Yes** |

The plugin's 7 agents call the `.exe`'s `lvai_*` tools, so they do not work on Linux
either. These are:

* VI generator;
* VI editor;
* classes;
* DQMH;
* Caraya, LUnit and VI Tester tests;
* Word docs.

**Key idea:** keep the Python part exactly as it is, and replace only the bridge to
LabVIEW. Instead of gRPC, the bridge uses NI's **LabVIEWCLI**, which NI does ship for
Linux.

---

## 2. Architecture: before and after

```
ZÜHLKE (Windows)                              LABVIEW-MCP-LINUX
────────────────                              ─────────────────
Claude ─MCP─► LabVIEWMCP.exe (.NET)           Claude ─MCP─► server.py (Python, mcp SDK 2.x)
                ├─ pylabview (Python)                         ├─ pylabview (Python)   ← same engine, unchanged
                └─ gRPC ─► lvai add-on ─► LV                  └─ LabVIEWCLI ─VI Server :3363─► LabVIEW Community
                                                                   RunVI + helpers/*.vi        (headless)
```

The [README](../README.md#how-it-works) has flow and sequence diagrams of the whole
system.

---

## 3. Reused as-is (Zühlke, MIT)

`setup.sh` downloads these from the official **v3.3.6** release
(`github.com/Zuehlke/labview-mcp/releases`). This repository does not redistribute them.

* `pylabview/app`: the `.vi` reader and composer, a fork of mefistotelis/pylabview.
* `scripts/aixml-pylabview`: `vi2aixml.py` and `aixml2vi.py`, plus the parts catalogue
  (≈ 48 MB).
* `scripts/aixml-skeletons`: proven AIXML templates.
* `scripts/aixml_lint.py`: AIXML checking without LabVIEW.
* `docs/`: AIXML reference and TSV tables.
* `lvai_run_and_read_typed.xml` and `lvai_exec_state.xml`: Zühlke's helper VIs as text.
  This repository adapts them.

## 4. What was changed or added

### 4.1 Running the engine on Linux without touching its code

| Problem | Fix |
|---|---|
| `AttributeError: get_flattened_data`, because the Pillow 10.2 that ships with Ubuntu/Mint is too old | A private `.venv` with **Pillow ≥ 12.1** |
| `FileNotFoundError: docs/connector-pane-typecodes.tsv`, *"Spreadsheet String To Array not known"* | The engine looks for its files two levels up. Keep the layout `engine/pylabview/app`, `engine/scripts/...`, `engine/docs` |
| `lvheap.py` finds its root by looking for a (Windows) `pylabview.cmd` | `setup.sh` creates an empty `engine/pylabview/pylabview.cmd` |
| Docs ship with CRLF line endings | `setup.sh` converts them to LF |
| The engine needs `--labview-root` | Read from `/etc/natinst/labview-*/labview.dir`, or from the `LABVIEW_ROOT` variable |

### 4.2 Replacing gRPC with LabVIEWCLI (`lvenv.py`)

| Problem | Fix |
|---|---|
| Error **-350004**: LabVIEW path unknown | Always pass `-LabVIEWPath /usr/local/natinst/LabVIEW-2026-64/labview` |
| Error **-350050**: *"-VIPath required"*, even though it was given | `-Headless` must come **last**. If it comes earlier, LabVIEWCLI stops parsing the operation's arguments |
| The call hangs forever | LabVIEW inherits the CLI's stdout, so a pipe never closes. Output goes to a **file**, with `start_new_session=True` |
| X11 noise (`keysym`, `xkbcomp`) in the output | Filtered out |
| Slow start | LabVIEW stays running on port **3363**. The first call takes about 30 s; later calls take about 4 s |

### 4.3 Helper VIs for `LabVIEWCLI RunVI`

The helper VIs are built by `build_helpers.py`.

`LabVIEWCLI -OperationName RunVI` can only call a VI that has one fixed connector pane.
That pane is **pattern 4815**, with three terminals:

| Terminal | Type | conIdx |
|---|---|---|
| input | array of strings | 11 |
| output | string | 2 |
| output | int32 | 3 |

Zühlke's helpers have separate, standalone controls. `build_helpers.py` rewrites their
AIXML in four steps:

1. It removes each input control. In its place it adds an **Index Array** over a new
   `Inputs` control. The Index Array outputs the *same wire name* as the removed
   control, so the rest of the diagram stays untouched.
2. It concatenates the string outputs into `Output`, separated by `\n@@LVMCP@@\n`.
3. It routes the error code to `Return Code`.
4. It marks all three terminals as `recommended`. If any of them is `required`, the call
   fails with **error 1031** (connector-pane mismatch).

```mermaid
flowchart LR
    subgraph O["Zühlke helper (original)"]
        c1["control: VI Path"]
        c2["control: Input Names"]
        c3["control: Input Values"]
        o1["indicator: values xml"]
        o2["indicator: error xml"]
    end
    subgraph N["Adapted helper (pane 4815)"]
        IN["Inputs: string array<br/>conIdx 11"] --> I0["Index Array 0"] & I1["Index Array 1"] & I2["Index Array 2"]
        CAT["Concatenate Strings<br/>separator @@LVMCP@@"] --> OUT["Output: string<br/>conIdx 2"]
        RC["Return Code: int32<br/>conIdx 3"]
    end
    c1 -. "same wire name" .-> I0
    c2 -.-> I1
    c3 -.-> I2
    o1 -.-> CAT
    o2 -.-> CAT
```

This produces two helpers:

* `mcp_run_and_read.vi`: sets controls by name, runs the VI and reads **all**
  indicators as XML.
* `mcp_exec_state.vi`: reports whether the VI is runnable, with linker errors, compile
  errors and details.

### 4.4 The new MCP server (`server.py`)

* It uses the `mcp` SDK 2.3. In version 2, `FastMCP` became
  `from mcp.server.mcpserver import MCPServer`.
* It has 51 tools (19 at first, 8 more in phase 1, §4.6, 12 in phase 2, §4.7, 1 in
  phase 3, §4.8, 7 in phase 4, §4.9, and 4 in phase 5, §4.10):
  * **text tools** (AIXML, lint, skeletons, reference) work without LabVIEW;
  * **execution tools** (`generate_vi`, `check_vi`, `run_vi`, `mass_compile`) use
    LabVIEW;
  * **search tools** cover examples, `vi.lib` and a cache of exported examples, which is
    used to learn terminal names.
* `generate_vi` works in four steps:
  1. composes the VI into a temporary file;
  2. keeps a `.bak-<date>` backup of any existing file;
  3. replaces the file;
  4. verifies the result with `mcp_exec_state.vi`.
* `node_usage` looks up how a primitive is wired in NI's examples, so terminal names
  are never guessed. For example, `Greater?` has the terminals `x`, `y` and `x > y?`.
  The cache lives in `~/.cache/labview-mcp-linux/aixml`. On the test machine, 1286 of
  1500 example VIs were exported.

### 4.5 Tool mapping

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
| `lvai_layout_diagram` (clean-up part) | `tidy_diagram`, `generate_vi tidy_diagram=true` |
| `lvai_set_vi_icon` (keeping the icon on an edit) | `generate_vi keep_icon=true` (default) |
| `lvai_run_vi_as_top_level` with a time limit | `run_vi_for` |
| `lvai_create_class`, `lvai_create_interface`, `lvai_set_class_interfaces`, `lvai_create_accessors` | same names without `lvai_` |
| `lvai_describe_class`, `lvai_close_active_project` | `describe_class`, `close_project` |
| `lvai_create_library`, `lvai_add_to_library`, `lvai_remove_from_library` | same names without `lvai_` |
| `lvai_move_to_folder` (for a library) | `move_to_library_folder` |
| `lvai_lunit_add_test_method`, `lvai_run_lunit_tests` | `add_lunit_test_methods`, `run_lunit_tests` (plus `create_lunit_test_class`, `lunit_method_template`) |
| `lvai_generate_caraya_test_runner`, `lvai_run_caraya_tests` | `create_caraya_runner`, `run_caraya_tests` (plus `caraya_test_template`) |
| `labview-doc-generator` agent (Word documentation) | `document_labview` (the whole agent as one tool) |
| `lvai_dqmh_new_module` | `create_dqmh_module` |
| `lvai_dqmh_new_event` (one event or a batch) | `add_dqmh_events` (always a list) |
| `lvai_dqmh_place_handler` | `place_dqmh_handler` |
| `lvai_dqmh_remove_event`, `lvai_dqmh_rename_event`, `lvai_dqmh_remove_do_something` | `remove_dqmh_event`, `rename_dqmh_event`, `remove_dqmh_do_something` |
| reading a module (several `lvai_dqmh_*` answers) | `describe_dqmh_module` (no LabVIEW) |
| (no Workers tools) | `list_workers_examples`, `create_workers_example`, `create_worker`, `patch_workers_linux` (§4.10) |
| DQMH module data, unit tests, templates, convert and duplicate events, module rename; VI Tester; class methods (and tests that need them) | **not yet available** |


### 4.6 Phase 1: a generic adapter, icons, endless VIs and LVOOP classes

Zühlke's release ships the AIXML source of about 140 helper VIs. Almost all of them take
**only string controls**, by design, so they can be set over VI Server. That makes one
generic rule enough to adapt them to `LabVIEWCLI RunVI` (`build_helpers.py`, list `GENERIC`):

* each root-level string control becomes an Index Array over `Inputs`, with the same wire
  name;
* `error in` becomes a "no error" constant;
* every root-level indicator goes into `Output`: strings as they are, any other type through
  *Flatten To XML*, which the server turns back into Python values;
* terminals inside a structure stay where they are;
* the order of inputs and outputs is written to `helpers/manifest.json`, so the server calls a
  helper by input name (`_call`).

`setup.sh` copies all of Zühlke's helper sources to `engine/helpers-src/`, so adding another
helper is one line in `GENERIC` plus a tool in `server.py`.

What phase 1 adds, and what had to be learned on Linux:

| Feature | Zühlke helper(s) | Notes |
|---|---|---|
| Keep the icon when a VI is regenerated | `lvdoc_get_icon`, `lvdoc_set_icon` | The icon is saved to a PNG before composing and put back afterwards. If LabVIEW still holds the OLD VI in memory, setting the icon would save that old copy over the new file, so the diagram is fingerprinted before and after and the change is undone in that case. |
| Tidy the diagram | `lvai_cleanup_diagram` | LabVIEW's own *Clean Up Diagram*, saved in place. |
| Run a VI that never stops | `lvai_run_for_ms` | Runs N ms, writes `signals` with Value (Signaling), reads every terminal, aborts. If a signal made the VI stop by itself, the abort answers error 1000, which is not a failure. |
| Classes, interfaces, accessors | `lvai_open_project`, `lvai_create_class`, `lvai_create_interface`, `lvai_set_class_interfaces`, `lvai_create_accessors`, `lvai_close_active_project` | NI's class providers answer **error 1055** unless a project is active. As in Zühlke's server, LabVIEW works in a **throwaway project**, never in yours: the class entry is written into your `.lvproj` afterwards as text. |

How `create_class` runs (the order is Zühlke's, ported from `ClassTools.cs`):

```mermaid
flowchart TD
    A["close any active project"] --> B["write a throwaway .lvproj<br/>(with the parent class, if any)"]
    B --> C["lvai_open_project"]
    C --> D["compose a carrier VI:<br/>one control per field"]
    D --> E["lvai_create_class<br/>NI Add Class + Add Member Data"]
    E --> F["close the throwaway project"]
    F --> G["add the class to YOUR .lvproj<br/>(text edit, LabVIEW not involved)"]
    G --> H["verify from the .lvclass file:<br/>fields, parents, interface flag"]
```

`describe_class` reads a `.lvclass` without LabVIEW. The private data control is stored in
the class file as `NI.LVClass.FlattenedPrivateDataCTL`, a 6-bit text encoding. It is decoded,
the `.ctl` is extracted with pylabview, and the field names and types are read from its type
table (VCTP, the cluster labelled *Cluster of class private data*).

Measured on LabVIEW 2026 Community for Linux:

* an interface, a class with three fields implementing it, and a child class, all listed in
  one project: 40 s;
* six accessors: 31 s;
* a loop VI run for 1 s: 49 iterations read, then aborted;
* a regenerated NI example keeps a byte-identical icon.

### 4.7 Phase 2: `.lvlib` libraries, LUnit and Caraya

**Typed helper inputs.** Most of Zühlke's library helpers take a `path`, a number, a boolean
or an array, not only strings. The adapter now turns any such control into a constant of
the same type plus *Unflatten From XML*: the server sends the value as LabVIEW XML
(`<Path>`, `<I32>`, `<Boolean>`, `<Array>`, written by `_py_to_lv_xml`) and the helper
converts it back. `helpers/manifest.json` records each input's type. An indicator called
`Output` or `Return Code` inside a helper is renamed, because those names belong to the
RunVI pane.

| Feature | Zühlke helper(s) | Notes |
|---|---|---|
| Libraries | `lvai_create_library`, `lvai_add_one_to_library`, `lvai_move_to_folder_library`, `lvai_remove_one_from_library`, `lvai_set_library_description` | Same throwaway-project pattern as classes. Adding an item also saves its members (NI's *Save All This Library*), so they relink. Items that now belong through the library are removed from your `.lvproj` as text. |
| Taking a VI out of a library | `lvai_remove_one_from_library` | NI's `DisconnectFromLibrary` clears the VI's own link, but **LabVIEW's library save keeps listing it** (measured by Zühlke, and again here). So, as in their server, the `<Item>` is removed from the `.lvlib` file afterwards, together with a folder this call left empty. The VI's link is checked in its file header. |
| LUnit | `lvlu_add_test_method`, `lvlu_run_tests` | Test methods are authored with `path` stand-ins for the class terminals (`<Class> In` / `<Class> Out`); the helper retypes them to the class, adds the VI as a member, and saves VI and class **in that order**. |
| Caraya | none: Zühlke generates the runner in C# | `CarayaRunnerAixml` was ported to Python: the runner builds every test path relative to itself and calls `Run Tests.vi` with Interactive FALSE (TRUE opens a modal report). |

The test VIs call the code under test **by name**. pylabview looks for a `Call` target next to
the new VI and in the folders passed as `search_dirs` (`--search`), so a test can call
`Sumar.vi` or a library member, `Utils.lvlib\3ASumar.vi`.

```mermaid
flowchart LR
    subgraph L["LUnit"]
        L1["create_lunit_test_class<br/>child of Test Case.lvclass"] --> L2["lunit_method_template<br/>Claude writes the AIXML"]
        L2 --> L3["add_lunit_test_methods<br/>compose, retype, add member"]
        L3 --> L4["run_lunit_tests<br/>JUnit report"]
    end
    subgraph C["Caraya"]
        C1["caraya_test_template<br/>Claude writes the AIXML"] --> C2["generate_vi<br/>search_dirs"]
        C2 --> C3["create_caraya_runner"]
        C3 --> C4["run_caraya_tests<br/>JUnit report"]
    end
```

What had to be learned on Linux:

* **Never recompose a test method that is already a member.** The new file has no link to its
  class, LabVIEW sees class and VI disagree and marks the **whole class broken** (Zühlke's
  LUnit notes, §4.4; it happened here too). `add_lunit_test_methods` first drops the old
  entry from the `.lvclass` (text, LabVIEW closed) and adds the method again.
* **Error 1562 did not appear.** On Windows Zühlke measured that a class created in a
  LabVIEW session is locked until LabVIEW restarts. On Linux, methods were added to a test
  class right after creating it, in the same session, several times. The tool restarts and
  retries only if 1562 is actually returned.
* **Do not close LabVIEW with LabVIEWCLI's `CloseLabVIEW`.** It started a second LabVIEW
  (`_LabVIEWCLI_StopService.vi`) without `-Headless`, which opened a window and could keep the
  port. After that, the headless instance holding port 3363 stopped answering and LabVIEWCLI
  launched **one new LabVIEW per call**, each without the active project (so the next helper
  answered 1055). Now the headless LabVIEW is closed with SIGTERM, which it handles cleanly,
  and `run_cli` stops if the CLI launches a LabVIEW while ours is running: it closes the
  headless instances and returns a clear error instead of piling them up.
* **The first headless launch after a session that ran LUnit or Caraya does not answer** within
  LabVIEWCLI's 60 s (measured every time). The operation has not run, so `run_cli` closes that
  instance and retries once; the call takes about 70 s instead of 10 s.
* LUnit does not overwrite a report; it writes `report (1).xml`. The old report and its
  numbered copies are deleted before every run. Caraya's runner answers error 7002 when a test
  fails: that is the verdict, so the JUnit report is what is read.

Measured on LabVIEW 2026 Community for Linux, from an empty folder:

| Step | Time |
|---|---|
| `create_library` with a description and two VIs, listed in a new `.lvproj` | 30 s (first call starts LabVIEW) |
| `add_to_library`: one VI as **private**, into a new folder | 15 s |
| `move_to_library_folder` | 12 s |
| `remove_from_library` (the private VI; its now-empty folder goes too) | 12 s |
| `create_lunit_test_class` | 9 s |
| `add_lunit_test_methods`: two methods, one calling a library member | 28 s |
| `run_lunit_tests`: `tests 2, failures 0` | 10 s |
| Caraya test VI with two cases (`generate_vi`) | 8 s |
| `create_caraya_runner` | 7 s |
| `run_caraya_tests`: `tests 2, failures 0` | 9 s |
| **Total**: 41 LabVIEW calls, one LabVIEW instance throughout | **144 s** |

Both suites were then broken on purpose: LUnit reported `Expected: 39, Actual: 38` for the
broken case, Caraya named the failing case by its label, and both were green again once
restored.

### 4.8 Phase 3: Word documentation

On Windows, Zühlke's plugin documents code with an **agent** (`labview-doc-generator`): Claude
follows a long recipe, calls about one tool per VI, writes a data JSON and runs Zühlke's
Python generator `generate_labview_doc.py`, which builds the `.docx` with `python-docx`. Here
the whole recipe is one tool, `document_labview`, because the server is already Python:

```mermaid
flowchart LR
    T[".lvlib / .lvclass /<br/>.lvproj / folder"] --> P["lvdoc.py<br/>structure, scope,<br/>classes, parents"]
    P --> X["vi2aixml (pylabview)<br/>descriptions, terminals,<br/>dynamic dispatch<br/>in parallel, no LabVIEW"]
    P --> I["lvmcp_print_docs.vi<br/>Print.VI To HTML<br/>one LabVIEW call"]
    X --> J["data JSON"]
    I -- "connector pane + icon PNG" --> J
    J --> G["generate_labview_doc.py<br/>(Zühlke, unchanged)"]
    G -- "diagrams: SVG to PNG" --> C["Chrome / Chromium<br/>headless"]
    G --> D[".docx"]
    D -. "pdf=true" .-> L["LibreOffice (UNO)<br/>TOC updated, .pdf"]
```

| Step | Zühlke (Windows agent) | Here |
|---|---|---|
| Structure and access scope | The agent parses the XML | `lvdoc.py` with the same rules: an item's own scope wins over its folder's; class members use `NI.ClassItem.MethodScope`; a member of a non-public library or class is not public |
| Parents | `Parent Libraries` block or decoded `ParentClassLinkInfo` | the same; a parent outside the target is drawn as an external class |
| Descriptions, terminals | `lvai_convert_vi_to_aixml`, one call per VI | `vi2aixml` offline, **8 VIs in parallel**; dynamic dispatch from `connection="dynamic"` |
| Icon and connector pane | Zühlke's `lvdoc_print.vi` (method `Print.VI To HTML`), one run per VI | own helper `helpers-src/lvmcp_print_docs.xml`: the same method in a For Loop, **all VIs in one LabVIEW call** |
| Missing descriptions | the agent writes them | the tool lists them (`withoutDescription`); Claude writes them and calls again with `descriptions`, and they are marked as derived |
| Diagrams | Edge or Chrome on Windows | Chrome or Chromium on Linux (`--browser`), found on the `PATH` |
| Languages | `en`, `de` | `en`, `de` and **`es`** (Spanish labels passed as `labels`) |
| PDF | – | `pdf=true`: LibreOffice without a window, with its own profile, updates the table of contents and exports a PDF |

What was found:

* **`Print.VI To HTML` works on Linux** in a headless LabVIEW: `<name>c.png` is the connector
  pane with the icon inside and the terminal names around it.
* NI's standard text on `error in` / `error out` (with `<B>` tags) is the same on every VI;
  it is dropped from the terminal table. Other HTML tags are removed.
* A class terminal exports as `ref{UDClassInst}` without the class name; for a dispatch
  terminal the owning class is shown.
* Reading VIs is the slow part (pylabview, 1 to 4 s per VI); running 8 exports at once is what
  makes a large library practical. LabVIEW prints about one VI per second.
* The `.docx` has a real Word TOC field. Word fills it when the file opens; LibreOffice needs
  *Tools > Update > Update All*, or use `pdf=true`.

Measured on LabVIEW 2026 Community for Linux:

| Target | Result | Time |
|---|---|---|
| Demo `.lvproj`: a library (2 public VIs, 1 private) and two classes with accessors, Spanish, with PDF | 6 pages, 4 connector panes, UML with dynamic dispatch in italics | 13 s |
| The library alone, English, one description supplied | marked "(derived)" | 5 s |
| The child class alone, German | parent drawn as an external class | 6 s |
| The folder, `include_images=false` (no LabVIEW) | library found inside the folder | 2 s |
| JKI `Caraya.lvlib` from `vi.lib`: 214 public VIs, 179 non-public, 34 classes, English, with PDF | 100 pages, 214 connector panes, every heading unique (repeated names such as `Export.vi` get their class); warning: UML at 13 %, structure at 33 % | VIs read in 102 s (8 at once; about 8 min one by one), LabVIEW prints for about 6 min, so about 8 min in total |

A large library gives a large document: Zühlke's generator shrinks the diagrams to fit the
page, and below 35 % the tool returns `warnings` suggesting to document the sub-libraries or
classes separately.

### 4.9 Phase 4: DQMH

DQMH is Delacor's framework (installed through VIPM). Every DQMH change - a new module, a new
event - is done by **Delacor's own scripting VIs**, the ones behind its dialogs. Zühlke wrote
AIXML **wrappers** that call those VIs as subVIs with no dialog (`lvdqmh_*_dqmh7.xml`), and
measured what they leave unfinished. This phase composes those wrappers on Linux and ports the
orchestration around them to Python (`lvdqmh.py` and seven tools in `server.py`).

```mermaid
sequenceDiagram
    participant S as server.py
    participant LV as LabVIEW (headless)
    participant D as Delacor scripting VIs
    participant P as your .lvproj

    S->>LV: lvai_open_project (your project becomes the ACTIVE project)
    S->>LV: lvdqmh_dirty_members (refuse if the module has unsaved changes)
    S->>S: argument carrier VIs (one control per argument, aixml2vi)
    S->>LV: lvdqmh_script_new_event_dqmh7 (Module "Heater.lvlib", carriers)
    LV->>D: Event Scripter: VIs, .ctl, Main.vi frame, tester button
    S->>LV: lvdqmh_wire_tester_event, lvdqmh_dirty_members save?=TRUE
    S->>LV: lvai_close_active_project (saves the project)
    S->>P: sweep: drop entries of helpers or carriers LabVIEW adopted
    S->>LV: mcp_exec_state on Main.vi and the tester
```

| Step | Zühlke (Windows) | Here |
|---|---|---|
| Build the wrappers | generated by LabVIEW over gRPC, the first time a tool needs them | `build_helpers.py` composes them with pylabview, searching `LabVIEW/project/Delacor/DQMH` for Delacor's VIs; **only if DQMH is installed** |
| Six sub-wrappers (`close_modules`, `pick_event`, `find_testers`, `lvbd_fill_unwired_inputs`, `lvbd_connect_by_names`, `lvbd_splice_by_names`) | composed as they are | the same, composed **first and unchanged**: the other wrappers call them by name with their own connector pane |
| Inputs in case frames or loops | set by name over VI Server, wherever they are | the generic adapter now moves such a control to the root diagram and adds tunnels down to where it was (`hoist_nested_controls`) |
| Enum inputs (`Event Type`, `Request Scoping`) | text | `<EW>` XML for `Unflatten From XML`; the tools accept the name or the index |
| Active project | the user opens it with `lvai_open_file` | each tool opens **your** `.lvproj`, works, saves the module's dirty members and closes it again |
| Arguments and reply | JSON list of `{name, type}` | `type.name` lists, the same format as class fields (`"double.Setpoint,string.Unit"`) |
| Handler wiring plan | `DqmhFrameTools.Plan` (C#) | `lvdqmh.plan` (Python), same rules; module data fields not ported yet |

What was found:

* Delacor names a module by its **library**: `Heater` answers `Module Index -1`, `Heater.lvlib`
  works. Remove and rename name the event **with** `.vi` (`Overheated.vi`); a new event and the
  new name of a rename go **without** it.
* The generic adapter passes **every** input, so the wrappers' own defaults are lost. The tools
  pass Zühlke's defaults explicitly (`Arg Source Class` = `NamedUnbundler`, `Reply Sink Class` =
  `NamedBundler`, `Merge Sink Class` = `Bundler`, `Dry Run`).
* After an event, some members stay unsaved (`Request Events--cluster.ctl`, `Start Module.vi`,
  `Obtain Broadcast Events for Registration.vi`). LabVIEW's *Match Pattern* has no `|`, so the
  module and its tester are saved with two patterns, `^Heater\.lvlib:` and
  `^Test Heater API\.vi$`; nothing outside the module is ever saved.
* A `.lvproj` writes URLs relative to the **file**, not its folder: `../Libraries/Heater/...`
  starts by removing the file name.
* The carriers are deleted by Delacor after each event, so each event gets fresh ones. The
  project sweep found nothing to remove in these tests, but it stays: Zühlke saw carriers and
  helpers adopted into the `.lvproj` on Windows.
* A **Request and Wait for Reply** leaves Main.vi broken (`Merge Errors` and `Bundle By Name`
  with an unwired terminal) until `place_dqmh_handler` fills the frame: the handler's
  `error out` goes to the reply's `error` field and to Merge Errors.
* A **Broadcast with arguments** leaves a loose `#CodeNeeded` call in Main.vi, its inputs
  unwired, and DQMH 7 adds a tester frame whose `Format Into String` is unwired: both broken
  until the module's author decides where the broadcast is fired. Zühlke does not automate this
  either; the tools say so in `completionNeeded`.
* **Removing** an event deletes its files but not its traces: the loose broadcast call in
  Main.vi (now pointing at a missing VI), an event case with no event, the tester's frame. Even
  removing a plain Request took Pump's Main.vi and tester from runnable to broken. The tools
  read Main.vi and the tester before and after, and report `completionNeeded` only when they
  broke during the call.
* **Renaming** renames the VIs and `.ctl` files, but the message frame keeps the old selector;
  `place_dqmh_handler` finds a frame by its old name.

Measured on LabVIEW 2026 Community for Linux, DQMH 7.1.2:

| Step | Result | Time |
|---|---|---|
| `create_dqmh_module` Heater, Singleton, with Do Something, empty project created | 60 files; Main.vi and tester runnable; `.lvproj` gets the folders *Modules* and *Testers* | 108 s |
| `create_dqmh_module` Pump, without Do Something | Main.vi and tester runnable | 147 s |
| `add_dqmh_events`: Request (`double.Setpoint,string.Unit`), Request and Wait for Reply (reply `double.Temperature`), Broadcast (`double.Temperature`) | 2 + 3 + 2 new files, tester wired for `Setpoint` and `Unit`; `completionNeeded` for the two handlers, the loose broadcast call and the tester's broadcast frame | 89 s |
| `add_dqmh_events`: Request `Set Speed` + Request and Wait for Reply `Get Speed` | Main.vi broken only by the reply frame; tester runnable | 75 s |
| `place_dqmh_handler` `dry_run` | plan: arguments `Setpoint`, `Unit`; error chain spliced; warning for an extra handler output | 34 s |
| `place_dqmh_handler` Set Speed, then Get Speed | handler inside the frame, `#CodeNeeded` text deleted; after Get Speed, **Main.vi runnable** | 46 s, 51 s |
| A caller VI (`generate_vi`) that calls `Pump.lvlib:Start Module.vi`, `Synchronize Module Events.vi`, `Set Speed.vi`, `Get Speed.vi`, `Stop Module.vi` | `Speed = 1450` (the handler's value), `timed out? = false`, no error | `run_vi`, a few seconds |
| `remove_dqmh_event` Overheated (Broadcast) | 2 files gone, library saved; Main.vi and tester stay broken (Delacor's leftovers) | 50 s |
| `rename_dqmh_event`, `remove_dqmh_do_something` | 2 files renamed; 8 Do Something files gone; no new errors | 50 s each (clean install run) |
| `describe_dqmh_module` (19 API VIs, not cached) | type, arguments and reply of every event, origin framework / example / user | 15 s |
| Clean install: `setup.sh` in a fresh copy, then module Mixer, Request + Request and Wait for Reply, two handlers, caller, Remove Do Something, rename | 27 helpers (15 DQMH) built in 2 min 59 s, same manifest; Main.vi and tester runnable throughout; `Rate = 3.5` back from the module; the `.lvproj` lists only the module and its tester | module 117 s, events 63 s, handlers 40 s each, caller run 4 s |

Negative controls (all refused before any scripting, unless noted): an existing event name, a
name with `/`, an unknown event type, a Round Trip without its broadcast name, a reply on a
plain Request, a `cluster` argument, a module the project does not list, a module folder that
already exists, an unknown module type (the answer lists `Singleton`, `Cloneable`, read from
Delacor's catalogue), removing an event that does not exist, renaming onto an existing name; and
with LabVIEW: a frame that does not exist (the answer lists the frames), a frame that already has
a subVI, and a handler whose input `Speed` is not an argument of the message (`Count`).

### 4.10 Phase 5: Workers on Linux

Workers 5 is Scarfe Controls' actor framework (installed through VIPM). Zühlke's plugin has no
Workers tools. On Linux the framework installs (core and development tools declare
`Windows NT,Linux`; the *Workers SDK* meta-package and the *Debug Server* are Windows-only), but
its tools fail: *Tools > Workers > Create Example Projects* stops with **error 7 at
`Project:Open`**.

The cause is one pattern repeated across the tool VIs: a **string** constant with a Windows
relative path, such as `ProjectTemplates\Source\Workers\` or `vi.lib\addons\_Workers\Workers.ini`,
wired to *Build Path*. On Windows Build Path splits it at `\`. On Linux the separator is `/`, so
the whole text becomes **one** file name with backslashes in it, and the file is not found.

```mermaid
flowchart LR
    A["string constant<br/>'Fundamentals Sample Project\Fundamentals Sample Project.lvproj'"] --> B["Build Path"]
    B -- Windows --> C["...\Workers\Fundamentals Sample Project\....lvproj"]
    B -- Linux --> D[".../Workers/'Fundamentals Sample Project\Fun....lvproj'<br/>one name: error 7"]
```

How much is affected, from an export of all 1,416 VIs Workers installs (`vi_to_aixml`, no
LabVIEW): 81 string constants with a backslash in 54 VIs. Classified by what each one is wired
to:

| Kind | Count | Action |
|---|---|---|
| Relative path into Build Path, through a tunnel or Select, or into a path format (`%s\\%s.ctl`) or pattern (`vi.lib\\addons\\_Workers`) | 74 in 45 VIs | change `\` to `/` |
| Format codes (`%d\n`), the single `\` Workers uses as a WID separator | 7 | untouched |
| Absolute `C:\SC\...` paths of the author's PC, the Debug Server `.exe` | (path constants) | untouched |

Of those 45 VIs, **33 are password protected** by their author: VI Scripting answers error
1040 when it reads their block diagram. They include `Create new Example Project.vi`, *Create
New Worker*, *Create Launcher*, every VI that reads or writes `Workers.ini`, and
`Dynamically Call Error Log.vi` in the run-time library. They are not touched: removing an
author's protection is not this project's job. So this phase does two things:

* `create_workers_example` does in Python what the dialog does. The example projects
  themselves are fine on Linux: their `.lvproj` links are relative and use `/`, and every link
  that leaves the example folder goes up to the LabVIEW folder
  (`../../../../../vi.lib/addons/_Workers/Library/Workers.lvlib`). The tool copies the folder
  (`<base>/<name>/<name>.lvproj`, like the dialog), rewrites those links as `/<vilib>/...` so the
  copy opens from any folder, and checks every VI in `Launchers/`.
* `patch_workers_linux` fixes the 12 tool VIs that are not protected, in place. A new helper
  (`helpers-src/lvworkers_replace_string_constants.xml`) opens the VI, walks its diagram with
  *Traverse for GObjects* (class `Constant`), reads each constant's value as a string and
  writes the new value only where it matches; the VI is saved only if something changed. The
  VI is **never recomposed**, so its diagram, icon and protection stay as they were. Dry run by
  default; with `apply=True` it first writes a dated `.tgz` of the four Workers folders.

Measured on LabVIEW 2026 Community for Linux, Workers 5.0 (core 5.0.0.14, development tools
5.0.0.9):

| Step | Result | Time |
|---|---|---|
| `create_workers_example` Workers Fundamentals | 48 files, 2 links rewritten, `Launcher - Worker A.vi` runnable | 5.0 s |
| Continuous Measurement and Logging | 79 files, `Launcher - UI.vi` runnable | 5.5 s |
| DMM HAL Demo Project | 37 files, 2 launchers runnable | 9.5 s |
| Message Pump (Worker User Library) | 27 files, 1 launcher runnable | 4.8 s |
| TCP Server and Client (Worker User Library) | 130 files, 5 launchers runnable | 25.6 s |
| `run_vi_for` 8 s on `Launcher - Worker A.vi` | runs, no error; headless LabVIEW closed afterwards (the workers keep running) | 8 s |
| `patch_workers_linux` dry run | 12 to patch, 33 protected, 0 failed | 127 s (after the patch: 0 to patch, 12 already fixed) |
| `patch_workers_linux apply=True` | 12 VIs saved, all runnable, no backslash path left; the tool itself re-patched one VI restored from the backup | backup 25 MB |
| `Workers Paths.vi` after the patch | `.../vi.lib/addons/_Workers/Templates` and `.../Library`, real folders | `run_vi`, a few seconds |
| Build Path on Linux with `../../../../../ProjectTemplates/...` from `Open Example Project.vi` | goes up to the LabVIEW folder, as on Windows | `run_vi` |
| Clean install: `setup.sh` in a fresh copy, then `create_workers_example` Fundamentals and the new helper on a protected VI | 28 helpers built (one more than phase 4); 48 files, launcher runnable; the helper answers 1040 | setup 3 min 27 s, example 5.6 s |

Negative controls: an example name that does not exist (the answer lists the five), a project
folder that already exists, a name with `/`, a base folder that does not exist; the format codes
`%d\n`, `\n\n` and the WID separator `\` are left as they are. No example calls `Add Error
Log`, so the protected `Dynamically Call Error Log.vi` does not affect them.

**New worker (`create_worker`).** Workers' *Create New Worker* dialog is protected, but its
template is not: `vi.lib/addons/_Workers/Templates/Worker` holds `Worker Template.lvclass`
(child of `Workers.lvlib:Worker.lvclass`), `Main.vi`, `Main NR.vi`, `Initialization Data.ctl`
and `Response Cases.ctl`. Every worker in Workers' examples has one `Main.vi` and the same two
typedefs, so the tool keeps those and leaves `Main NR.vi` out. Measured while building it:

* LabVIEW does not rename a class that lives in `vi.lib`: `{LV.Library}` *Save* to another path
  only writes a copy, and the members keep the template's name. The class file is therefore
  copied out first, to a staging folder next to the new one, with its member URLs pointing at
  copies beside it.
* The class private data links `Response Cases.ctl` by its `vi.lib` path, so LabVIEW loads
  **that** file as the member, not the copy. NI's *Rename And Move Entire Library By Path.vi*
  then saved the installed template file under the new class name, in place (restored from the
  phase backup). Preloading the copy does not help.
* The route that works is the copy-only half of NI's VI, in a new helper
  (`helpers-src/lvworkers_save_class_as.xml`): open the staged class, take every member's
  *VI Reference* from the class itself (wherever LabVIEW loaded it from), save the class to the
  new path (this renames it in memory), save each member that exists on disk into the new
  folder, and skip the embedded private data. Nothing is deleted.
* That first pass only **copies** `Response Cases.ctl`, because it was loaded from `vi.lib`
  (the helper's *Loaded Paths* output shows it), so `Initialization Data.ctl` still linked the
  template's `Response Cases.ctl`. Found in v0.6.1 by opening a new worker's project in a GUI
  LabVIEW: *Dependency loaded from new path*. Saving the members a second time in the same
  call does not help (it tried to write the template file, stopped by the read-only guard
  with error 8). The tool therefore runs the helper twice: the second time on the new class,
  opened from its own folder (a fresh headless LabVIEW), saving every member in place.
* The final class *Save* leaves the member URLs pointing at the staging copies; the tool
  rewrites them as `../<file>` (URLs in a `.lvclass` are relative to the class file) and adds
  the class to the `.lvproj` under *My Computer*, as Workers' examples list theirs.
* Guards: the template folder and its files are read-only while LabVIEW works (with them
  read-only, the bad route above stops with error 8 instead of writing), its bytes are compared
  before and after and written back if anything changed, and the tool checks that every new
  file names the new class as its owner and that no new file still names the template folder
  (`_Workers` + `Templates`) or the staging folder.
* The run test uses two more helpers: `lvworkers_worker_launcher.vi` loads the class by path
  (*Get LV Class Default Value.vi*), casts it to `Worker.lvclass` and calls Workers' own
  *Worker Launcher Template.vi*; `lvworkers_try_worker.vi` runs that launcher without waiting,
  waits 6 s and reads its state through the run reference (2 = still running, so the worker's
  Main.vi is alive). The test is skipped when a GUI LabVIEW is open, because the worker would
  stay running in it.

```mermaid
flowchart TD
    V["checks: Workers installed, valid name,<br/>project exists, folder and class are new"] --> S["copy the template class and members<br/>to a staging folder outside vi.lib"]
    S --> R["template folder read-only;<br/>bytes kept for comparison"]
    R --> H["lvworkers_save_class_as.vi:<br/>class saved under the new name,<br/>each loaded member saved to the new folder"]
    H --> U["member URLs rewritten as ../file,<br/>staging folder deleted"]
    U --> H2["second pass: new class opened from its folder,<br/>every member saved in place"]
    H2 --> O{"every file owned by the new class,<br/>no link to the template?"}
    O -- "no" --> X["new folder removed, error:<br/>close LabVIEW without saving, retry"]
    O -- "yes" --> P["class added to the .lvproj<br/>under My Computer"]
    P --> C["check_vi Main.vi"] --> T["run test: launcher starts the worker<br/>as Head Worker, still running after 6 s?"]
    T --> B["template compared byte for byte,<br/>written back if anything changed"]
```

| Step | Result | Time |
|---|---|---|
| `create_worker` *Sensor Temperatura* in a copy of Workers Fundamentals | class and 3 members in `Workers/Sensor Temperatura/`, every file owned by the new class, project lists it, Main.vi runnable, template unchanged | 9.3 s |
| Class loaded afresh: member paths from LabVIEW | all 3 from the new folder; no `Worker Template` VI in memory | `run_vi` |
| New worker started as Head Worker through Workers' launcher template | launcher still running after 6 s, no error | 6 s |
| `create_worker` *Sensor Presion* with the run test | `runTest.ok`, launcher state *Run top level* after 6 s, template unchanged | 18.6 s |
| v0.6.2, project with a v0.6.1 worker opened in a GUI LabVIEW | *Dependency loaded from new path*; `Initialization Data.ctl` linked the template (the new check flags it) | — |
| v0.6.2 `create_worker` *Sensor Presion*, headless, two passes | no link to the template, `runTest.ok`, template unchanged | 45 s |
| that project opened in the GUI LabVIEW | no warning, project not modified, Main.vi runnable | — |
| v0.6.2 `create_worker` *Sensor Flujo* through the GUI LabVIEW | no link to the template, Main.vi runnable, template unchanged | 14.4 s |

Negative controls: a class path that does not exist (the launcher ends: *Idle*), a worker
folder that already exists (also an existing worker such as `Worker A`), a name with `/`, a
project that does not exist.

---

## 5. LabVIEW Community Edition

All of this was developed and tested with **LabVIEW 2026 Community Edition (64-bit) for
Linux**, version 26.3.1, package `ni-labview-2026-community`. In that package,
`/usr/local/natinst/LabVIEW-2026-64/labview` is a symlink to `labviewcommunity`.

* **Community is free for non-commercial use only.** Commercial use needs a
  Professional licence; the server works the same way with it.
* LabVIEWCLI (`ni-labview-command-line-interface`) works with Community, including
  headless mode (`-Headless`).
* **VI Server** and **VI Scripting** work in Community. Enable them in
  `~/natinst/.config/LabVIEW-2026/labview.conf`:
  ```ini
  server.tcp.enabled=True
  server.tcp.access="+127.0.0.1:+localhost"
  server.viscripting.showScriptingOperationsInEditor=True
  ```
* For a broken VI, Community adds the note *"The full development version of LabVIEW is
  required to fix the errors"*. This is just a message: `check_vi` still returns the real
  error list.

## 6. Installation step by step

**Requirements**

* Linux x86_64. Tested on Linux Mint 22 (Ubuntu 24.04 base).
* LabVIEW 2026 for Linux (Community or Professional), with Examples and LabVIEWCLI.
* Python ≥ 3.10 with `venv`, plus `curl` and `unzip`.
* Claude Code.
* Optional: DQMH 7.x through VIPM, installed **before** `setup.sh` (or run it again after),
  for the DQMH tools.
* Optional: Workers 5 through VIPM (*Workers Framework Core* and *Workers Development
  Tools*; the SDK meta-package and the Debug Server are Windows-only), for the Workers tools.

```bash
git clone https://github.com/jesusvillar79/labview-mcp-linux.git ~/labview-mcp-linux
cd ~/labview-mcp-linux
./setup.sh --register        # downloads the engine, creates .venv, builds helpers, registers the MCP server
claude mcp list              # should show: labview-linux ... ✔ Connected
```

Then open a new Claude Code session. If you had Zühlke's plugin installed, disable it to
avoid its start-up error:

```bash
claude plugin disable labview-mcp@zuehlke-labview
```

## 7. Usage examples

Ask Claude in your own words:

* *"Create a VI that sums an array and counts how many elements exceed a threshold."*
  Claude writes the AIXML, then runs `lint_aixml`, `generate_vi` and `run_vi`, and
  checks the result.
* *"Explain what `~/Documents/LabVIEW/my_vi.vi` does."* This uses `vi_to_aixml`.
* *"Why is this VI broken?"* This uses `check_vi`.
* *"Document `Calc.lvlib` in Spanish, with a PDF."* This uses `document_labview`, and a
  second call with `descriptions` if some VIs have none.
* *"In `~/App/App.lvproj`, create a DQMH module Pump with a request Set Speed (double Speed)
  and a request and wait for reply Get Speed that returns the speed."* This uses
  `create_dqmh_module`, `add_dqmh_events`, `generate_vi` for the two handlers,
  `place_dqmh_handler`, and `check_vi` on Main.vi.
* *"Create the Workers Fundamentals example in `~/Documents/LabVIEW`."* This uses
  `create_workers_example`. *"Add a worker called Sensor to `~/App/App.lvproj`."* This uses
  `create_worker`. *"Fix the Workers tools for Linux."* This uses
  `patch_workers_linux`, first as a dry run.

`run_vi` input format:

* Scalars, booleans, paths and enums: as text.
* Arrays and clusters: as LabVIEW XML, **without** an `<LvVariant>` wrapper. For example:

```xml
<Array><Name>Values</Name><Dimsize>2</Dimsize>
  <DBL><Name></Name><Val>1</Val></DBL><DBL><Name></Name><Val>5</Val></DBL></Array>
```

## 8. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `-350004` or `-350050` | Wrong LabVIEWCLI call. See §4.2 |
| Error 1031 when running a helper | `helpers/*.vi` are missing or stale. Run `.venv/bin/python build_helpers.py` |
| Error 1105 or 1103 in `run_vi` | Wrong array or cluster format. See §7 |
| `run_vi` times out | The VI does not finish on its own (a loop with no stop condition) |
| VIs show up in your windowed LabVIEW | Your windowed LabVIEW already listens on 3363, so the tools use that instance. This is expected |
| `get_flattened_data` | The system Python is being used instead of `.venv/bin/python` |
| The first call after `close_labview` takes about 70 s | After a session that ran LUnit or Caraya, the next headless LabVIEW does not answer the first time (measured). `run_cli` closes it and retries once by itself |
| `-350001` "the headless LabVIEW stopped responding" | LabVIEWCLI started a second LabVIEW because ours stopped answering. The headless instances were closed; repeat the call |
| `document_labview`: "hace falta Google Chrome o Chromium" | Install Chrome or Chromium; the diagrams are drawn by a headless browser |
| `document_labview`: the table of contents is empty | Expected in LibreOffice: *Tools > Update > Update All*, or `pdf=true`. Word fills it on open |
| DQMH tool: "DQMH no está disponible" | DQMH is not installed, or it was installed after `setup.sh`. Install it with VIPM and run `./setup.sh` again |
| DQMH tool: "el módulo tiene cambios sin guardar" | A VI of the module has unsaved changes (often in your windowed LabVIEW). Save or revert it, then repeat |
| `place_dqmh_handler`: "los nombres del handler no casan" | `problems` lists each handler input that is not an argument and each reply field with no output of that name. Rename the handler's controls and indicators |
| Main.vi or the tester broken after `add_dqmh_events` or `remove_dqmh_event` | Read `completionNeeded`: a handler still to place, a broadcast still to fire, or Delacor's leftovers to delete (§4.9) |
| Workers *Create New Worker*: error 7 | Same cause, protected VI. Use `create_worker` (§4.10) |
| Workers *Create Example Projects*: error 7 at `Project:Open` | Workers builds the path from text with `\`, and that VI is password protected. Use `create_workers_example` (§4.10) |
| `patch_workers_linux`: VIs under `protected` | Error 1040: the author protected them with a password. They are left as they are; tell Scarfe Controls |
| A test method or class shows "Refers to a broken LabVIEW class" | A member VI was recomposed outside `add_lunit_test_methods`. Run `add_lunit_test_methods` again for that method |

## 9. Limitations

* **Editing means regenerating.** The icon is kept (`keep_icon`) and LabVIEW can tidy the new
  diagram (`tidy_diagram`), but a hand-made layout and decorations are lost. A
  `.bak-<date>` backup is always written. Use git.
* DQMH (§4.9): Delacor leaves work unfinished after a Broadcast with arguments, a remove and a
  rename, and the tools report it as `completionNeeded`. Module data fields, unit tests,
  templates, converting or duplicating events, helper loops, the RT tester and renaming or
  duplicating a module are not ported yet.
* Workers (§4.10): 33 of the 45 tool VIs that build Windows paths are password protected and
  are not patched, so *Create Example Projects*, *Create New Worker*, *Create Launcher*, the
  `Workers.ini` settings and the Error Log still fail on Linux. The examples work through
  `create_workers_example` and new workers through `create_worker`; adding messages and
  subWorkers to a worker is still done by hand.
* There is no support yet for:
  * class member VIs with class-typed terminals (methods, overrides), and therefore LUnit or
    Caraya tests of class accessors (Zühlke's placeholder + swap route);
  * VI Tester.
* `add_to_library` does not relink VIs outside the library that call the items moved in;
  open and save those callers afterwards.

  Zühlke's helpers for these exist; each is one more entry in `GENERIC` plus its tool.
* VI Server with `+*` access exposes LabVIEW to the network. Restrict it to localhost
  (see §5).
