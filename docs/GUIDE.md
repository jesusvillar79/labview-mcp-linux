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
> about 3,400 lines of our own code. It drives about 57,000 lines of Zühlke's code, which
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
* It has 40 tools (19 at first, 8 more in phase 1, §4.6, 12 in phase 2, §4.7, and 1 in
  phase 3, §4.8):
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
| DQMH, VI Tester, class methods (and tests that need them) | **not yet available** |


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
| A test method or class shows "Refers to a broken LabVIEW class" | A member VI was recomposed outside `add_lunit_test_methods`. Run `add_lunit_test_methods` again for that method |

## 9. Limitations

* **Editing means regenerating.** The icon is kept (`keep_icon`) and LabVIEW can tidy the new
  diagram (`tidy_diagram`), but a hand-made layout and decorations are lost. A
  `.bak-<date>` backup is always written. Use git.
* There is no support yet for:
  * DQMH;
  * class member VIs with class-typed terminals (methods, overrides), and therefore LUnit or
    Caraya tests of class accessors (Zühlke's placeholder + swap route);
  * VI Tester.
* `add_to_library` does not relink VIs outside the library that call the items moved in;
  open and save those callers afterwards.

  Zühlke's helpers for these exist; each is one more entry in `GENERIC` plus its tool.
* VI Server with `+*` access exposes LabVIEW to the network. Restrict it to localhost
  (see §5).
