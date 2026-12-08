#!/usr/bin/env python3
"""LabVIEW MCP para Linux.

Servidor MCP (stdio) que permite a Claude leer, generar, verificar y ejecutar VIs
de LabVIEW para Linux:

  * VI <-> texto (AIXML) con el motor pylabview de Zühlke (MIT), sin LabVIEW.
  * Verificar / ejecutar / compilar / analizar / tests con LabVIEWCLI, que arranca
    LabVIEW en modo headless (sin ventana) y lo deja abierto entre llamadas.
"""
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lvenv  # noqa: E402
import lvclass  # noqa: E402
import lvdqmh  # noqa: E402
import lvworkers  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402

HERE = lvenv.HERE
DOCS = os.path.join(HERE, "engine", "docs")
SKELETONS = os.path.join(HERE, "engine", "scripts", "aixml-skeletons")
LINT = os.path.join(HERE, "engine", "scripts", "aixml_lint.py")
CACHE = os.path.join(os.path.expanduser("~"), ".cache", "labview-mcp-linux", "aixml")
os.makedirs(CACHE, exist_ok=True)

INSTRUCTIONS = """\
LabVIEW for Linux through text. A VI is read and written as AIXML (XML block diagram).
Workflow for a NEW VI:
 1. Look for something to copy first: find_examples / list_skeletons / get_skeleton, and
    read hits with vi_to_aixml. Look up node terminal names with node_usage (never guess:
    names are literal, e.g. "x+y", "x > y?").
 2. Write the AIXML to a .xml file with the Write tool (a shell eats \\3A, \\5C), then
    lint_aixml, then generate_vi (composes the .vi and checks it in LabVIEW).
 3. Verify behaviour with run_vi. Never report success without running it.
AIXML rules: <VI> needs description; every Control/Indicator/Constant needs value; a Control
needs outputs, an Indicator inputs; number uids from 4200; a terminal with conIdx needs
connection= (omitted = required); a backslash in value is \\5C, a newline \\0A; no XML comment
or processing instruction before/inside <VI> (after </VI> only, e.g. <?lvmcp pane="4815"?>).
A Call target resolves by NAME against vi.lib/user.lib/instr.lib and the new VI's folder
(plus generate_vi search_dirs), never by path; a library member is "Lib.lvlib\\3AName.vi".
Editing an existing VI = export, edit, regenerate (generate_vi overwrite=true): it keeps a
timestamped backup and the VI's ICON (keep_icon); pass tidy_diagram=true (or call
tidy_diagram) to have LabVIEW clean up the regenerated diagram. Read aixml_reference.
A VI that never stops (event/polling loop): run_vi_for (runs N ms, reads, aborts; can press
buttons through `signals`), never run_vi.
LVOOP: create_interface, then create_class (fields 'type.name[=default]', parent class,
interfaces, project), then create_accessors; set_class_interfaces changes interfaces later;
describe_class reads a .lvclass without LabVIEW. Member VIs with class terminals cannot be
written in AIXML.
Libraries: create_library (description, items, project), add_to_library (folder, scope
private), move_to_library_folder, remove_from_library, describe_library (no LabVIEW).
Tests of ordinary VIs / library members:
 LUnit: create_lunit_test_class -> lunit_method_template -> write one AIXML per method ->
   add_lunit_test_methods (never generate_vi on a member) -> run_lunit_tests.
 Caraya: caraya_test_template -> generate_vi (search_dirs) -> create_caraya_runner ->
   run_caraya_tests. The verdict is the JUnit report, not error out (7002 = a test failed).
 Then break one case on purpose and check it fails: a green run alone proves nothing.
Word documentation: document_labview(target .lvlib/.lvclass/.lvproj/folder, language en|es|de).
 Document language is English unless the user asked for another. If withoutDescription is
 not empty, write 1-2 neutral sentences per VI from its name and terminals and call again
 with descriptions={name: text} (and target_description); they are marked as derived.
DQMH 7 (Delacor's scripting, needs DQMH installed): create_dqmh_module -> add_dqmh_events
 (arguments/reply as 'type.name' lists) -> write one handler VI per request (inputs named as
 the arguments, outputs named as the reply fields, error in/out) with generate_vi ->
 place_dqmh_handler (dry_run first) -> check Main.vi with check_vi and run the module from a
 caller VI. describe_dqmh_module reads a module without LabVIEW. Report completionNeeded to
 the user: a Broadcast with arguments and every remove leave work Delacor does not finish.
Workers 5 (Scarfe Controls, VIPM): its own Create Example Projects dialog fails on Linux
 (error 7, Windows paths). Use list_workers_examples, then create_workers_example
 (example, dest_folder, project_name): it copies the example, fixes its links and checks
 every launcher VI. Nothing installed by Workers is modified. patch_workers_linux (dry run
 by default; apply=True makes a dated backup first) fixes the Workers tool VIs that are not
 password protected; report its 'protected' list to the user. Workers' Create New Worker
 dialog is protected too: create_worker(project_path, worker_name) builds the worker from
 Workers' own template (class, Main.vi, typedefs), adds it to the .lvproj and, with no GUI
 LabVIEW open, starts it for 6 s to prove Main.vi runs.
LabVIEW runs headless on VI Server port 3363 (localhost); if the user's GUI LabVIEW is open,
the tools use that instance instead.
"""

mcp = MCPServer("labview-linux", instructions=INSTRUCTIONS)


# ------------------------------------------------------------------ utilidades
def _abs(p):
    return os.path.abspath(os.path.expanduser(p))


def _labview_running():
    r = subprocess.run(["pgrep", "-af", r"natinst/LabVIEW.*/labview"], capture_output=True,
                       text=True)
    return [l for l in r.stdout.splitlines() if "pgrep" not in l]


def _export(vi_path, use_cache=False):
    vi_path = _abs(vi_path)
    key = None
    if use_cache:
        st = os.stat(vi_path)
        key = hashlib.sha1(("%s|%d|%d" % (vi_path, st.st_size, st.st_mtime_ns)).encode()).hexdigest()
        cp = os.path.join(CACHE, key + ".xml")
        if os.path.exists(cp):
            return 0, open(cp, encoding="utf-8").read(), ""
    rc, so, se = lvenv.run_engine("vi2aixml.py", [vi_path], timeout=180)
    if rc == 0 and key:
        open(os.path.join(CACHE, key + ".xml"), "w", encoding="utf-8").write(so)
        open(os.path.join(CACHE, key + ".path"), "w").write(vi_path)
    return rc, so, se


def _lv_xml_to_py(el):
    """XML aplanado de LabVIEW (Flatten To XML) -> valor Python."""
    tag = el.tag
    def kids():
        return [c for c in el if c.tag not in ("Name", "Dimsize", "NumElts")]
    if tag in ("DBL", "SGL", "EXT", "CDB", "CSG", "CXT"):
        v = el.findtext("Val")
        try:
            return float(v)
        except (TypeError, ValueError):
            return v
    if tag in ("I8", "I16", "I32", "I64", "U8", "U16", "U32", "U64"):
        try:
            return int(el.findtext("Val"))
        except (TypeError, ValueError):
            return el.findtext("Val")
    if tag == "Boolean":
        return el.findtext("Val") == "1"
    if tag in ("String", "Path", "Refnum"):
        return el.findtext("Val") or ""
    if tag in ("EW", "EB", "EL"):
        choices = [c.text for c in el.findall("Choice")]
        try:
            i = int(el.findtext("Val"))
            return choices[i] if 0 <= i < len(choices) else i
        except (TypeError, ValueError):
            return el.findtext("Val")
    if tag == "Array":
        dims = [int(d.text) for d in el.findall("Dimsize")]
        items = [_lv_xml_to_py(c) for c in kids()]
        if len(dims) == 1:
            return items[:dims[0]]
        if len(dims) == 2:
            r, c = dims
            return [items[i * c:(i + 1) * c] for i in range(r)]
        return items
    if tag == "Cluster":
        out = {}
        for i, c in enumerate(kids()):
            out[c.findtext("Name") or "#%d" % i] = _lv_xml_to_py(c)
        return out
    if tag == "LvVariant":
        k = kids()
        return _lv_xml_to_py(k[0]) if k else None
    if tag == "Timestamp":
        return el.findtext("Val") or ET.tostring(el, encoding="unicode")
    return ET.tostring(el, encoding="unicode")


def _parse_values(xml_text):
    """Salida de Ctrl Val.Get All -> {nombre: valor}."""
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return None
    vals = {}
    for cl in root.findall("Cluster"):
        name = None
        val = None
        for c in cl:
            if c.tag == "String" and c.findtext("Name") == "Name":
                name = c.findtext("Val")
            elif c.tag == "LvVariant":
                val = _lv_xml_to_py(c)
        if name is not None:
            vals[name] = val
    return vals


def _parse_error(xml_text):
    try:
        e = _lv_xml_to_py(ET.fromstring(xml_text.strip()))
        return e if isinstance(e, dict) else {"raw": xml_text}
    except ET.ParseError:
        return {"raw": xml_text}


def _run_helper(helper, args, timeout=600):
    rc, txt = lvenv.run_cli("RunVI", ["-VIPath", os.path.join(lvenv.HELPERS, helper)] + args,
                            timeout=timeout)
    out = lvenv.cli_operation_output(txt)
    if rc != 0 or out is None:
        return None, txt
    return out.split(lvenv.SEP.strip("\n")), txt


_MANIFEST = None

_LV_NUM = {"int8": "I8", "int16": "I16", "int32": "I32", "int64": "I64", "uint8": "U8",
           "uint16": "U16", "uint32": "U32", "uint64": "U64", "double": "DBL", "single": "SGL"}


def _xml_text(v):
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _py_to_lv_xml(typ, v):
    """Valor Python -> XML de LabVIEW (formato de Flatten To XML) para una entrada no string
    de un auxiliar adaptado; el auxiliar lo convierte con Unflatten From XML."""
    if typ == "path":
        return "<Path><Name></Name><Val>%s</Val></Path>" % _xml_text(v or "")
    if typ == "bool":
        return "<Boolean><Name></Name><Val>%d</Val></Boolean>" % (1 if v else 0)
    if typ == "string":
        return "<String><Name></Name><Val>%s</Val></String>" % _xml_text(v or "")
    if typ in _LV_NUM:
        return "<%s><Name></Name><Val>%s</Val></%s>" % (_LV_NUM[typ], v or 0, _LV_NUM[typ])
    m = re.fullmatch(r"u?int(?:8|16|32)\{(.*)\}", typ)
    if m:  # enum: Flatten To XML lo escribe como <EW> con las opciones y el índice
        choices = [c.strip() for c in m.group(1).split(",")]
        if isinstance(v, str) and not v.strip().isdigit():
            low = [c.lower() for c in choices]
            if v.strip().lower() not in low:
                raise ValueError("'%s' no es una opción de %s" % (v, choices))
            v = low.index(v.strip().lower())
        return "<EW><Name></Name>%s<Val>%d</Val></EW>" % (
            "".join("<Choice>%s</Choice>" % _xml_text(c) for c in choices), int(v or 0))
    m = re.fullmatch(r"array\{(.+)\}", typ)
    if m:
        items = list(v or [])
        return ("<Array><Name></Name><Dimsize>%d</Dimsize>%s</Array>"
                % (len(items), "".join(_py_to_lv_xml(m.group(1), x) for x in items)))
    raise ValueError("tipo de entrada no soportado: %s" % typ)


def _call(helper, inputs=None, timeout=600):
    """Ejecuta un auxiliar de Zühlke adaptado (build_helpers.GENERIC) con sus entradas por
    nombre. Devuelve ({salida: valor}, texto_cli). Las salidas no string llegan como XML de
    LabVIEW y se convierten a valores Python."""
    global _MANIFEST
    if _MANIFEST is None:
        with open(os.path.join(lvenv.HELPERS, "manifest.json"), encoding="utf-8") as f:
            _MANIFEST = json.load(f)
    spec = _MANIFEST[helper + ".vi"]
    inputs = inputs or {}
    names = [n for n, _ in spec["inputs"]]
    unknown = set(inputs) - set(names)
    if unknown:
        raise ValueError("%s no tiene las entradas %s" % (helper, sorted(unknown)))
    args = []
    for n, typ in spec["inputs"]:
        v = inputs.get(n)
        if typ == "string":
            args.append("" if v is None else str(v))
        else:
            args.append(_py_to_lv_xml(typ, v))
    parts, txt = _run_helper(helper + ".vi", args, timeout=timeout)
    if parts is None:
        return None, txt
    res = {}
    for (name, typ), raw in zip(spec["outputs"], parts):
        raw = raw.strip("\n")
        if typ == "string":
            res[name] = raw
        else:
            try:
                res[name] = _lv_xml_to_py(ET.fromstring(raw))
            except ET.ParseError:
                res[name] = raw
    return res, txt


def _error_of(res, *names):
    """Primer cluster de error con status=True entre las salidas indicadas (o el trío
    status/code/source sueltos)."""
    for n in names:
        e = res.get(n)
        if isinstance(e, dict) and (e.get("status") or e.get("code")):
            return {"code": e.get("code"), "source": e.get("source")}
    if res.get("status") or res.get("code"):
        return {"code": res.get("code"), "source": res.get("source")}
    return None


def _exec_state(vi_path):
    parts, txt = _run_helper("mcp_exec_state.vi", [_abs(vi_path)])
    if parts is None:
        return {"ok": False, "cli": txt[-2000:]}
    parts = [p.strip("\n") for p in parts]
    states = {"0": "bad (broken, cannot run)", "1": "idle (runnable)", "2": "running"}
    res = {"execState": states.get(parts[0].strip(), parts[0].strip())}
    try:
        res["loadError"] = _lv_xml_to_py(ET.fromstring(parts[1]))
        res["errors"] = [e for e in _lv_xml_to_py(ET.fromstring(parts[2])) if e]
        res["details"] = [e for e in _lv_xml_to_py(ET.fromstring(parts[3])) if e]
    except (ET.ParseError, IndexError, TypeError):
        res["raw"] = parts[1:]
    if len(parts) > 4 and parts[4].strip():
        res["errorSource"] = parts[4].strip()
    res["executable"] = parts[0].strip() in ("1", "2")
    return res


# ------------------------------------------------------------------ herramientas
@mcp.tool()
def lv_status() -> dict:
    """Estado del entorno: LabVIEW instalado, versión, LabVIEWCLI, instancias en marcha."""
    ver = None
    if lvenv.LV_ROOT:
        m = re.search(r"LabVIEW-(\d{4})", lvenv.LV_ROOT)
        ver = m.group(1) if m else None
    return {
        "labviewRoot": lvenv.LV_ROOT,
        "labviewVersion": ver,
        "labviewCli": lvenv.CLI if os.path.exists(lvenv.CLI) else None,
        "viServerPort": lvenv.CLI_PORT,
        "runningInstances": _labview_running(),
        "helpersBuilt": all(os.path.exists(os.path.join(lvenv.HELPERS, h))
                            for h in ("mcp_run_and_read.vi", "mcp_exec_state.vi")),
        "engine": "pylabview (Zühlke labview-mcp 3.3.6, MIT)",
    }


@mcp.tool()
def vi_to_aixml(vi_path: str) -> str:
    """Lee un .vi/.ctl (o miembro de .llb) y devuelve su diagrama como AIXML. Sin LabVIEW.
    Úsalo para entender un VI, copiar patrones de ejemplos o como base para editarlo."""
    p = _abs(vi_path)
    in_lv = lvenv.LV_ROOT and p.startswith(lvenv.LV_ROOT)
    rc, so, se = _export(p, use_cache=bool(in_lv))
    if rc != 0:
        return "ERROR (rc=%d):\n%s" % (rc, (se or so)[-3000:])
    return so


@mcp.tool()
def lint_aixml(aixml_path: str) -> str:
    """Revisión offline de un archivo AIXML (uids, cables sin fuente, parents, etc.)."""
    r = subprocess.run([lvenv.VENV_PY, "-I", LINT, _abs(aixml_path)], capture_output=True,
                       text=True, timeout=120)
    return (r.stdout + r.stderr).strip() or "sin hallazgos"


def _signature(vi_path):
    """Huella del diagrama (cuántos elementos de cada clase) para detectar que LabVIEW guardó
    una copia vieja en memoria encima del VI nuevo."""
    rc, so, _ = _export(vi_path)
    if rc != 0:
        return None
    tags = re.findall(r"<([A-Z][A-Za-z]*) ", so)
    return sorted((t, tags.count(t)) for t in set(tags))


def _save_icon(vi_path):
    """Guarda el icono actual del VI en un PNG temporal (lvdoc_get_icon)."""
    png = os.path.join(lvenv.WORK, "icon-%s.png" % hashlib.sha1(vi_path.encode()).hexdigest()[:12])
    if os.path.exists(png):
        os.remove(png)
    res, txt = _call("lvdoc_get_icon", {"VI Path": vi_path, "Read Back Path": png}, timeout=180)
    if res is None or _error_of(res) or not os.path.exists(png):
        return None, (res and _error_of(res)) or txt[-400:]
    return png, None


def _restore_icon(vi_path, png):
    """Pone el icono guardado al VI regenerado y comprueba que el diagrama sigue siendo el nuevo."""
    before = _signature(vi_path)
    keep = vi_path + ".pre-icon"
    shutil.copy2(vi_path, keep)
    try:
        res, txt = _call("lvdoc_set_icon", {"VI Path": vi_path, "Icon File Path": png,
                                            "Read Back Path": png + ".check.png"}, timeout=180)
        err = _error_of(res) if res is not None else txt[-400:]
        if err:
            shutil.copy2(keep, vi_path)
            return {"restored": False, "error": err}
        if before is not None and _signature(vi_path) != before:
            # LabVIEW tenía cargada la versión anterior y la guardó encima: deshacer
            shutil.copy2(keep, vi_path)
            return {"restored": False, "error": "LabVIEW tenía en memoria la versión anterior "
                    "del VI; no se aplicó el icono para no perder el diagrama nuevo. Cierra el "
                    "VI en LabVIEW (o close_labview) y repite."}
        return {"restored": True}
    finally:
        for f in (keep, png + ".check.png"):
            if os.path.exists(f):
                os.remove(f)


def _cleanup(vi_path):
    res, txt = _call("lvai_cleanup_diagram", {"vi path": vi_path}, timeout=300)
    if res is None:
        return {"ok": False, "cli": txt[-1500:]}
    err = _error_of(res, "error out")
    return {"ok": err is None, "error": err}


@mcp.tool()
def generate_vi(aixml_path: str, vi_path: str, overwrite: bool = False,
                verify: bool = True, keep_icon: bool = True,
                tidy_diagram: bool = False, search_dirs: list[str] | None = None) -> dict:
    """Compone un .vi desde un archivo AIXML (escríbelo antes con la herramienta Write).
    Si el VI existe hace falta overwrite=true y se guarda una copia .bak-<fecha>.
    keep_icon (por defecto): si el VI ya existía, conserva su icono (AIXML no lo lleva).
    tidy_diagram: después ordena el diagrama con el "Clean Up Diagram" de LabVIEW.
    search_dirs: carpetas donde buscar los VIs que llama por nombre (<Call target="X.vi">),
    además de la del VI; un miembro de librería se escribe "Lib.lvlib\\3AX.vi".
    Con verify=true lo abre en LabVIEW y devuelve si es ejecutable y sus errores."""
    src, dst = _abs(aixml_path), _abs(vi_path)
    if not os.path.exists(src):
        return {"ok": False, "error": "no existe %s" % src}
    backup = None
    icon_png, icon_note = None, None
    if os.path.exists(dst):
        if not overwrite:
            return {"ok": False, "error": "%s ya existe; usa overwrite=true" % dst}
        backup = dst + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(dst, backup)
        if keep_icon:
            icon_png, icon_note = _save_icon(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp-mcp.vi"
    extra = []
    for d in search_dirs or []:
        extra += ["--search", _abs(d)]
    rc, so, se = lvenv.run_engine("aixml2vi.py", [src, tmp] + extra, timeout=600)
    if rc != 0 or not os.path.exists(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        msg = (se.strip() or so.strip())
        unsupported = [l for l in (so + se).splitlines() if "UNSUPPORTED" in l]
        return {"ok": False, "step": "compose", "backup": backup,
                "error": "\n".join(unsupported) or msg[-3000:]}
    os.replace(tmp, dst)
    res = {"ok": True, "vi": dst, "bytes": os.path.getsize(dst), "backup": backup,
           "composerLog": "\n".join(so.strip().splitlines()[-6:])}
    if icon_png:
        res["icon"] = _restore_icon(dst, icon_png)
        os.remove(icon_png)
    elif backup and keep_icon:
        res["icon"] = {"restored": False, "error": icon_note}
    if tidy_diagram:
        res["tidy"] = _cleanup(dst)
    if verify:
        st = _exec_state(dst)
        res["check"] = st
        res["ok"] = bool(st.get("executable"))
    return res


@mcp.tool()
def check_vi(vi_path: str) -> dict:
    """Abre el VI en LabVIEW y dice si es ejecutable; si está roto, lista los errores."""
    return _exec_state(vi_path)


@mcp.tool()
def run_vi(vi_path: str, inputs: dict | None = None, timeout_s: int = 120) -> dict:
    """Ejecuta un VI en LabVIEW (headless) y devuelve el valor de cada indicador.
    inputs: {nombre_del_control: valor_como_texto}. Numéricos, booleanos (true/false),
    paths, strings y enums (nombre o índice) como texto; arrays y clusters como XML de
    LabVIEW SIN envolver (NO usar <LvVariant>: da error 1105), p. ej.
    <Array><Name>X</Name><Dimsize>2</Dimsize><DBL><Name></Name><Val>1</Val></DBL>
    <DBL><Name></Name><Val>5</Val></DBL></Array>.
    El VI debe terminar solo (sin bucles infinitos)."""
    inputs = inputs or {}
    enc = lambda s: str(s).replace("\r", "\x1d").replace("\n", "\x1e")
    names = "\n".join(enc(k) for k in inputs)
    values = "\n".join(enc(v if not isinstance(v, bool) else str(v).lower())
                       for v in inputs.values())
    parts, txt = _run_helper("mcp_run_and_read.vi", [_abs(vi_path), names, values],
                             timeout=timeout_s + 60)
    if parts is None:
        return {"ok": False, "cli": txt[-2500:]}
    vals = _parse_values(parts[0])
    err = _parse_error(parts[1]) if len(parts) > 1 else None
    ok = not (isinstance(err, dict) and err.get("status"))
    return {"ok": ok and vals is not None, "values": vals if vals is not None else parts[0],
            "error": err}


@mcp.tool()
def tidy_diagram(vi_path: str) -> dict:
    """Ordena el diagrama de un VI con el "Clean Up Diagram" de LabVIEW y lo guarda.
    Útil después de regenerar un VI (la composición desde AIXML redistribuye el diagrama)."""
    p = _abs(vi_path)
    if not os.path.exists(p):
        return {"ok": False, "error": "no existe %s" % p}
    return _cleanup(p)


@mcp.tool()
def run_vi_for(vi_path: str, run_ms: int = 2000, inputs: dict | None = None,
               signals: dict | None = None, signal_gap_ms: int = 200) -> dict:
    """Ejecuta un VI que NO termina solo (bucle de eventos o de sondeo): lo arranca, asigna
    `inputs`, lo deja correr `run_ms`, escribe `signals` con Value (Signaling) (p. ej.
    {"Stop": "true"} o un botón), lee TODOS los controles e indicadores y lo ABORTA.
    Los valores van como texto, uno por control (sin saltos de línea)."""
    inputs, signals = inputs or {}, signals or {}
    txt_of = lambda d: "\n".join(str(v).lower() if isinstance(v, bool) else str(v)
                                 for v in d.values())
    res, txt = _call("lvai_run_for_ms", {
        "VI Path": _abs(vi_path),
        "Input Names": "\n".join(inputs), "Input Values": txt_of(inputs),
        "run for ms": str(run_ms),
        "Signal Names": "\n".join(signals), "Signal Values": txt_of(signals),
        "signal gap ms": str(signal_gap_ms), "press latched by key": "FALSE",
    }, timeout=run_ms // 1000 + 180)
    if res is None:
        return {"ok": False, "cli": txt[-2500:]}
    vals = _parse_values(res.get("values xml", ""))
    err = _parse_error(res.get("error xml", "")) if res.get("error xml") else None
    sig = _parse_error(res.get("signal error xml", "")) if res.get("signal error xml") else None
    bad = lambda e: isinstance(e, dict) and e.get("status")
    stopped = False
    if bad(err) and err.get("code") == 1000 and "Abort VI" in (err.get("source") or ""):
        # el VI ya había terminado (p. ej. por una señal Stop): no había nada que abortar
        err, stopped = None, True
    return {"ok": vals is not None and not bad(err), "values": vals or res.get("values xml"),
            "stoppedOnItsOwn": stopped, "error": err if bad(err) else None,
            "signalError": sig if bad(sig) else None}


# ------------------------------------------------------------------ proyectos y clases LVOOP
def _close_active_project():
    res, txt = _call("lvai_close_active_project", timeout=180)
    if res is None:
        return {"closed": False, "cli": txt[-600:]}
    # 1055 = no había proyecto activo: no es un fallo
    return {"closed": not res.get("status"), "code": res.get("code"),
            "nothingToClose": res.get("code") == 1055}


def _open_project(path):
    res, txt = _call("lvai_open_project", {"project path": path}, timeout=300)
    if res is None:
        return {"ok": False, "cli": txt[-1500:]}
    err = _error_of(res, "error out")
    return {"ok": err is None, "error": err}


def _work(name):
    d = os.path.join(lvenv.WORK, "classes", "%s-%s" % (
        re.sub(r"\W+", "_", name), datetime.datetime.now().strftime("%H%M%S%f")))
    os.makedirs(d, exist_ok=True)
    return d


def _owner_result(path, steps, project_path, wanted_fields=None):
    """Verificación leyendo el ARCHIVO .lvclass (sin LabVIEW)."""
    info, fields = lvclass.private_data_fields(path, lvenv.WORK)
    info.pop("_ctl", None)
    res = {"ok": True, "path": path, "steps": steps, "class": info, "fields": fields}
    if project_path:
        res["project"] = _abs(project_path)
    if wanted_fields is not None:
        got = [f["name"] for f in fields]
        missing = [n for _, n, _ in wanted_fields if n not in got]
        if missing:
            res["ok"] = False
            res["error"] = "faltan campos en el private data: %s" % missing
    return res


@mcp.tool()
def create_class(class_name: str, directory: str, fields: str = "",
                 parent_class_path: str = "", parent_interfaces: list[str] | None = None,
                 project_path: str = "", overwrite: bool = False) -> dict:
    """Crea una clase LabVIEW (.lvclass) con su private data, usando los VIs PROPIOS de NI
    (Add Class to Project, Add Member Data) a través del auxiliar de Zühlke.
    fields: 'tipo.nombre[=defecto]' separados por comas, p. ej.
      'string.Fabricante,double.Ganancia=1,bool.Activo'. Tipos: string, path, bool, double,
      single, timestamp, int8..int64, uint8..uint64 (sin clusters/arrays/enums).
    parent_class_path: .lvclass padre (herencia). parent_interfaces: rutas de interfaces.
    project_path: .lvproj donde listar la clase (se crea si no existe). LabVIEW trabaja en un
    proyecto desechable y nunca abre ni guarda el tuyo. Los accessors van aparte
    (create_accessors). Se verifica leyendo el archivo .lvclass."""
    try:
        parsed = lvclass.parse_fields(fields)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    d = _abs(directory)
    class_path = os.path.join(d, class_name + ".lvclass")
    if os.path.exists(class_path) and not overwrite:
        return {"ok": False, "error": "%s ya existe (overwrite=true la reemplaza y pierde sus "
                "miembros)" % class_path}
    parent = _abs(parent_class_path) if parent_class_path else ""
    ifaces = [_abs(p) for p in (parent_interfaces or [])]
    for p in ([parent] if parent else []) + ifaces:
        if not os.path.exists(p):
            return {"ok": False, "error": "no existe %s" % p}
    for p in ifaces:
        if not lvclass.read_class(p)["isInterface"]:
            return {"ok": False, "error": "%s no es una interfaz" % p}
    os.makedirs(d, exist_ok=True)
    if os.path.exists(class_path):
        shutil.copy2(class_path, class_path + ".bak-" +
                     datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.remove(class_path)
    work = _work(class_name)
    steps = [{"step": "closeActiveProject", **_close_active_project()}]
    # 1. proyecto desechable (con el padre, si hay)
    scratch = os.path.join(work, class_name + "-scratch.lvproj")
    lvclass.write_project(scratch, [(os.path.basename(parent), parent)] if parent else [])
    op = _open_project(scratch)
    steps.append({"step": "openScratchProject", **op})
    if not op["ok"]:
        return {"ok": False, "steps": steps, "error": "LabVIEW no pudo abrir el proyecto "
                "desechable; el proveedor de clases de NI necesita uno activo"}
    try:
        # 2. VI portador con un control por campo (siempre, aunque no haya campos)
        carrier_xml = os.path.join(work, class_name + "-fields.xml")
        carrier = os.path.join(work, class_name + "-fields.vi")
        open(carrier_xml, "w", encoding="utf-8").write(lvclass.carrier_aixml(class_name, parsed))
        rc, so, se = lvenv.run_engine("aixml2vi.py", [carrier_xml, carrier], timeout=300)
        steps.append({"step": "carrier", "ok": rc == 0 and os.path.exists(carrier)})
        if not os.path.exists(carrier):
            return {"ok": False, "steps": steps, "error": (se or so)[-1500:]}
        # 3. NI: Add Class + Add Member Data
        res, txt = _call("lvai_create_class", {
            "class path": class_path, "parent class path": parent, "carrier vi path": carrier,
            "parent interface paths": "|".join(ifaces), "parent interface count": str(len(ifaces)),
        }, timeout=600)
        if res is None:
            return {"ok": False, "steps": steps, "cli": txt[-2000:]}
        steps.append({"step": "provider", **res})
        err = _error_of(res, "error out")
        if err or not os.path.exists(class_path):
            return {"ok": False, "steps": steps, "error": err or "no se creó la clase"}
        if parent and not res.get("parent opened"):
            return {"ok": False, "steps": steps, "error": "la clase se creó SIN su padre: %s "
                    "no se pudo abrir" % parent}
    finally:
        # 4. cerrar el desechable (nunca el proyecto del usuario)
        steps.append({"step": "closeScratchProject", **_close_active_project()})
    if project_path:
        steps.append({"step": "projectEntry",
                      "action": lvclass.add_class_to_project(_abs(project_path), class_path)})
    return _owner_result(class_path, steps, project_path, parsed)


@mcp.tool()
def create_interface(interface_name: str, directory: str,
                     parent_interfaces: list[str] | None = None,
                     project_path: str = "", overwrite: bool = False) -> dict:
    """Crea una INTERFAZ LabVIEW (.lvclass sin private data) con el VI propio de NI
    (Add Interface to Project). parent_interfaces: interfaces de las que hereda.
    Los métodos se añaden después; una clase la implementa con create_class
    (parent_interfaces) o set_class_interfaces."""
    d = _abs(directory)
    path = os.path.join(d, interface_name + ".lvclass")
    if os.path.exists(path) and not overwrite:
        return {"ok": False, "error": "%s ya existe" % path}
    ifaces = [_abs(p) for p in (parent_interfaces or [])]
    for p in ifaces:
        if not os.path.exists(p) or not lvclass.read_class(p)["isInterface"]:
            return {"ok": False, "error": "%s no existe o no es una interfaz" % p}
    os.makedirs(d, exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    work = _work(interface_name)
    steps = [{"step": "closeActiveProject", **_close_active_project()}]
    scratch = os.path.join(work, interface_name + "-scratch.lvproj")
    lvclass.write_project(scratch, [(os.path.basename(p), p) for p in ifaces])
    op = _open_project(scratch)
    steps.append({"step": "openScratchProject", **op})
    if not op["ok"]:
        return {"ok": False, "steps": steps, "error": "no se pudo abrir el proyecto desechable"}
    try:
        res, txt = _call("lvai_create_interface", {
            "interface path": path, "parent interface paths": "|".join(ifaces),
            "parent interface count": str(len(ifaces))}, timeout=600)
        if res is None:
            return {"ok": False, "steps": steps, "cli": txt[-2000:]}
        steps.append({"step": "provider", **res})
        err = _error_of(res, "error out")
        if err or not os.path.exists(path):
            return {"ok": False, "steps": steps, "error": err or "no se creó la interfaz"}
    finally:
        steps.append({"step": "closeScratchProject", **_close_active_project()})
    if project_path:
        steps.append({"step": "projectEntry",
                      "action": lvclass.add_class_to_project(_abs(project_path), path)})
    res = _owner_result(path, steps, project_path)
    if not res["class"]["isInterface"]:
        res["ok"] = False
        res["error"] = "el archivo no quedó marcado como interfaz"
    return res


@mcp.tool()
def set_class_interfaces(class_path: str, interface_paths: list[str]) -> dict:
    """Escribe la lista COMPLETA de interfaces que implementa una clase (reemplaza la que
    tenía: incluye también las que quieras conservar) y guarda la clase."""
    cp = _abs(class_path)
    ifaces = [_abs(p) for p in interface_paths]
    for p in ifaces:
        if not os.path.exists(p) or not lvclass.read_class(p)["isInterface"]:
            return {"ok": False, "error": "%s no existe o no es una interfaz" % p}
    shutil.copy2(cp, cp + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    # como los demás proveedores de NI, necesita un proyecto activo: uno desechable
    work = _work(os.path.basename(cp))
    _close_active_project()
    scratch = os.path.join(work, "interfaces-scratch.lvproj")
    lvclass.write_project(scratch, [(os.path.basename(p), p) for p in [cp] + ifaces])
    op = _open_project(scratch)
    if not op["ok"]:
        return {"ok": False, "error": "no se pudo abrir el proyecto desechable", "open": op}
    try:
        res, txt = _call("lvai_set_class_interfaces", {
            "class path": cp, "interface paths": "|".join(ifaces),
            "interface count": str(len(ifaces))}, timeout=300)
    finally:
        _close_active_project()
    if res is None:
        return {"ok": False, "cli": txt[-2000:]}
    err = _error_of(res, "class open error", "write interfaces error", "save class error",
                    "error out")
    out = {"ok": err is None and res.get("interfaces opened") == len(ifaces),
           "interfacesOpened": res.get("interfaces opened"), "error": err,
           "class": lvclass.read_class(cp)}
    out["class"].pop("_ctl", None)
    return out


@mcp.tool()
def create_accessors(class_path: str, access: str = "R/W", dynamic_dispatch: bool = True,
                     error_terminals: bool = True, property_nodes: bool = False,
                     virtual_folder: str = "") -> dict:
    """Crea los VIs accessor (Read/Write) de cada campo del private data con el asistente
    propio de LabVIEW ("VI for Data Member Access") y los guarda junto a la clase.
    access: "Read", "Write" o "R/W". Hazlo una vez por clase, justo después de crearla."""
    cp = _abs(class_path)
    names = ["Read", "Write", "R/W"]
    if access not in names:
        return {"ok": False, "error": "access debe ser uno de %s" % names}
    info = lvclass.read_class(cp)
    info.pop("_ctl", None)
    if not info["privateData"]:
        return {"ok": False, "error": "la clase no tiene private data"}
    work = _work(os.path.basename(cp))
    steps = [{"step": "closeActiveProject", **_close_active_project()}]
    scratch = os.path.join(work, "accessors-scratch.lvproj")
    lvclass.write_project(scratch, [(os.path.basename(cp), cp)])
    op = _open_project(scratch)
    steps.append({"step": "openScratchProject", **op})
    if not op["ok"]:
        return {"ok": False, "steps": steps, "error": "no se pudo abrir el proyecto desechable"}
    created, frm, total = {"read": [], "write": []}, 0, None
    try:
        for _ in range(100):
            res, txt = _call("lvai_create_accessors", {
                "class path": cp, "pdc name": info["privateData"],
                "vi type": "0" if dynamic_dispatch else "1",
                "access ui": str(names.index(access)),
                "include error terminals": "1" if error_terminals else "0",
                "property nodes": "1" if property_nodes else "0",
                "virtual folder": virtual_folder,
                "from field": str(frm), "take fields": "2"}, timeout=600)
            if res is None:
                return {"ok": False, "steps": steps, "cli": txt[-2000:]}
            err = _error_of(res)
            steps.append({"step": "slice", "from": frm, "fields": res.get("fields in this call"),
                          "classIndex": res.get("class index"), "error": err})
            if err or res.get("class index") == -1:
                return {"ok": False, "steps": steps, "created": created,
                        "error": err or "la clase no está en el proyecto activo"}
            created["read"] += res.get("read saved paths") or []
            created["write"] += res.get("write saved paths") or []
            total = res.get("field count") or 0
            n = res.get("fields in this call") or 0
            frm += n
            if n == 0 or frm >= total:
                break
    finally:
        steps.append({"step": "closeScratchProject", **_close_active_project()})
    after = lvclass.read_class(cp)
    after.pop("_ctl", None)
    return {"ok": True, "fieldCount": total, "created": created, "steps": steps,
            "members": after["members"]}


# ------------------------------------------------------------------ librerías .lvlib
class _Scratch:
    """Proyecto desechable activo con los elementos indicados (como en las clases: los
    proveedores de NI necesitan un proyecto activo y nunca abrimos el del usuario)."""

    def __init__(self, name, items):
        self.work = _work(name)
        self.path = os.path.join(self.work, "scratch.lvproj")
        self.items = [p for p in items if p and os.path.exists(p)]

    def __enter__(self):
        _close_active_project()
        lvclass.write_project(self.path, [(os.path.basename(p), p) for p in self.items])
        self.open = _open_project(self.path)
        if not self.open["ok"]:
            _close_active_project()
            raise RuntimeError("LabVIEW no pudo abrir el proyecto desechable: %s" % self.open)
        return self

    def __exit__(self, *exc):
        self.closed = _close_active_project()
        return False


def _lib_check(library_path, must_exist=True):
    lp = _abs(library_path)
    if not lp.lower().endswith(".lvlib"):
        return lp, {"ok": False, "error": "%s no termina en .lvlib" % lp}
    if must_exist and not os.path.exists(lp):
        return lp, {"ok": False, "error": "no existe %s" % lp}
    return lp, None


def _lib_result(lp, steps, extra=None):
    info = lvclass.read_library(lp)
    out = {"ok": True, "library": lp, "steps": steps, "contents": info}
    out.update(extra or {})
    return out


@mcp.tool()
def create_library(library_path: str, project_path: str = "", description: str = "",
                   items: list[str] | None = None) -> dict:
    """Crea una librería LabVIEW (.lvlib) NUEVA con Library.Create de NI (auxiliar de
    Zühlke). description: texto de la librería (caracteres Windows-1252). items: rutas de
    VIs/.ctl/clases EXISTENTES que meter en ella (igual que add_to_library). project_path:
    .lvproj donde listarla (se crea si no existe; sus entradas sueltas de esos items se
    quitan). LabVIEW trabaja en un proyecto desechable. Se verifica leyendo el .lvlib."""
    lp, bad = _lib_check(library_path, must_exist=False)
    if bad:
        return bad
    if os.path.exists(lp):
        return {"ok": False, "error": "%s ya existe; para llenarla usa add_to_library" % lp}
    if description:
        try:
            description.encode("cp1252")
        except UnicodeEncodeError:
            return {"ok": False, "error": "description tiene caracteres fuera de Windows-1252"}
    os.makedirs(os.path.dirname(lp), exist_ok=True)
    steps = []
    try:
        with _Scratch(os.path.basename(lp), []) as sc:
            res, txt = _call("lvai_create_library", {"library path": lp}, timeout=300)
            if res is None:
                return {"ok": False, "steps": steps, "cli": txt[-2000:]}
            steps.append({"step": "createLibrary", **res})
            err = _error_of(res, "error out")
            if err or not os.path.exists(lp):
                return {"ok": False, "steps": steps, "error": err or "no se escribió el .lvlib"}
            if description:
                res, txt = _call("lvai_set_library_description", {
                    "library path": lp, "description": description, "check unsaved": False},
                    timeout=300)
                steps.append({"step": "setDescription", **(res or {"cli": txt[-1500:]})})
        steps.append({"step": "closeScratchProject", **sc.closed})
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "error": str(e)}
    if project_path:
        steps.append({"step": "projectEntry",
                      "action": lvclass.add_item_to_project(_abs(project_path), lp)})
    if items:
        added = add_to_library(lp, items, project_path=project_path)
        steps.append({"step": "addItems", **added})
        if not added.get("ok"):
            return {"ok": False, "library": lp, "steps": steps, "error": added.get("error")}
    out = _lib_result(lp, steps)
    if description and (out["contents"]["description"] or "") != description:
        out["ok"] = False
        out["error"] = "la descripción guardada no coincide"
    return out


@mcp.tool()
def add_to_library(library_path: str, items: list[str], folder: str = "", scope: str = "",
                   project_path: str = "") -> dict:
    """Mete VIs, .ctl o clases EXISTENTES en una .lvlib con AddItem de NI; LabVIEW guarda la
    librería y re-enlaza los miembros (Save All This Library). folder: carpeta virtual de la
    librería (se crea si no existe). scope: "public" (defecto) o "private" (solo los VIs de la
    librería pueden llamarlos). project_path: el .lvproj se edita como texto: quita las
    entradas sueltas de esos items (ahora llegan a través de la librería) y lista la librería.
    Ojo: los VIs FUERA de la librería que llaman a estos items no se re-enlazan; ábrelos y
    guárdalos después (o añádelos también)."""
    lp, bad = _lib_check(library_path)
    if bad:
        return bad
    paths = [_abs(p) for p in items]
    for p in paths:
        if not os.path.exists(p):
            return {"ok": False, "error": "no existe %s" % p}
        if lvclass.item_type(p) not in ("VI", "LVClass"):
            return {"ok": False, "error": "%s: solo .vi, .ctl, .vim y .lvclass" % p}
    if len(set(paths)) != len(paths):
        return {"ok": False, "error": "items repite rutas"}
    scope_code = {"": 0, "public": 1, "private": 2}.get(scope.strip().lower())
    if scope_code is None:
        return {"ok": False, "error": "scope debe ser public o private"}
    before = lvclass.read_library(lp)
    have = {i["path"] for i in before["items"]}
    already = [p for p in paths if p in have]
    if already:
        return {"ok": False, "error": "ya están en la librería: %s" % already}
    steps, added = [], []
    try:
        with _Scratch(os.path.basename(lp), [lp] + paths) as sc:
            for p in paths:
                res, txt = _call("lvai_add_one_to_library", {
                    "library path": lp, "item name": os.path.basename(p), "item path": p,
                    "item type": lvclass.item_type(p), "folder": "",
                    "item scope": scope_code}, timeout=300)
                if res is None:
                    return {"ok": False, "steps": steps, "added": added, "cli": txt[-2000:]}
                err = _error_of(res, "error out")
                steps.append({"step": "addItem", "item": os.path.basename(p), "error": err})
                if err:
                    return {"ok": False, "steps": steps, "added": added, "error": err,
                            "note": "los anteriores ya están en la librería y guardados"}
                added.append(p)
            if folder:
                mv = _move_in_scratch(lp, folder, [os.path.basename(p) for p in paths], paths)
                steps.append({"step": "moveToFolder", **mv})
        steps.append({"step": "closeScratchProject", **sc.closed})
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "error": str(e)}
    extra = {}
    if project_path:
        pp = _abs(project_path)
        extra["looseEntriesRemoved"] = lvclass.remove_loose_entries(pp, paths)
        extra["projectEntry"] = lvclass.add_item_to_project(pp, lp)
    out = _lib_result(lp, steps, extra)
    got = {i["path"]: i for i in out["contents"]["items"]}
    missing = [p for p in paths if p not in got]
    wrong_folder = [p for p in paths if folder and p in got and got[p]["folder"] != folder]
    wrong_scope = [p for p in paths if scope and p in got and got[p]["scope"] != scope.lower()]
    if missing or wrong_folder or wrong_scope:
        out.update(ok=False, missing=missing, wrongFolder=wrong_folder, wrongScope=wrong_scope)
    return out


def _move_in_scratch(lp, folder, names, paths):
    by_type = {}
    for n, p in zip(names, paths):
        by_type.setdefault(lvclass.item_type(p), []).append(n)
    out = {}
    for typ, ns in by_type.items():
        res, txt = _call("lvai_move_to_folder_library", {
            "owner path": lp, "folder": folder, "item names": ns, "item type": typ,
            "check unsaved": False}, timeout=300)
        if res is None:
            out[typ] = {"cli": txt[-1500:]}
            continue
        out[typ] = {"moveCodes": res.get("move codes"), "folderCreated": res.get("folder created"),
                    "error": _error_of(res, "project error", "open error", "save error",
                                       "error out")}
    return out


@mcp.tool()
def move_to_library_folder(library_path: str, folder: str, item_names: list[str]) -> dict:
    """Mueve miembros de una .lvlib (por nombre, p. ej. "Leer.vi") a una carpeta virtual de
    la librería; la crea si no existe. Una sola carpeta, sin rutas anidadas."""
    lp, bad = _lib_check(library_path)
    if bad:
        return bad
    if "/" in folder or "\\" in folder or not folder.strip():
        return {"ok": False, "error": "folder debe ser un nombre simple"}
    info = lvclass.read_library(lp)
    by_name = {i["name"]: i for i in info["items"]}
    unknown = [n for n in item_names if n not in by_name]
    if unknown:
        return {"ok": False, "error": "no están en la librería: %s" % unknown}
    paths = [by_name[n]["path"] for n in item_names]
    try:
        with _Scratch(os.path.basename(lp), [lp]) as sc:
            mv = _move_in_scratch(lp, folder, item_names, paths)
        steps = [{"step": "moveToFolder", **mv}, {"step": "closeScratchProject", **sc.closed}]
    except RuntimeError as e:
        return {"ok": False, "error": str(e)}
    out = _lib_result(lp, steps)
    got = {i["name"]: i["folder"] for i in out["contents"]["items"]}
    wrong = [n for n in item_names if got.get(n) != folder]
    if wrong:
        out.update(ok=False, notMoved=wrong)
    return out


@mcp.tool()
def remove_from_library(library_path: str, vi_paths: list[str], project_path: str = "") -> dict:
    """Saca VIs/.ctl de una .lvlib (los desconecta con NI y guarda); los archivos no se
    borran. project_path: los vuelve a listar sueltos en el .lvproj. Las clases no se sacan
    aquí."""
    lp, bad = _lib_check(library_path)
    if bad:
        return bad
    paths = [_abs(p) for p in vi_paths]
    have = {i["path"] for i in lvclass.read_library(lp)["items"]}
    for p in paths:
        if lvclass.item_type(p) != "VI":
            return {"ok": False, "error": "%s no es un VI/.ctl" % p}
        if p not in have:
            return {"ok": False, "error": "%s no está en la librería" % p}
    steps = []
    try:
        with _Scratch(os.path.basename(lp), [lp]) as sc:
            for p in paths:
                res, txt = _call("lvai_remove_one_from_library", {"vi path": p}, timeout=300)
                if res is None:
                    return {"ok": False, "steps": steps, "cli": txt[-2000:]}
                err = _error_of(res, "open error", "disconnect error", "save error", "error out")
                steps.append({"step": "disconnect", "vi": os.path.basename(p), "error": err})
                if err:
                    return {"ok": False, "steps": steps, "error": err}
        steps.append({"step": "closeScratchProject", **sc.closed})
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "error": str(e)}
    # LabVIEW sigue listando el VI desconectado al guardar la librería: se quita del archivo
    steps.append({"step": "removeFromLibraryFile",
                  "removed": lvclass.remove_from_library_file(lp, paths)})
    extra = {}
    if project_path:
        extra["projectEntries"] = [lvclass.add_item_to_project(_abs(project_path), p)
                                   for p in paths]
    out = _lib_result(lp, steps, extra)
    left = [p for p in paths if p in {i["path"] for i in out["contents"]["items"]}]
    claims = [p for p in paths if lvclass.vi_owning_library(p) == os.path.basename(lp)]
    if left or claims:
        out.update(ok=False, stillInLibrary=left, stillClaimsLibrary=claims)
    return out


@mcp.tool()
def describe_library(library_path: str) -> dict:
    """Lee una .lvlib sin LabVIEW: descripción, carpetas y miembros (tipo, carpeta, ruta,
    public/private)."""
    lp, bad = _lib_check(library_path)
    if bad:
        return bad
    return lvclass.read_library(lp)


# ------------------------------------------------------------------ LUnit
LUNIT_TEST_CASE = os.path.join(lvenv.LV_ROOT or "", "vi.lib", "Astemes", "LUnit", "Test Case.lvclass")


def _port_busy():
    r = subprocess.run(["ss", "-ltn"], capture_output=True, text=True)
    return (":%s " % lvenv.CLI_PORT) in r.stdout


def _restart_headless_labview():
    """Reinicia el LabVIEW sin ventana: SIGTERM (LabVIEW sale limpio) y espera a que el
    puerto quede libre; la siguiente llamada lo vuelve a arrancar. NO usa la operación
    CloseLabVIEW de LabVIEWCLI: medido, lanza otro LabVIEW (StopService) SIN -Headless, que
    abre ventana y puede quedarse con el puerto. Con un LabVIEW con ventana no hace nada."""
    procs = _labview_running()
    if not procs:
        return {"restarted": False, "why": "no estaba abierto"}
    if not all("--headless" in p for p in procs):
        return {"restarted": False, "why": "hay un LabVIEW con ventana: ciérralo y vuelve a "
                "abrirlo tú"}
    n = lvenv.kill_headless()
    t = time.time()
    while _port_busy() and time.time() - t < 30:
        time.sleep(1)
    return {"restarted": True, "instances": n, "portFree": not _port_busy()}


@mcp.tool()
def create_lunit_test_class(test_class_name: str, directory: str, project_path: str = "",
                            overwrite: bool = False) -> dict:
    """Crea la clase de casos de prueba de LUnit (hija de vi.lib/Astemes/LUnit/Test
    Case.lvclass). Después: add_lunit_test_methods y run_lunit_tests. Requiere LUnit
    instalado (VIPM). (En Windows Zühlke midió que la clase recién creada queda bloqueada,
    error 1562, hasta reiniciar LabVIEW; aquí no se reprodujo, y add_lunit_test_methods
    reinicia y reintenta solo si aparece.)"""
    if not os.path.exists(LUNIT_TEST_CASE):
        return {"ok": False, "error": "LUnit no está instalado (falta %s); instálalo con VIPM"
                % LUNIT_TEST_CASE}
    res = create_class(test_class_name, directory, parent_class_path=LUNIT_TEST_CASE,
                       project_path=project_path, overwrite=overwrite)
    if res.get("ok"):
        res["classTerminalNames"] = "%s In|%s Out" % (test_class_name, test_class_name)
    return res


LUNIT_METHOD_TEMPLATE = """<VI _name="Test Algo.vi" description="Qué comprueba esta prueba.">
  <Control _name="{T} In" conIdx="11" connection="required" outputs="value:4300.value" type="path" uid="4300" uid_parent="root" value=""/>
  <Control _name="error in (no error)" conIdx="8" connection="recommended" outputs="value:4301.value" type="cluster{bool.status,int32.code,string.source}" uid="4301" uid_parent="root" value="[false,0,]"/>
  <Constant _name="a" outputs="value:4310.value" type="double" uid="4310" uid_parent="root" value="40"/>
  <Constant _name="b" outputs="value:4311.value" type="double" uid="4311" uid_parent="root" value="2"/>
  <Constant _name="Expected" outputs="value:4312.value" type="double" uid="4312" uid_parent="root" value="42"/>
  <Constant _name="Description" outputs="value:4313.value" type="string" uid="4313" uid_parent="root" value="40 + 2 = 42"/>
  <Call target="Sumar.vi" inputs="a:4310.value,b:4311.value" outputs="resultado:4320.resultado" uid="4320" uid_parent="root"/>
  <Call target="Test Case.lvclass\\3APass If Equal.vim" inputs="LUnit Test Case In:4300.value,Expected:4312.value,Actual:4320.resultado,error in (no error):4301.value,Description:4313.value" outputs="LUnit Test Case Out:4330.LUnit Test Case Out,error out:4330.error out" uid="4330" uid_parent="root"/>
  <Indicator _name="{T} Out" conIdx="3" connection="recommended" inputs="value:4330.LUnit Test Case Out" type="path" uid="4340" uid_parent="root" value=""/>
  <Indicator _name="error out" conIdx="0" connection="recommended" inputs="value:4330.error out" type="cluster{bool.status,int32.code,string.source}" uid="4341" uid_parent="root" value="[false,0,]"/>
</VI>
<?lvmcp pane="4815"?>
"""


@mcp.tool()
def lunit_method_template(test_class_name: str) -> str:
    """Plantilla AIXML de un método de prueba LUnit (basada en las plantillas de Zühlke):
    terminales de clase como 'path' provisionales '<Clase> In' (conIdx 11) y '<Clase> Out'
    (conIdx 3), error in en 8, error out en 0, conector 4815. Las aserciones son VIs de
    Test Case.lvclass (Pass If Equal.vim, Pass If True.vi, ...); el VI bajo prueba se llama
    por NOMBRE (se busca junto al método y en search_dirs)."""
    return LUNIT_METHOD_TEMPLATE.replace("{T}", test_class_name)


@mcp.tool()
def add_lunit_test_methods(class_path: str, methods: list[dict], search_dirs: list[str] | None
                           = None) -> dict:
    """Convierte AIXML en métodos de prueba de una clase LUnit (de create_lunit_test_class).
    methods: [{"aixml": ".../Test Sumar.xml", "vi": ".../Test Sumar.vi"}]; usa
    lunit_method_template. search_dirs: carpetas donde buscar los VIs que llaman las pruebas
    (además de la del método). Pasos: componer cada VI (pylabview), cambiar los terminales
    'path' por la clase y añadirlo a la clase (auxiliar de Zühlke, proyecto desechable),
    comprobar que es ejecutable."""
    cp = _abs(class_path)
    if not os.path.exists(cp):
        return {"ok": False, "error": "no existe %s" % cp}
    cname = os.path.splitext(os.path.basename(cp))[0]
    terminals = "%s In|%s Out" % (cname, cname)
    extra = []
    for d in search_dirs or []:
        extra += ["--search", _abs(d)]
    # Un método que YA es miembro no se puede recomponer sin más: el VI nuevo no tendría el
    # enlace a su clase y LabVIEW marcaría la clase entera como rota (Zühlke, LUnit §4.4).
    # Primero se quita su entrada del .lvclass (texto, sin LabVIEW) y luego se vuelve a añadir.
    _close_active_project()
    members = {m["name"] for m in lvclass.read_class(cp)["members"]}
    redo = [_abs(m["vi"]) for m in methods if os.path.basename(m["vi"]) in members]
    dropped = []
    if redo:
        shutil.copy2(cp, cp + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        dropped = lvclass.remove_from_library_file(cp, redo)
    results, ready = [], []
    for m in methods:
        ax, vi = _abs(m["aixml"]), _abs(m["vi"])
        text = open(ax, encoding="utf-8").read()
        if "<?lvmcp" not in text:
            text = text.rstrip() + '\n<?lvmcp pane="4815"?>\n'
        work = _work(os.path.basename(vi))
        tmp = os.path.join(work, os.path.basename(ax))
        open(tmp, "w", encoding="utf-8").write(text)
        os.makedirs(os.path.dirname(vi), exist_ok=True)
        if os.path.exists(vi):
            shutil.copy2(vi, vi + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        rc, so, se = lvenv.run_engine("aixml2vi.py", [tmp, vi] + extra, timeout=300)
        if rc or not os.path.exists(vi):
            results.append({"vi": vi, "ok": False, "stage": "compose", "error": (se or so)[-2000:]})
            continue
        ready.append(vi)
    restart = None
    for attempt in (1, 2):
        if not ready:
            break
        if attempt == 2:
            locked = [r["vi"] for r in results if (r.get("error") or {}).get("code") == 1562]
            if not locked:
                break
            # clase bloqueada (1562): reiniciar LabVIEW y reintentar esos métodos una vez
            restart = _restart_headless_labview()
            if not restart.get("restarted"):
                break
            results = [r for r in results if r["vi"] not in locked]
            ready = locked
        try:
            with _Scratch(cname, [cp]) as sc:
                for vi in ready:
                    res, txt = _call("lvlu_add_test_method", {
                        "vi path": vi, "class path": cp, "class terminal names": terminals,
                        "vi name in memory": os.path.basename(vi),
                        "member exists": "0"},
                        timeout=300)
                    if res is None:
                        results.append({"vi": vi, "ok": False, "stage": "member",
                                        "cli": txt[-2000:]})
                        continue
                    err = _error_of(res, "open vi error", "class open error", "add member error",
                                    "save vi error", "save class error", "error out")
                    r = {"vi": vi, "ok": err is None, "stage": "member", "error": err,
                         "terminalsRetyped": res.get("terminals retyped")}
                    if err and err.get("code") == 1562:
                        r["hint"] = ("clase bloqueada (creada en esta sesión de LabVIEW): "
                                     "reinicia LabVIEW y repite")
                    results.append(r)
        except RuntimeError as e:
            return {"ok": False, "results": results, "error": str(e)}
    members = {m["name"] for m in lvclass.read_class(cp)["members"]}
    for r in results:
        if r["ok"]:
            r["member"] = os.path.basename(r["vi"]) in members
            st = _exec_state(r["vi"])
            r["executable"] = st.get("executable")
            if not st.get("executable"):
                r["errors"] = st.get("errors")
            r["ok"] = r["member"] and bool(r["executable"]) and r.get("terminalsRetyped") == 2
    return {"ok": bool(results) and all(r["ok"] for r in results), "class": cp,
            "membersRedone": dropped, "restartAfter1562": restart, "results": results}


def _parse_junit(path):
    root = ET.parse(path).getroot()
    cases = []
    for tc in root.iter("testcase"):
        c = {"name": tc.get("name"), "class": tc.get("classname"), "time": tc.get("time"),
             "status": "passed"}
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                c["status"] = {"failure": "failed"}.get(tag, tag)
                c["message"] = (el.get("message") or "") + (
                    ("\n" + el.text.strip()) if el.text and el.text.strip() else "")
        cases.append(c)
    return cases


@mcp.tool()
def run_lunit_tests(test_path: str, report_path: str = "", parallel: bool = False) -> dict:
    """Ejecuta pruebas LUnit (.lvclass, .lvlib o .lvproj: usa el más pequeño) con la API de
    LUnit y devuelve el informe JUnit desglosado. EJECUTA el código bajo prueba. Una
    ejecución sin pruebas da ok=false. Un verde solo no prueba nada: rompe una prueba a
    propósito y comprueba que falla."""
    tp = _abs(test_path)
    if not os.path.exists(tp):
        return {"ok": False, "error": "no existe %s" % tp}
    if os.path.splitext(tp)[1].lower() not in (".lvclass", ".lvlib", ".lvproj"):
        return {"ok": False, "error": "test_path debe ser .lvclass, .lvlib o .lvproj"}
    rp = _abs(report_path) if report_path else os.path.splitext(tp)[0] + " LUnit report.xml"
    stem, ext = os.path.splitext(rp)
    # LUnit no sobrescribe: escribe "informe (1).xml"; se borran el informe y esos hermanos
    for old in set(glob.glob(glob.escape(stem) + "*" + glob.escape(ext))):
        if old == rp or re.fullmatch(r" \(\d+\)", old[len(stem):len(old) - len(ext)]):
            os.remove(old)
    os.makedirs(os.path.dirname(rp), exist_ok=True)
    _close_active_project()
    res, txt = _call("lvlu_run_tests", {"test path": tp, "report path": rp,
                                        "parallel": "true" if parallel else "false"}, timeout=900)
    if res is None:
        return {"ok": False, "cli": txt[-2000:]}
    out = {"testPath": tp, "reportPath": rp, "allPassed": res.get("All Passed?"),
           "error": _error_of(res, "error out"), "output": res.get("Output")}
    if os.path.exists(rp) and rp.lower().endswith(".xml"):
        try:
            cases = _parse_junit(rp)
            out["cases"] = cases
            out["tests"] = len(cases)
            out["failures"] = sum(c["status"] != "passed" for c in cases)
        except ET.ParseError as e:
            out["reportError"] = str(e)
    else:
        out["reportWritten"] = os.path.exists(rp)
        siblings = [f for f in glob.glob(glob.escape(stem) + "*") if f != rp]
        if siblings:
            out["numberedSiblings"] = siblings
    out["ok"] = (out["error"] is None and bool(out["allPassed"]) and out.get("tests", 0) > 0
                 and out.get("failures", 0) == 0)
    if out.get("tests") == 0:
        out["foundNoTests"] = True
    return out


# ------------------------------------------------------------------ Caraya (JKI)
_CARAYA_DEFINE = r"Caraya.lvlib\3ATest.lvclass\3ADefine Test.vi"
_CARAYA_ASSERT_EQ = r"Caraya.lvlib\3AAssert.lvclass\3AAssert Equal Value_Variant.vi"
_CARAYA_RUN = r"Caraya.lvlib\3ARun Tests.vi"
_CARAYA_RUN_PATHS = r"Caraya.lvlib\3ARun Test (Array Path).vi"
_ERR = "cluster{bool.status,int32.code,string.source}"

CARAYA_TEST_TEMPLATE = r"""<VI _name="Test Calculos.vi" description="Prueba Caraya. Cada caso es una cadena constantes -&gt; VI bajo prueba -&gt; aserción; el error out lleva solo el PRIMER fallo, el informe JUnit los lleva todos.">
  <Control _name="error in" conIdx="8" connection="recommended" outputs="value:4200.value" type="cluster{bool.status,int32.code,string.source}" uid="4200" uid_parent="root" value="[false,0,]"/>
  <Constant _name="Label (VI Title)" outputs="value:4201.value" type="string" uid="4201" uid_parent="root" value="Test Calculos"/>
  <Call target="Caraya.lvlib\3ATest.lvclass\3ADefine Test.vi" inputs="Label (VI Title):4201.value,register caller level (0):,error in (no error):4200.value" outputs="Properties.Test:,error out:4202.error out" uid="4202" uid_parent="root"/>
  <Constant _name="a" outputs="value:4210.value" type="double" uid="4210" uid_parent="root" value="40"/>
  <Constant _name="b" outputs="value:4211.value" type="double" uid="4211" uid_parent="root" value="2"/>
  <Call target="Sumar.vi" inputs="a:4210.value,b:4211.value" outputs="resultado:4212.resultado" uid="4212" uid_parent="root"/>
  <Constant _name="esperado suma" outputs="value:4213.value" type="double" uid="4213" uid_parent="root" value="42"/>
  <Constant _name="Label" outputs="value:4214.value" type="string" uid="4214" uid_parent="root" value="40 + 2 = 42"/>
  <Call target="Caraya.lvlib\3AAssert.lvclass\3AAssert Equal Value_Variant.vi" inputs="Expected:4213.value,Actual:4212.resultado,Register with caller test (F):,error in (no error):4202.error out,Label:4214.value,Assert Only? (F):,error code (1):,Execution time (s):" outputs="Properties.Assert:,error out:4215.error out" uid="4215" uid_parent="root"/>
  <Call target="Restar.vi" inputs="a:4210.value,b:4211.value" outputs="resultado:4222.resultado" uid="4222" uid_parent="root"/>
  <Constant _name="esperado resta" outputs="value:4223.value" type="double" uid="4223" uid_parent="root" value="38"/>
  <Constant _name="Label 2" outputs="value:4224.value" type="string" uid="4224" uid_parent="root" value="40 - 2 = 38"/>
  <Call target="Caraya.lvlib\3AAssert.lvclass\3AAssert Equal Value_Variant.vi" inputs="Expected:4223.value,Actual:4222.resultado,Register with caller test (F):,error in (no error):4202.error out,Label:4224.value,Assert Only? (F):,error code (1):,Execution time (s):" outputs="Properties.Assert:,error out:4225.error out" uid="4225" uid_parent="root"/>
  <Node _name="Merge Errors" inputs="error in:4215.error out,error in:4225.error out" outputs="error out:4230.error out" uid="4230" uid_parent="root"/>
  <Indicator _name="error out" conIdx="0" connection="recommended" inputs="value:4230.error out" type="cluster{bool.status,int32.code,string.source}" uid="4231" uid_parent="root" value="[false,0,]"/>
</VI>
<?lvmcp pane="4815"?>
"""


@mcp.tool()
def caraya_test_template() -> str:
    """Plantilla AIXML de un VI de prueba Caraya (forma de los generadores de Zühlke):
    Define Test con el nombre del VI, y por cada caso constantes -> VI bajo prueba (por
    NOMBRE, junto al test o en una carpeta de search) -> Assert Equal Value_Variant con su
    Label; los errores se unen con Merge Errors. Escríbelo, compónlo con generate_vi y
    después create_caraya_runner + run_caraya_tests."""
    return CARAYA_TEST_TEMPLATE


def _aixml_escape(v):
    out = []
    for ch in v:
        if ch in ':,\\"<>&\n' or ord(ch) < 32:
            out.append("\\%02X" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def _caraya_runner_aixml(runner_name, rel_paths, report_name):
    """Puerto de CarayaRunnerAixml de Zühlke (TestTools.cs): rutas relativas al propio runner,
    Run Tests.vi (instancia Array Path) con Interactive FALSE (TRUE abriría un diálogo modal)."""
    B = 4200
    here, strip, arr, inter, call, err_in = B, B + 10, B + 40, B + 50, B + 60, B + 63
    name_base, report_c, build_base, report_b = B + 100, B + 199, B + 200, B + 299
    L = ['<VI _name="%s" description="Runner de Caraya generado por labview-mcp-linux (forma de '
         'Zühlke). Construye la ruta de cada VI de prueba relativa a su PROPIA ubicación y los '
         'ejecuta con Run Tests.vi\\2C Interactive FALSE. Lee el informe JUnit\\2C no error out.">'
         % _aixml_escape(runner_name),
         '  <Node _name="Current VI\'s Path" outputs="path:%d.path" uid="%d" uid_parent="root"/>'
         % (here, here),
         '  <Node _name="Strip Path" inputs="path:%d.path" outputs="stripped path:%d.stripped path,'
         'name:" uid="%d" uid_parent="root"/>' % (here, strip, strip)]
    const = lambda uid, typ, val, name: (
        '  <Constant _name="%s" outputs="value:%d.value" type="%s" uid="%d" uid_parent="root" '
        'value="%s"/>' % (_aixml_escape(name), uid, typ, uid, _aixml_escape(val)))
    if len(rel_paths) >= 16:
        loop, in_n, in_b, build, out_p = B + 70, B + 71, B + 72, B + 73, B + 74
        L.append('  <Constant _name="names or relative paths" outputs="value:%d.value" '
                 'type="array{string}" uid="%d" uid_parent="root" value="[%s]"/>'
                 % (name_base, name_base, ",".join(_aixml_escape(p) for p in rel_paths)))
        L.append(const(report_c, "string", report_name, "report file name"))
        L += ['  <Structure _name="For Loop" count="" maxin="" maxout="" uid="%d" uid_parent="root" '
              'label="One test path per iteration">' % loop,
              '    <Tunnel _id="In1" inputs="value:%d.value" mode="index" outputs="value:%d.value" '
              'uid="%d" uid_parent="%d"/>' % (name_base, in_n, in_n, loop),
              '    <Tunnel _id="In2" inputs="value:%d.stripped path" outputs="value:%d.value" '
              'uid="%d" uid_parent="%d"/>' % (strip, in_b, in_b, loop),
              '    <Node _name="Build Path" inputs="base path:%d.value,name or relative path:%d.value" '
              'outputs="appended path:%d.appended path" uid="%d" uid_parent="%d"/>'
              % (in_b, in_n, build, build, loop),
              '    <Tunnel _id="Out1" inputs="value:%d.appended path" mode="index" '
              'outputs="value:%d.value" uid="%d" uid_parent="%d"/>' % (build, out_p, out_p, loop),
              '  </Structure>']
        paths = "%d.value" % out_p
    else:
        for i, p in enumerate(rel_paths):
            L.append(const(name_base + i, "string", p, "name or relative path %d" % (i + 1)))
        L.append(const(report_c, "string", report_name, "report file name"))
        for i in range(len(rel_paths)):
            L.append('  <Node _name="Build Path" inputs="base path:%d.stripped path,name or relative '
                     'path:%d.value" outputs="appended path:%d.appended path" uid="%d" '
                     'uid_parent="root"/>' % (strip, name_base + i, build_base + i, build_base + i))
        L.append('  <Node _name="Build Array" inputs="%s" outputs="appended array:%d.appended array" '
                 'uid="%d" uid_parent="root"/>' % (",".join("element:%d.appended path" % (build_base + i)
                                                           for i in range(len(rel_paths))), arr, arr))
        paths = "%d.appended array" % arr
    L.append('  <Node _name="Build Path" inputs="base path:%d.stripped path,name or relative path:'
             '%d.value" outputs="appended path:%d.appended path" uid="%d" uid_parent="root"/>'
             % (strip, report_c, report_b, report_b))
    L.append(const(inter, "bool", "false", "Interactive (T)"))
    L.append('  <Control _name="error in" conIdx="8" connection="recommended" description="No '
             'ejecuta nada si trae un error." outputs="value:%d.value" type="%s" uid="%d" '
             'uid_parent="root" value="[false,0,]"/>' % (err_in, _ERR, err_in))
    L.append('  <Call adapt="true" inputs="Interactive (T):%d.value,Paths:%s,Inspect Recursively '
             '(T):,error in:%d.value,Report Path:%d.appended path,Test Report:,Verbose:,timeout '
             '(2000 ms):" instance="%s" outputs="Test Results:,error out:%d.error out" '
             'target="%s" uid="%d" uid_parent="root"/>'
             % (inter, paths, err_in, report_b, _CARAYA_RUN_PATHS, call, _CARAYA_RUN, call))
    L.append('  <Indicator _name="Report Path used" conIdx="3" connection="recommended" '
             'inputs="value:%d.appended path" type="path" uid="%d" uid_parent="root" value=""/>'
             % (report_b, B + 61))
    L.append('  <Indicator _name="error out" conIdx="0" connection="recommended" description="7002 '
             '= alguna prueba FALLÓ (veredicto\\2C no avería)." inputs="value:%d.error out" '
             'type="%s" uid="%d" uid_parent="root" value="[false,0,]"/>' % (call, _ERR, B + 62))
    L += ["</VI>", '<?lvmcp pane="4815"?>', ""]
    return "\n".join(L)


@mcp.tool()
def create_caraya_runner(runner_vi_path: str, test_vis: list[str],
                         report_file_name: str = "") -> dict:
    """Genera el VI 'runner' de una suite Caraya: ejecuta los VIs de prueba indicados
    (rutas guardadas RELATIVAS al runner, la suite se puede mover con su carpeta) y escribe
    un informe JUnit junto a él. report_file_name: por defecto '<runner>-TestReport.xml'."""
    rv = _abs(runner_vi_path)
    tests = [_abs(t) for t in test_vis]
    missing = [t for t in tests if not os.path.exists(t)]
    if missing:
        return {"ok": False, "error": "no existen: %s" % missing}
    report = report_file_name or os.path.splitext(os.path.basename(rv))[0] + "-TestReport.xml"
    if not report.lower().endswith(".xml"):
        return {"ok": False, "error": "report_file_name debe terminar en .xml (JUnit)"}
    rel = [os.path.relpath(t, os.path.dirname(rv)) for t in tests]
    os.makedirs(os.path.dirname(rv), exist_ok=True)
    ax = os.path.splitext(rv)[0] + ".xml"
    if os.path.exists(ax) and os.path.exists(rv):
        shutil.copy2(rv, rv + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    open(ax, "w", encoding="utf-8").write(_caraya_runner_aixml(os.path.basename(rv), rel, report))
    rc, so, se = lvenv.run_engine("aixml2vi.py", [ax, rv], timeout=300)
    if rc or not os.path.exists(rv):
        return {"ok": False, "aixml": ax, "error": (se or so)[-2500:]}
    st = _exec_state(rv)
    return {"ok": bool(st.get("executable")), "runner": rv, "aixml": ax, "tests": rel,
            "report": os.path.join(os.path.dirname(rv), report), "check": st}


def _parse_caraya_junit(path):
    root = ET.parse(path).getroot()
    suites = []
    for ts in root.iter("testsuite"):
        cases = []
        for tc in ts.findall("testcase"):
            c = {"name": tc.get("name"), "status": "passed"}
            for tag in ("failure", "error", "skipped"):
                el = tc.find(tag)
                if el is not None:
                    c["status"] = {"failure": "failed"}.get(tag, tag)
                    c["message"] = " ".join(x for x in (el.get("message"), (el.text or "").strip())
                                            if x)
            cases.append(c)
        suites.append({"name": ts.get("name"), "tests": int(ts.get("tests") or len(cases)),
                       "failures": int(ts.get("failures") or 0) + int(ts.get("errors") or 0),
                       "cases": cases})
    return suites


@mcp.tool()
def run_caraya_tests(runner_vi_path: str, report_path: str = "") -> dict:
    """Ejecuta un runner de Caraya (create_caraya_runner) y devuelve el informe JUnit
    desglosado por suite y caso. EJECUTA el código bajo prueba. El veredicto es el informe,
    no el error out del runner (7002 = hay fallos). ok solo si el informe es de ESTA
    ejecución, tiene pruebas y ningún fallo."""
    rv = _abs(runner_vi_path)
    if not os.path.exists(rv):
        return {"ok": False, "error": "no existe %s" % rv}
    rp = _abs(report_path) if report_path else os.path.join(
        os.path.dirname(rv), os.path.splitext(os.path.basename(rv))[0] + "-TestReport.xml")
    if os.path.exists(rp):
        os.remove(rp)
    _close_active_project()
    t0 = time.time()
    run = run_vi(rv, {}, timeout_s=900)
    out = {"runner": rv, "reportPath": rp, "runnerErrorOut": (run.get("values") or {}).get(
        "error out"), "reportUsed": (run.get("values") or {}).get("Report Path used")}
    if not run.get("ok") and not run.get("values"):
        out.update(ok=False, run=run)
        return out
    if not os.path.exists(rp) or os.path.getmtime(rp) < t0 - 2:
        out.update(ok=False, error="esta ejecución no escribió el informe", run=run)
        return out
    suites = _parse_caraya_junit(rp)
    out["suites"] = suites
    out["tests"] = sum(s["tests"] for s in suites)
    out["failures"] = sum(s["failures"] for s in suites)
    out["failed"] = [{"suite": s["name"], **c} for s in suites for c in s["cases"]
                     if c["status"] != "passed"]
    out["ok"] = out["tests"] > 0 and out["failures"] == 0
    return out


@mcp.tool()
def describe_class(class_path: str) -> dict:
    """Lee un .lvclass SIN LabVIEW: si es interfaz, padres, miembros y campos del private
    data (con su tipo)."""
    info, fields = lvclass.private_data_fields(_abs(class_path), lvenv.WORK)
    info.pop("_ctl", None)
    info["fields"] = fields
    return info


@mcp.tool()
def close_project() -> dict:
    """Guarda y cierra el proyecto activo en LabVIEW (libera sus clases de memoria)."""
    return _close_active_project()


@mcp.tool()
def vi_terminals(vi_path: str) -> dict:
    """Controles e indicadores de un VI (nombre, tipo, posición en el conector,
    required/recommended) – lo que necesitas para llamarlo como subVI con <Call>."""
    rc, so, se = _export(_abs(vi_path), use_cache=bool(lvenv.LV_ROOT and
                                                       _abs(vi_path).startswith(lvenv.LV_ROOT)))
    if rc != 0:
        return {"error": (se or so)[-2000:]}
    root = ET.fromstring(so.split("<?lvmcp")[0])
    out = {"description": root.get("description", ""), "controls": [], "indicators": []}
    for el in root:
        if el.tag in ("Control", "Indicator") and el.get("uid_parent") == "root":
            d = {"name": el.get("_name"), "type": el.get("type")}
            if el.get("conIdx") is not None:
                d["conIdx"] = int(el.get("conIdx"))
                d["connection"] = el.get("connection", "required")
            out["controls" if el.tag == "Control" else "indicators"].append(d)
    m = re.search(r'<\?lvmcp pane="(\d+)"', so)
    out["pane"] = m.group(1) if m else None
    return out


@mcp.tool()
def find_examples(query: str, limit: int = 30) -> list:
    """Busca VIs de ejemplo de NI (carpeta examples) cuyo nombre o carpeta contenga todas
    las palabras de query. Lee los resultados con vi_to_aixml."""
    if not lvenv.LV_ROOT:
        return []
    words = [w.lower() for w in query.split()]
    hits = []
    for p in glob.glob(os.path.join(lvenv.LV_ROOT, "examples", "**", "*.vi"), recursive=True):
        rel = os.path.relpath(p, os.path.join(lvenv.LV_ROOT, "examples")).lower()
        if all(w in rel for w in words):
            hits.append(p)
    return sorted(hits)[:limit]


@mcp.tool()
def find_vilib(query: str, limit: int = 40) -> list:
    """Busca VIs reutilizables en vi.lib / user.lib / instr.lib por nombre (para <Call>).
    Un VI de vi.lib se llama por su nombre simple; un miembro de librería necesita el
    calificador 'Lib.lvlib:VI.vi'."""
    if not lvenv.LV_ROOT:
        return []
    words = [w.lower() for w in query.split()]
    hits = []
    for sub in ("vi.lib", "user.lib", "instr.lib"):
        for p in glob.glob(os.path.join(lvenv.LV_ROOT, sub, "**", "*.vi*"), recursive=True):
            if all(w in os.path.basename(p).lower() for w in words):
                hits.append(os.path.relpath(p, lvenv.LV_ROOT))
    return sorted(hits)[:limit]


@mcp.tool()
def node_usage(node_name: str, limit: int = 5) -> dict:
    """Ejemplos reales de cómo se escribe un nodo/primitiva en AIXML (nombres exactos de
    terminales). Busca en esqueletos, VIs auxiliares y en los ejemplos de NI ya exportados
    (caché; usa warm_example_cache para ampliarla)."""
    pat = re.compile(r'<(?:Node|Call)[^>]*(?:_name|target)="%s"[^>]*/?>' % re.escape(node_name))
    found = []
    files = glob.glob(os.path.join(SKELETONS, "*.xml")) + \
        glob.glob(os.path.join(HERE, "vendor", "*.xml")) + glob.glob(os.path.join(CACHE, "*.xml"))
    for f in files:
        try:
            for m in pat.finditer(open(f, encoding="utf-8", errors="replace").read()):
                s = m.group(0)
                if s not in found:
                    found.append(s)
                if len(found) >= limit:
                    break
        except OSError:
            pass
        if len(found) >= limit:
            break
    gaps = []
    gp = os.path.join(DOCS, "aixml-node-gaps.tsv")
    if os.path.exists(gp):
        for line in open(gp, encoding="utf-8"):
            if line.split("\t")[0].lower() == node_name.lower():
                gaps.append(line.strip())
    return {"usages": found, "terminalTable": gaps,
            "cachedExports": len(glob.glob(os.path.join(CACHE, "*.xml")))}


@mcp.tool()
def warm_example_cache(max_vis: int = 200, folder: str = "") -> dict:
    """Exporta ejemplos de NI a AIXML en la caché para que node_usage encuentre más
    patrones. folder: subcarpeta de examples (vacío = todas). Tarda ~1 s por VI."""
    base = os.path.join(lvenv.LV_ROOT, "examples", folder)
    done = fail = 0
    for p in sorted(glob.glob(os.path.join(base, "**", "*.vi"), recursive=True)):
        if done + fail >= max_vis:
            break
        rc, _, _ = _export(p, use_cache=True)
        if rc == 0:
            done += 1
        else:
            fail += 1
    return {"exported": done, "failed": fail,
            "cacheSize": len(glob.glob(os.path.join(CACHE, "*.xml")))}


@mcp.tool()
def list_skeletons() -> str:
    """Índice de esqueletos AIXML probados (bucles, colas, eventos, archivos...)."""
    return open(os.path.join(SKELETONS, "README.md"), encoding="utf-8").read()


@mcp.tool()
def get_skeleton(name: str) -> str:
    """Devuelve un esqueleto AIXML por nombre (p. ej. 'string-command-queue')."""
    n = os.path.basename(name)
    for ext in ("", ".xml", ".md"):
        p = os.path.join(SKELETONS, n + ext)
        if os.path.isfile(p):
            return open(p, encoding="utf-8").read()
    return "no existe; usa list_skeletons"


@mcp.tool()
def aixml_reference(section: str = "") -> str:
    """Referencia del formato AIXML. Sin section devuelve el índice de secciones; con
    section (texto de un título, p. ej. 'Case Structure', 'Type grammar', 'Escaping')
    devuelve esa sección."""
    text = open(os.path.join(DOCS, "aixml-reference.md"), encoding="utf-8").read()
    heads = [(m.start(), m.group(0)) for m in re.finditer(r"(?m)^#{2,3} .*$", text)]
    if not section:
        return "\n".join(h for _, h in heads)
    for i, (pos, h) in enumerate(heads):
        if section.lower() in h.lower():
            lvl = len(h.split(" ")[0])
            end = len(text)
            for pos2, h2 in heads[i + 1:]:
                if len(h2.split(" ")[0]) <= lvl:
                    end = pos2
                    break
            return text[pos:end][:40000]
    return "sección no encontrada; llama sin section para ver el índice"


@mcp.tool()
def describe_project(lvproj_path: str) -> dict:
    """Lista el contenido de un .lvproj (carpetas, VIs, librerías, clases, build specs)."""
    root = ET.parse(_abs(lvproj_path)).getroot()
    base = os.path.dirname(_abs(lvproj_path))
    items = []

    def walk(el, path):
        for it in el.findall("Item"):
            name = it.get("Name")
            typ = it.get("Type")
            url = it.get("URL")
            entry = {"path": "/".join(path + [name]), "type": typ}
            if url:
                entry["file"] = os.path.normpath(os.path.join(_abs(lvproj_path), url))  # LabVIEW: relativo al propio .lvproj
                entry["exists"] = os.path.exists(entry["file"])
            items.append(entry)
            walk(it, path + [name])
    walk(root, [])
    return {"project": _abs(lvproj_path), "items": items}


@mcp.tool()
def mass_compile(directory: str) -> str:
    """Compila en masa una carpeta en LabVIEW e informa de VIs rotos o faltantes."""
    rc, txt = lvenv.run_cli("MassCompile", ["-DirectoryToCompile", _abs(directory)], timeout=1800)
    return "rc=%d\n%s" % (rc, lvenv.cli_operation_output(txt) or txt[-4000:])


@mcp.tool()
def run_vi_analyzer(target: str, report_path: str = "") -> str:
    """Ejecuta VI Analyzer (si está instalado) sobre un VI, carpeta o .cfg y devuelve el
    informe en texto."""
    rp = _abs(report_path) if report_path else os.path.join(lvenv.WORK, "via-report.txt")
    rc, txt = lvenv.run_cli("RunVIAnalyzer", ["-ConfigPath", _abs(target), "-ReportPath", rp],
                            timeout=1800)
    rep = open(rp, errors="replace").read()[:30000] if os.path.exists(rp) else ""
    return "rc=%d\n%s\n--- informe (%s) ---\n%s" % (rc, lvenv.cli_operation_output(txt) or
                                                    txt[-3000:], rp, rep)


@mcp.tool()
def run_unit_tests(lvproj_path: str, junit_path: str = "") -> str:
    """Ejecuta los tests de LabVIEW Unit Test Framework (.lvtest) de un proyecto y devuelve
    el informe JUnit."""
    jp = _abs(junit_path) if junit_path else os.path.join(lvenv.WORK, "junit.xml")
    rc, txt = lvenv.run_cli("RunUnitTests", ["-ProjectPath", _abs(lvproj_path),
                                             "-JUnitReportPath", jp], timeout=3600)
    rep = open(jp, errors="replace").read()[:30000] if os.path.exists(jp) else ""
    return "rc=%d\n%s\n--- JUnit ---\n%s" % (rc, lvenv.cli_operation_output(txt) or txt[-3000:], rep)


# ------------------------------------------------------------------ documentación Word
DOC_GENERATOR = os.path.join(lvenv.HERE, "engine", "scripts", "generate_labview_doc.py")


def _print_vi_images(vis, img_dir):
    """Icono + panel de conectores de cada VI con Print.VI To HTML (una sola llamada a
    LabVIEW). Pone vi["conpane"] en los que salieron; devuelve (impresos, fallidos, nota)."""
    os.makedirs(img_dir, exist_ok=True)
    stems = ["%03d" % (i + 1) for i in range(len(vis))]
    res, txt = _call("lvmcp_print_docs", {
        "Image Directory": img_dir,
        "VI Paths": [v["path"] for v in vis],
        "HTML Paths": [os.path.join(img_dir, st + ".html") for st in stems]},
        timeout=max(300, 20 * len(vis)))
    if res is None:
        return 0, [v["name"] for v in vis], "LabVIEW no pudo imprimir los VIs: " + \
            (lvenv.cli_operation_output(txt) or txt[-300:]).strip()
    codes = res.get("Codes") or []
    ok, failed = 0, []
    for i, (v, st) in enumerate(zip(vis, stems)):
        png = os.path.join(img_dir, st + "c.png")
        if os.path.exists(png):
            v["conpane"] = png
            ok += 1
        else:
            code = codes[i] if i < len(codes) else None
            failed.append("%s (error %s)" % (v["name"], code))
    return ok, failed, ""


@mcp.tool()
def document_labview(target_path: str, output_docx: str = "", language: str = "en",
                     title: str = "", descriptions: dict | None = None,
                     target_description: str = "", include_images: bool = True,
                     pdf: bool = False) -> str:
    """Genera la documentación Word (.docx) de una librería .lvlib, clase .lvclass, proyecto
    .lvproj o carpeta: título y descripción, índice, diagrama de estructura (carpetas con su
    ámbito, VIs, clases), diagrama UML de clases si hay clases, y una sección por VI PÚBLICO
    (icono + panel de conectores dibujados por LabVIEW, descripción, tabla de terminales).
    Los no públicos solo se listan en el anexo. No modifica el código documentado.
    language: en (por defecto), es o de. output_docx: por defecto junto al objetivo,
    <Nombre>_Documentation.docx (se sobrescribe).
    Primera pasada sin descriptions; la respuesta lista withoutDescription. Para rellenarlas,
    deduce 1-2 frases por VI de sus terminales y nombre, y vuelve a llamar con
    descriptions={"Nombre.vi": "texto"} (y target_description si la librería no tiene): el
    documento las marca como deducidas.
    include_images=false: sin LabVIEW (solo estructura, UML y terminales).
    pdf=true: además un .pdf al lado, exportado con LibreOffice con el índice ya actualizado
    (en el .docx el índice lo actualiza Word al abrirlo, o LibreOffice con Actualizar todo)."""
    t0 = time.time()
    import lvdoc
    tp = _abs(target_path).rstrip("/")
    if not os.path.exists(tp):
        return json.dumps({"ok": False, "error": "no existe " + tp}, ensure_ascii=False)
    language = (language or "en").lower()
    if language not in ("en", "es", "de"):
        return json.dumps({"ok": False, "error": "language: en, es o de"})
    if not os.path.exists(DOC_GENERATOR):
        return json.dumps({"ok": False, "error": "falta el generador de Zühlke "
                           "(engine/scripts/generate_labview_doc.py): ejecuta ./setup.sh"},
                          ensure_ascii=False)
    browser = lvdoc.find_browser()
    if not browser:
        return json.dumps({"ok": False, "error": "hace falta Google Chrome o Chromium para "
                           "dibujar los diagramas (no se encontró ninguno en el PATH)"},
                          ensure_ascii=False)
    ext = os.path.splitext(tp)[1].lower()
    if not os.path.isdir(tp) and ext not in (".lvlib", ".lvclass", ".lvproj"):
        return json.dumps({"ok": False, "error": "objetivo: .lvlib, .lvclass, .lvproj o "
                           "una carpeta"}, ensure_ascii=False)

    def export(p):
        return _export(p, use_cache=bool(lvenv.LV_ROOT and p.startswith(lvenv.LV_ROOT)))

    col, structure = lvdoc.collect(
        tp, export, lvenv.LV_ROOT,
        {"en": "no error", "es": "sin error", "de": "kein Fehler"}[language],
        lvclass.vi_owning_library)
    t_read = time.time() - t0
    info = lvdoc.target_info(tp)
    if target_description:
        info["description"] = target_description
    derived = []
    for v in col.vis:
        d = (descriptions or {}).get(v["name"]) or (descriptions or {}).get(v["qualified_name"])
        if d:
            v["description"] = d
            v["description_derived"] = True
            derived.append(v["name"])
    # nombres repetidos (Export.vi en varias clases): el título lleva la clase o librería dueña
    seen = {}
    for v in col.vis:
        seen[v["name"]] = seen.get(v["name"], 0) + 1
    for v in col.vis:
        if seen[v["name"]] > 1:
            parts = v["qualified_name"].split(":")
            if len(parts) > 1:
                v["name"] = parts[-2] + ":" + parts[-1]
    notes, img_failed, printed = [], [], 0
    work = os.path.join(lvenv.WORK, "lvdoc-%d" % os.getpid())
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    if include_images and col.vis:
        printed, img_failed, note = _print_vi_images(col.vis, os.path.join(work, "img"))
        if note:
            notes.append(note)
    elif not include_images:
        notes.append({"en": "Icons and connector panes were not requested (no LabVIEW).",
                      "es": "No se pidieron iconos ni paneles de conectores (sin LabVIEW).",
                      "de": "Icons und Connector Panes wurden nicht angefordert."}[language])
    base = os.path.splitext(os.path.basename(tp))[0]
    data = {
        "title": title or base,
        "language": language,
        "generated": lvdoc.today(),
        "target": info,
        "structure": structure,
        "classes": col.classes,
        "vis": col.vis,
        "non_public": col.non_public,
        "unreadable": col.unreadable,
        "missing_files": col.missing,
        "notes": notes,
    }
    if language == "es":
        data["labels"] = lvdoc.LABELS_ES
    out = _abs(output_docx) if output_docx else lvdoc.default_output(tp, language)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    jp = os.path.join(work, "data.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    r = subprocess.run([lvenv.VENV_PY, "-I", DOC_GENERATOR, jp, out,
                        "--structure-out", os.path.join(work, "structure.png"),
                        "--uml-out", os.path.join(work, "uml.png"), "--browser", browser],
                       capture_output=True, text=True, timeout=600)
    lines = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip()]
    ok = r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0
    small = []
    for ln in lines:
        m = re.match(r"\[\S+\]\s+(structure|uml)\s*:.*shown at (\d+)%", ln)
        if m and int(m.group(2)) < 35:
            small.append("%s diagram shown at %s%%: too small to read on paper; document the "
                         "sub-libraries or classes separately" % (m.group(1), m.group(2)))
    pdf_out, pdf_msg = None, ""
    if ok and pdf:
        pdf_out = os.path.splitext(out)[0] + ".pdf"
        if not shutil.which("soffice"):
            pdf_out, pdf_msg = None, "no hay LibreOffice (soffice) para exportar el PDF"
        else:
            rp = subprocess.run(["/usr/bin/python3", "-I",
                                 os.path.join(lvenv.HERE, "docx2pdf_lo.py"), out, pdf_out,
                                 os.path.join(work, "lo")],
                                capture_output=True, text=True, timeout=300)
            pdf_msg = (rp.stdout + rp.stderr).strip()[-400:]
            if rp.returncode != 0 or not os.path.exists(pdf_out):
                pdf_out = None
    if ok:
        shutil.rmtree(work, ignore_errors=True)
    return json.dumps({
        "ok": ok,
        "docx": out if ok else None,
        "pdf": pdf_out,
        "pdfLog": pdf_msg or None,
        "generator": lines[-12:],
        "publicVIs": len(col.vis),
        "classes": [c["name"] for c in col.classes],
        "nonPublic": len(col.non_public),
        "connectorPanes": printed,
        "imagesFailed": img_failed,
        "withoutDescription": [v["name"] for v in col.vis if not v["description"]],
        "targetWithoutDescription": not info.get("description"),
        "derivedDescriptions": derived,
        "unreadable": col.unreadable,
        "missingFiles": col.missing,
        "notes": notes,
        "warnings": small,
        "workDir": None if ok else work,
        "seconds": round(time.time() - t0, 1),
        "secondsReadingVIs": round(t_read, 1),
    }, ensure_ascii=False, indent=1)


# ------------------------------------------------------------------ DQMH (Delacor 7.x)
_DQMH_ERR = ("DQMH no está disponible: instala DQMH 7.x con VIPM y vuelve a correr setup.sh "
             "(construye los auxiliares lvdqmh_* solo si encuentra DQMH)")


def _dqmh_missing():
    if not os.path.exists(os.path.join(lvenv.HELPERS, "lvdqmh_new_module_dqmh7.vi")):
        return {"ok": False, "error": _DQMH_ERR}
    return None


class _UserProject:
    """El proyecto DEL USUARIO como proyecto activo: el scripting de Delacor solo trabaja
    sobre el proyecto activo. Al salir se cierra (guardándolo) y se barren del .lvproj las
    entradas de auxiliares o portadores que LabVIEW haya adoptado."""

    def __init__(self, path, steps):
        self.path, self.steps = path, steps

    def __enter__(self):
        _close_active_project()
        res = _open_project(self.path)
        self.steps.append({"step": "openProject", **res})
        if not res["ok"]:
            _close_active_project()
            raise RuntimeError("LabVIEW no pudo abrir %s: %s" % (self.path, res))
        return self

    def __exit__(self, *exc):
        self.steps.append({"step": "closeProject", **_close_active_project()})
        swept = lvdqmh.sweep_project(self.path, [lvenv.HELPERS, lvenv.WORK])
        if swept:
            self.steps.append({"step": "sweepProject", "removed": swept})
        return False


def _dirty(pattern, save):
    res, txt = _call("lvdqmh_dirty_members", {"name pattern": pattern, "save?": save},
                     timeout=600)
    if res is None:
        return None, {"cli": txt[-1500:]}
    return res.get("dirty VIs") or [], _error_of(res, "error out")


def _module_patterns(module):
    lib = lvdqmh.library_name(module)
    return ["^%s:" % re.escape(lib),
            "^%s$" % re.escape("Test %s API.vi" % lvdqmh.bare_module(module))]


def _dirty_module(module, save, steps):
    """VIs del módulo (y su tester) con cambios sin guardar; con save=True los guarda."""
    found = []
    for pat in _module_patterns(module):
        names, err = _dirty(pat, save)
        if names is None or err:
            steps.append({"step": "saveModule" if save else "checkDirty", "pattern": pat,
                          "error": err})
            return None
        found += names
    if save:
        steps.append({"step": "saveModule", "saved": found})
    return found


def _project_check(project_path, module=None):
    pp = _abs(project_path)
    if not pp.lower().endswith(".lvproj"):
        return pp, None, {"ok": False, "error": "%s no termina en .lvproj" % pp}
    if module is None:
        return pp, None, None
    if not os.path.exists(pp):
        return pp, None, {"ok": False, "error": "no existe %s" % pp}
    lib = lvdqmh.module_library(pp, module)
    if not lib:
        return pp, None, {"ok": False, "error": "el proyecto no lista la librería %s"
                          % lvdqmh.library_name(module),
                          "librariesInProject": lvdqmh.project_libraries(pp)}
    return pp, lib, None


def _snapshot(folder):
    return {f: os.path.getmtime(os.path.join(folder, f)) for f in os.listdir(folder)}


def _module_state(lib):
    main = os.path.join(os.path.dirname(lib), "Main.vi")
    tester = lvdqmh.tester_path(lib)
    out = {"mainVi": main, "mainViExecState": _exec_state(main).get("execState")}
    if tester:
        out["tester"] = tester
        out["testerExecState"] = _exec_state(tester).get("execState")
    return out


@mcp.tool()
def create_dqmh_module(project_path: str, module_name: str, module_type: str = "Singleton",
                       include_do_something: bool = True, save_folder: str = "",
                       description: str = "") -> dict:
    """Crea un módulo DQMH 7.x nuevo con el scripting de Delacor (lo mismo que el diálogo
    "Add New DQMH Module", sin ventana). module_type: plantilla del catálogo (Singleton,
    Cloneable). save_folder: carpeta del módulo (por defecto <carpeta del proyecto>/Libraries/
    <Nombre>; relativa = respecto al proyecto). project_path: .lvproj (se crea si no existe);
    el módulo queda en sus carpetas virtuales Modules y Testers. Tarda 1-2 minutos. Se
    verifica que Main.vi y el tester queden ejecutables."""
    miss = _dqmh_missing()
    if miss:
        return miss
    pp, _, bad = _project_check(project_path)
    if bad:
        return bad
    name = lvdqmh.bare_module(module_name)
    p = lvdqmh.name_problem(name, "El nombre del módulo")
    if p:
        return {"ok": False, "error": p}
    try:
        description.encode("cp1252")
    except UnicodeEncodeError:
        return {"ok": False, "error": "description tiene caracteres fuera de Windows-1252"}
    projdir = os.path.dirname(pp)
    folder = (os.path.join(projdir, "Libraries", name) if not save_folder.strip() else
              os.path.normpath(os.path.join(projdir, os.path.expanduser(save_folder.strip()))))
    if os.path.isdir(folder) and os.listdir(folder):
        return {"ok": False, "error": "la carpeta %s ya existe y no está vacía" % folder}
    if lvdqmh.module_library(pp, name) or any(
            (n or "").lower() == lvdqmh.library_name(name).lower()
            for n in lvdqmh.project_libraries(pp)):
        return {"ok": False, "error": "el proyecto ya tiene una librería %s"
                % lvdqmh.library_name(name)}
    steps = []
    if not os.path.exists(pp):
        lvclass.write_project(pp, [])
        steps.append({"step": "createProject", "path": pp})
    t0 = time.time()
    inputs = {"Module Name": name, "Module Save Path": folder, "Module Type Index": 0,
              "Include Do Something": include_do_something, "Script?": False,
              "Module Description": description, "Virtual Folder for Module Library": "",
              "Virtual Folder for Module Tester": ""}
    try:
        with _UserProject(pp, steps):
            res, txt = _call("lvdqmh_new_module_dqmh7", inputs, timeout=600)
            if res is None:
                return {"ok": False, "steps": steps, "cli": txt[-2000:]}
            types = res.get("Type Strings") or []
            try:
                inputs["Module Type Index"] = lvdqmh.pick(types, module_type, "El tipo de módulo")
            except ValueError as e:
                return {"ok": False, "steps": steps, "error": str(e), "moduleTypes": types}
            inputs["Script?"] = True
            os.makedirs(folder, exist_ok=True)
            res, txt = _call("lvdqmh_new_module_dqmh7", inputs, timeout=900)
            if res is None:
                return {"ok": False, "steps": steps, "cli": txt[-2000:]}
            err = _error_of(res, "error out")
            steps.append({"step": "scriptModule", "scripted": res.get("Scripted?"),
                          "type": types[inputs["Module Type Index"]], "error": err})
            if err or not res.get("Scripted?"):
                return {"ok": False, "steps": steps, "error": err or "Delacor no creó el módulo"}
            _dirty_module(name, True, steps)
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "error": str(e)}
    lib = os.path.join(folder, name + ".lvlib")
    out = {"ok": os.path.exists(lib), "module": lvdqmh.library_name(name), "library": lib,
           "project": pp, "folder": folder, "files": len(os.listdir(folder)) if
           os.path.isdir(folder) else 0, "steps": steps}
    out.update(_module_state(lib))
    if (out.get("mainViExecState") or "").startswith("bad") or \
            (out.get("testerExecState") or "").startswith("bad"):
        out["ok"] = False
        out["error"] = "Main.vi o el tester no quedaron ejecutables"
    out["seconds"] = round(time.time() - t0, 1)
    return out


@mcp.tool()
def add_dqmh_events(project_path: str, module_name: str, events: list[dict]) -> dict:
    """Añade eventos a un módulo DQMH con el Event Scripter de Delacor (sin ventana).
    events: [{name, type, arguments, reply, round_trip_broadcast, description,
    tester_button, scoping, consuming_loop}].
      type: Request | Broadcast | Request and Wait for Reply | Round Trip.
      arguments / reply: campos 'tipo.nombre' separados por comas, como los de una clase
        ("double.Setpoint,string.Unit"); reply solo en Request and Wait for Reply y Round Trip.
      round_trip_broadcast: nombre del broadcast que crea un Round Trip (obligatorio ahí).
      scoping: Public Request (defecto) | Private Request | Local Instance (solo peticiones).
    Cablea en el tester los argumentos de cada petición y guarda el módulo. Un Request and
    Wait for Reply deja Main.vi roto hasta que pones su código con place_dqmh_handler."""
    miss = _dqmh_missing()
    if miss:
        return miss
    pp, lib, bad = _project_check(project_path, module_name)
    if bad:
        return bad
    if not events:
        return {"ok": False, "error": "events vacío"}
    existing = lvdqmh.event_names(lib)
    norm = []
    for e in events:
        ev, p = lvdqmh.normalize_event(e, existing | {n["name"].lower() for n in norm}
                                       | {n["roundTripBroadcast"].lower() for n in norm if
                                          n["roundTripBroadcast"]})
        if p:
            return {"ok": False, "error": p, "existingEvents": sorted(existing)}
        norm.append(ev)
    module = lvdqmh.library_name(module_name)
    folder = os.path.dirname(lib)
    tester = lvdqmh.tester_path(lib)
    steps, done = [], []
    t0 = time.time()
    try:
        with _UserProject(pp, steps):
            dirty = _dirty_module(module_name, False, steps)
            if dirty is None:
                return {"ok": False, "steps": steps, "error": "no se pudo revisar el módulo"}
            if dirty:
                return {"ok": False, "steps": steps, "dirtyVIs": dirty, "error":
                        "el módulo tiene cambios sin guardar; guárdalos o ciérralos antes"}
            for ev in norm:
                work = _work("dqmh-" + ev["name"])
                carriers = {}
                for key, fields in (("Arguments VI Path", ev["arguments"]),
                                    ("Reply Payload VI Path", ev["reply"])):
                    x = os.path.join(work, key.split()[0] + ".xml")
                    vi = x[:-4] + ".vi"
                    open(x, "w", encoding="utf-8").write(lvclass.carrier_aixml("c", fields))
                    rc, so, se = lvenv.run_engine("aixml2vi.py", [x, vi], timeout=300)
                    if not os.path.exists(vi):
                        return {"ok": False, "steps": steps, "eventsDone": done,
                                "error": "no se pudo componer el portador de %s: %s"
                                % (ev["name"], (se or so)[-800:])}
                    carriers[key] = vi
                before = _snapshot(folder)
                res, txt = _call("lvdqmh_script_new_event_dqmh7", {
                    "Module Name": module, "Event Name": ev["name"],
                    "Event Type": ev["typeIndex"], "Event Description": ev["description"],
                    "Round Trip Broadcast Name": ev["roundTripBroadcast"],
                    "Add Tester Button": ev["testerButton"],
                    "Request Scoping": ev["scopingIndex"],
                    "Request Consuming Loop": ev["consumingLoop"], "Script?": True, **carriers},
                    timeout=900)
                if res is None:
                    return {"ok": False, "steps": steps, "eventsDone": done, "cli": txt[-2000:]}
                err = _error_of(res, "error out")
                new = sorted(set(os.listdir(folder)) - set(before))
                entry = {"event": ev["name"], "type": ev["type"], "scripted": res.get("Scripted?"),
                         "newFiles": new, "error": err}
                if res.get("Module Index", 0) < 0:
                    entry["error"] = "Delacor no encuentra el módulo %s en el proyecto" % module
                exp = lvdqmh.EXPECTED_NEW_FILES[ev["typeIndex"]]
                if not err and len(new) != exp:
                    entry["warning"] = "se esperaban %d archivos nuevos, hay %d" % (exp, len(new))
                if entry["error"] or not res.get("Scripted?"):
                    steps.append({"step": "scriptEvent", **entry})
                    _dirty_module(module_name, True, steps)
                    return {"ok": False, "steps": steps, "eventsDone": done,
                            "error": entry["error"] or "Delacor no creó %s" % ev["name"]}
                _dirty_module(module_name, True, steps)
                if ev["typeIndex"] != 1 and ev["arguments"] and ev["testerButton"] and tester:
                    res, txt = _call("lvdqmh_wire_tester_event", {
                        "Tester VI Path": tester, "Event VI Name": "%s:%s.vi" % (module, ev["name"]),
                        "Create Constants?": False}, timeout=600)
                    if res is None:
                        entry["tester"] = {"cli": txt[-800:]}
                    else:
                        entry["tester"] = {"wired": res.get("Terminals Wired"),
                                           "error": _error_of(res, "error out")}
                        _dirty(r"^%s$" % re.escape(os.path.basename(tester)), True)
                if ev["typeIndex"] != 1:
                    entry["handlerPending"] = True
                done.append(entry)
                shutil.rmtree(work, ignore_errors=True)
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "eventsDone": done, "error": str(e)}
    out = {"ok": True, "module": module, "project": pp, "events": done, "steps": steps}
    out.update(_module_state(lib))
    todo = []
    pending = [d["event"] for d in done if d.get("handlerPending")]
    if pending:
        todo.append("Frames de Main.vi con #CodeNeeded (%s): escribe un VI handler (entradas = "
                    "argumentos, salidas = campos de respuesta, con error in/out) y ponlo con "
                    "place_dqmh_handler. Un Request and Wait for Reply deja Main.vi roto hasta "
                    "entonces." % ", ".join(pending))
    bcs = [e["name"] for e in norm if e["typeIndex"] == 1] + \
          [e["roundTripBroadcast"] for e in norm if e["typeIndex"] == 3]
    loose = [e["name"] for e in norm if e["typeIndex"] == 1 and e["arguments"]]
    if loose:
        todo.append("Broadcast con argumentos (%s): Delacor deja en Main.vi una llamada suelta "
                    "con #CodeNeeded y sus entradas sin cablear, y Main.vi queda roto hasta que "
                    "pongas esa llamada donde el módulo debe dispararlo (p. ej. dentro de un "
                    "handler). No se automatiza: dónde se emite es decisión del diseño."
                    % ", ".join(loose))
    if bcs:
        todo.append("Tester: DQMH 7 añade un frame por broadcast (%s) con un Format Into String "
                    "#DQMH_CodeNeeded sin cablear; el tester queda roto hasta cablear ahí los "
                    "datos del broadcast o borrar ese nodo." % ", ".join(bcs))
    if todo:
        out["completionNeeded"] = todo
    if (out.get("testerExecState") or "").startswith("bad") and not bcs:
        out["warning"] = "el tester no quedó ejecutable"
    out["seconds"] = round(time.time() - t0, 1)
    return out


def _frame_inputs(main, frame, dry=True):
    return {"Main VI Path": main, "Frame Name": frame, "Dry Run": dry,
            "Arg Source Class": "NamedUnbundler", "Reply Sink Class": "NamedBundler",
            "Merge Sink Class": lvdqmh.MERGE_ERRORS_CLASS, "Error Source Class": ""}


@mcp.tool()
def place_dqmh_handler(project_path: str, module_name: str, event_name: str,
                       handler_vi_path: str, dry_run: bool = False) -> dict:
    """Pone un VI handler en el frame del evento dentro de Main.vi del módulo (el que dejó
    #CodeNeeded) y lo cablea por NOMBRE: cada entrada del handler (salvo error in) a un
    argumento del mensaje con ese nombre; cada campo de la respuesta a una salida del handler
    con ese nombre; el campo 'error' de la respuesta a su error out; error in/out en serie
    con el error del frame. Borra el texto #CodeNeeded y guarda. dry_run=true solo enseña el
    plan. El handler se escribe antes (generate_vi) y es un VI normal."""
    miss = _dqmh_missing()
    if miss:
        return miss
    pp, lib, bad = _project_check(project_path, module_name)
    if bad:
        return bad
    handler = _abs(handler_vi_path)
    if not os.path.exists(handler):
        return {"ok": False, "error": "no existe %s" % handler}
    event = (event_name or "").strip()
    if event.lower().endswith(".vi"):
        event = event[:-3]
    if not event:
        return {"ok": False, "error": "event_name vacío"}
    main = os.path.join(os.path.dirname(lib), "Main.vi")
    rc, so, se = _export(handler)
    if rc != 0:
        return {"ok": False, "error": "no se pudo leer el handler: %s" % (se or so)[-800:]}
    h_in, h_out = lvdqmh.terminals_from_aixml(so)
    h_in, h_out = [t["name"] for t in h_in], [t["name"] for t in h_out]
    steps = []
    t0 = time.time()
    try:
        with _UserProject(pp, steps):
            dirty = _dirty_module(module_name, False, steps)
            if dirty:
                return {"ok": False, "steps": steps, "dirtyVIs": dirty, "error":
                        "el módulo tiene cambios sin guardar; guárdalos o ciérralos antes"}
            frame = '"%s"' % event
            res, txt = _call("lvdqmh_place_frame_handler", _frame_inputs(main, frame), timeout=600)
            if res is None:
                return {"ok": False, "steps": steps, "cli": txt[-2000:]}
            frames = res.get("Frame Names Seen") or []
            real = lvdqmh.frame_name_for(frames, event)
            if real is None:
                return {"ok": False, "steps": steps, "error": "Main.vi no tiene el frame \"%s\""
                        % event, "framesSeen": sorted({f.strip() for f in frames
                                                       if f.strip().startswith('"')})}
            if real != frame:
                res, txt = _call("lvdqmh_place_frame_handler", _frame_inputs(main, real),
                                 timeout=600)
                if res is None:
                    return {"ok": False, "steps": steps, "cli": txt[-2000:]}
            err = _error_of(res, "error out")
            if err:
                return {"ok": False, "steps": steps, "error": err}
            classes = res.get("Node Classes") or []
            args = [lvdqmh.unmarked(a) for a in res.get("Arg Source Terminals") or []]
            replies, fed = lvdqmh.split_reply_sinks(res.get("Reply Sink Terminals") or [])
            plan = lvdqmh.plan(event, h_in, h_out, args, replies)
            merge = lvdqmh.MERGE_ERRORS_CLASS in classes
            splice = plan["errorIn"] and "error out" in h_out and not merge
            detail = {"mainVi": main, "frame": real.strip(), "handler": handler,
                      "arguments": [a for a in args if a not in lvdqmh.PLUMBING],
                      "replyFields": [r for r in replies if r not in lvdqmh.PLUMBING],
                      "replyFieldsAlreadyFed": fed, "handlerInputs": h_in,
                      "handlerOutputs": h_out,
                      "plan": {"arguments": plan["arguments"], "errorIn": plan["errorIn"],
                               "replies": ["%s->%s" % r for r in plan["replies"]],
                               "errorChain": "en serie (splice)" if splice else
                               ("Merge Errors" if merge else "error in")}}
            if plan["warnings"]:
                detail["warnings"] = plan["warnings"]
            if "SubVI" in classes:
                return {"ok": False, "steps": steps, **detail,
                        "error": "el frame ya tiene código (un subVI); no se toca"}
            if plan["problems"]:
                return {"ok": False, "steps": steps, **detail, "problems": plan["problems"],
                        "error": "los nombres del handler no casan con el mensaje"}
            if dry_run:
                return {"ok": True, "dryRun": True, "steps": steps, **detail}
            run = _frame_inputs(main, real, dry=False)
            run.update({
                "Handler VI Path": handler, "Error Source Class": "Function",
                "Delete Text Pattern": lvdqmh.CODE_NEEDED, "Arg Names": plan["arguments"],
                "Error Sources": ["error out"] if plan["errorIn"] and not splice else [],
                "Error Sinks": ["error in"] if plan["errorIn"] and not splice else [],
                "Splice Names": ["error out", "error in", "error out"] if splice else [],
                "Reply Sources": [r[0] for r in plan["replies"]],
                "Reply Sinks": [r[1] for r in plan["replies"]],
                "Merge Sources": ["error out"] if merge else [],
                "Merge Sinks": ["error in"] if merge else []})
            res, txt = _call("lvdqmh_place_frame_handler", run, timeout=900)
            if res is None:
                return {"ok": False, "steps": steps, **detail, "cli": txt[-2000:]}
            err = _error_of(res, "error out")
            connected = res.get("Connected") or []
            missing = res.get("Missing") or []
            placement = res.get("Placement") or ""
            spliced = res.get("Splice") or ""
            steps.append({"step": "placeHandler", "connected": connected, "missing": missing,
                          "placement": placement, "splice": spliced or None, "error": err})
            _dirty_module(module_name, True, steps)
            _dirty(r"^%s$" % re.escape(os.path.basename(main)), True)
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "error": str(e)}
    expected = (len(plan["arguments"]) + (1 if plan["errorIn"] and not splice else 0)
                + len(plan["replies"]) + (1 if merge else 0))
    state = _exec_state(main)
    out = {"ok": (not err and not missing and len(connected) >= expected
                  and placement.startswith("inside;")
                  and (not splice or spliced.startswith("spliced;"))),
           "module": lvdqmh.library_name(module_name), **detail, "connected": connected,
           "missing": missing, "placement": placement, "mainViExecState": state.get("execState"),
           "steps": steps, "seconds": round(time.time() - t0, 1)}
    if err:
        out["error"] = err
    if not state.get("executable"):
        out["mainViErrors"] = state.get("errors") or state.get("details")
    return out


def _event_edit(project_path, module_name, helper, inputs, what):
    miss = _dqmh_missing()
    if miss:
        return miss, None, None
    pp, lib, bad = _project_check(project_path, module_name)
    if bad:
        return bad, None, None
    module = lvdqmh.library_name(module_name)
    folder = os.path.dirname(lib)
    steps = []
    t0 = time.time()
    before = _snapshot(folder)
    state_before = _module_state(lib)
    try:
        with _UserProject(pp, steps):
            dirty = _dirty_module(module_name, False, steps)
            if dirty:
                return {"ok": False, "steps": steps, "dirtyVIs": dirty, "error":
                        "el módulo tiene cambios sin guardar; guárdalos o ciérralos antes"}, None, None
            res, txt = _call(helper, {"Module Name": module, "Script?": True, **inputs},
                             timeout=900)
            if res is None:
                return {"ok": False, "steps": steps, "cli": txt[-2000:]}, None, None
            err = _error_of(res, "error out")
            steps.append({"step": what, "scripted": res.get("Scripted?"), "error": err})
            _dirty_module(module_name, True, steps)
            if not err and res.get("Scripted?"):
                # como Zühlke: la librería se guarda aparte (el .lvlib no sale como VI sucio)
                sv, txt = _call("lvdqmh_save_library", {"library path": lib}, timeout=300)
                steps.append({"step": "saveLibrary",
                              "error": _error_of(sv, "error out") if sv else txt[-500:]})
    except RuntimeError as e:
        return {"ok": False, "steps": steps, "error": str(e)}, None, None
    after = _snapshot(folder)
    out = {"ok": not err and bool(res.get("Scripted?")), "module": module, "project": pp,
           "removedFiles": sorted(set(before) - set(after)),
           "newFiles": sorted(set(after) - set(before)), "steps": steps}
    if err:
        out["error"] = err
    elif not res.get("Scripted?"):
        out["error"] = "Delacor no hizo el cambio"
    out.update(_module_state(lib))
    out["mainViExecStateBefore"] = state_before.get("mainViExecState")
    out["testerExecStateBefore"] = state_before.get("testerExecState")
    out["seconds"] = round(time.time() - t0, 1)
    return out, res, lib


@mcp.tool()
def remove_dqmh_event(project_path: str, module_name: str, event_name: str) -> dict:
    """Quita un evento (petición o broadcast) de un módulo DQMH con el scripting de
    Delacor: borra sus VIs y .ctl, su frame en Main.vi y su botón del tester."""
    ev = (event_name or "").strip()
    if ev.lower().endswith(".vi"):
        ev = ev[:-3]
    _, _, bad = _project_check(project_path, module_name)
    if not bad:
        lib = lvdqmh.module_library(_abs(project_path), module_name)
        if ev.lower() not in lvdqmh.event_names(lib):
            return {"ok": False, "error": "el módulo no tiene el evento '%s'" % ev,
                    "events": sorted(lvdqmh.event_names(lib))}
    out, res, lib = _event_edit(project_path, module_name, "lvdqmh_remove_event_dqmh7",
                                {"Event Name": ev + ".vi"}, "removeEvent")
    if res is not None:
        if res.get("Dependent Broadcast?"):
            out["dependentBroadcasts"] = res.get("Dependent Broadcast Names")
        if ev.lower() in lvdqmh.event_names(lib):
            out["ok"] = False
            out["error"] = "el evento sigue en la librería"
        broken = [k for k in ("mainViExecState", "testerExecState")
                  if (out.get(k) or "").startswith("bad")
                  and not (out.get(k + "Before") or "").startswith("bad")]
        if out.get("ok") and broken:
            out["completionNeeded"] = (
                "Delacor no limpia todo al quitar un evento (igual en el diálogo, que abre la "
                "Error List): en Main.vi puede quedar la llamada suelta #CodeNeeded de un "
                "broadcast o el frame de la petición con un texto #Code_Review_Todo, y en el "
                "tester un frame 'Unknown Event' o un subVI que falta. Bórralos en LabVIEW. "
                "Quedaron rotos: %s." % ", ".join(broken))
    return out


@mcp.tool()
def rename_dqmh_event(project_path: str, module_name: str, event_name: str,
                      new_name: str, description: str = "") -> dict:
    """Renombra un evento de un módulo DQMH con el scripting de Delacor (VIs, .ctl, frame de
    Main.vi y tester). description: descripción nueva (vacía = la deja Delacor)."""
    ev, nn = (event_name or "").strip(), (new_name or "").strip()
    ev, nn = [x[:-3] if x.lower().endswith(".vi") else x for x in (ev, nn)]
    p = lvdqmh.name_problem(nn, "El nombre nuevo")
    if p:
        return {"ok": False, "error": p}
    _, _, bad = _project_check(project_path, module_name)
    if not bad:
        lib = lvdqmh.module_library(_abs(project_path), module_name)
        names = lvdqmh.event_names(lib)
        if ev.lower() not in names:
            return {"ok": False, "error": "el módulo no tiene el evento '%s'" % ev,
                    "events": sorted(names)}
        if nn.lower() in names:
            return {"ok": False, "error": "ya existe un evento '%s'" % nn}
    out, res, lib = _event_edit(project_path, module_name, "lvdqmh_rename_event_dqmh7",
                                {"Event Name": ev + ".vi", "New Event Name": nn,
                                 "Event Description": description}, "renameEvent")
    if res is not None and out.get("ok"):
        names = lvdqmh.event_names(lib)
        if nn.lower() not in names or ev.lower() in names:
            out["ok"] = False
            out["error"] = "la librería no muestra el nombre nuevo"
    if out.get("ok"):
        out["note"] = ("Delacor renombra VIs y .ctl, pero el frame de Main.vi (selector y "
                       "etiqueta), la cadena del mensaje y el botón del tester siguen con el "
                       "nombre viejo; place_dqmh_handler busca el frame por el nombre VIEJO.")
    return out


@mcp.tool()
def remove_dqmh_do_something(project_path: str, module_name: str) -> dict:
    """Quita del módulo DQMH los eventos de ejemplo de la plantilla (Do Something y
    compañía) con el scripting de Delacor, como el menú "Remove Do Something"."""
    out, res, _ = _event_edit(project_path, module_name, "lvdqmh_remove_do_something_dqmh7",
                              {}, "removeDoSomething")
    return out


@mcp.tool()
def describe_dqmh_module(project_path: str, module_name: str) -> dict:
    """Lee un módulo DQMH sin modificarlo: tipo (Singleton/Cloneable), peticiones y
    broadcasts con sus argumentos y su respuesta (de los VIs de la API pública), su origen
    (framework = de DQMH, example = Do Something, user = tuyos) y rutas de Main.vi y del
    tester. Sin LabVIEW."""
    pp, lib, bad = _project_check(project_path, module_name)
    if bad:
        return bad
    import concurrent.futures as cf
    info, req, bc = lvdqmh.module_events(lib)

    def read(e):
        rc, so, se = _export(e["path"], use_cache=True)
        if rc != 0:
            return e, None, None
        return (e,) + lvdqmh.terminals_from_aixml(so, any_level=True)

    std_in = {"error in", "Module ID", "wait for reply (T)"}
    std_out = {"error out", "timed out?"}
    with cf.ThreadPoolExecutor(8) as ex:
        rows = list(ex.map(read, req + bc))
    cloneable = False
    requests, broadcasts = [], []
    for e, ins, outs in rows:
        d = {"name": e["name"], "origin": e["origin"]}
        if ins is None:
            d["unreadable"] = True
        else:
            cloneable = cloneable or any(t["name"] == "Module ID" for t in ins)
            d["arguments"] = ["%s.%s" % (t["type"], t["name"]) for t in ins
                              if t["name"] not in std_in]
        if e in req:
            if ins is not None:
                d["type"] = lvdqmh.classify_request(ins, outs)
                rep = ["%s.%s" % (t["type"], t["name"]) for t in outs if t["name"] not in std_out]
                if rep:
                    d["reply"] = rep
            requests.append(d)
        else:
            broadcasts.append(d)
    return {"ok": True, "module": info["library"], "library": lib,
            "type": "Cloneable" if cloneable else "Singleton",
            "description": info.get("description"),
            "mainVi": os.path.join(os.path.dirname(lib), "Main.vi"),
            "tester": lvdqmh.tester_path(lib), "requests": requests, "broadcasts": broadcasts}


def _workers_missing():
    if not lvenv.LV_ROOT:
        return "LabVIEW no está instalado"
    if not lvworkers.workers_installed(lvenv.LV_ROOT):
        return ("Workers no está instalado: instala sc_workers_framework_core (y "
                "sc_workers_development_tools) con VIPM")
    return None


@mcp.tool()
def list_workers_examples() -> dict:
    """Lista los proyectos de ejemplo de Workers 5 (Scarfe Controls) que
    create_workers_example sabe crear y si están instalados. Sin LabVIEW."""
    miss = _workers_missing()
    if miss and not lvenv.LV_ROOT:
        return {"ok": False, "error": miss}
    return {"ok": miss is None, "workersInstalled": miss is None,
            "examples": lvworkers.catalog(lvenv.LV_ROOT), **({"error": miss} if miss else {})}


@mcp.tool()
def create_workers_example(example: str, dest_folder: str, project_name: str = "",
                           verify: bool = True) -> dict:
    """Crea un proyecto de ejemplo de Workers 5 en Linux, lo mismo que el diálogo
    'Create Example Projects' de Workers (que en Linux falla con error 7 porque arma
    rutas con \\). Copia el ejemplo a dest_folder/project_name/project_name.lvproj y
    reescribe los enlaces del proyecto que salen de la carpeta (../../../../../vi.lib/...)
    a /<vilib>/... No modifica nada instalado por Workers.
    example: fundamentals | continuous-measurement | hal-dmm | message-pump |
    tcp-server-client (o el título que muestra Workers). project_name vacío = el
    título del ejemplo. verify=True abre cada VI de Launchers/ en LabVIEW y dice si
    es ejecutable."""
    miss = _workers_missing()
    if miss:
        return {"ok": False, "error": miss}
    key = lvworkers.resolve_key(example)
    if not key:
        return {"ok": False, "error": "ejemplo desconocido: %r" % example,
                "examples": sorted(lvworkers.EXAMPLES)}
    folder, proj, title = lvworkers.EXAMPLES[key]
    if not os.path.isfile(os.path.join(lvenv.LV_ROOT, folder, proj)):
        return {"ok": False, "error": "el ejemplo %s no está instalado (%s)"
                % (key, os.path.join(lvenv.LV_ROOT, folder))}
    name = project_name or title
    bad = lvworkers.name_problem(name)
    if bad:
        return {"ok": False, "error": bad}
    dest = _abs(dest_folder)
    if not os.path.isdir(dest):
        return {"ok": False, "error": "la carpeta base no existe: %s" % dest}
    if os.path.exists(os.path.join(dest, name)):
        return {"ok": False, "error": "ya existe %s: elige otro nombre"
                % os.path.join(dest, name)}
    t0 = time.time()
    res = lvworkers.create(lvenv.LV_ROOT, key, dest, name)
    res["ok"] = True
    if verify:
        checks = {}
        for vi in res["launchers"]:
            st = _exec_state(vi)
            checks[os.path.basename(vi)] = st.get("execState", st)
            if not str(checks[os.path.basename(vi)]).startswith("idle"):
                res["ok"] = False
                res.setdefault("broken", {})[os.path.basename(vi)] = st
        res["launcherState"] = checks
    res["seconds"] = round(time.time() - t0, 1)
    res["next"] = ("Abre %s en LabVIEW y ejecuta un VI de Launchers/." % res["project"])
    return res


def _member_errors(out: dict, step: str) -> list:
    errs = []
    for p, e in zip(out.get("Saved Paths", []), out.get("Member Errors", [])):
        if e.get("status") and "Not A Path" not in str(p):
            errs.append({"file": os.path.basename(str(p)), "step": step, "error": e})
    return errs


@mcp.tool()
def create_worker(project_path: str, worker_name: str, folder: str = "",
                  verify: bool = True) -> dict:
    """Crea un worker nuevo de Workers 5 en Linux, lo que hace el diálogo 'Create New Worker'
    de Workers (protegido con contraseña y que en Linux falla con error 7). Parte de la
    plantilla de Workers (vi.lib/addons/_Workers/Templates/Worker, sin contraseña): crea
    <folder>/<worker_name>.lvclass, hija de Workers.lvlib:Worker.lvclass, con Main.vi,
    Initialization Data.ctl y Response Cases.ctl, y la agrega al proyecto (My Computer).
    folder vacío = <carpeta del proyecto>/Workers/<worker_name>. La plantilla instalada no
    se modifica: queda de solo lectura mientras LabVIEW trabaja y se compara byte a byte
    antes y después.
    verify=True comprueba que Main.vi es ejecutable y ARRANCA el worker como Head Worker
    6 s con un launcher de prueba (lo hace solo con el LabVIEW sin ventana, que luego se
    cierra; con tu LabVIEW con ventana abierto esa prueba se omite).
    Si tienes el proyecto abierto en LabVIEW, ciérralo antes (sin guardar) y vuelve a
    abrirlo después: el .lvproj se edita como texto."""
    miss = _workers_missing()
    if miss:
        return {"ok": False, "error": miss}
    root = lvenv.LV_ROOT
    tdir = lvworkers.template_dir(root)
    if not all(os.path.isfile(os.path.join(tdir, f)) for f in
               [lvworkers.WORKER_TEMPLATE_CLASS] + lvworkers.WORKER_FILES):
        return {"ok": False, "error": "no encuentro la plantilla de worker de Workers en %s"
                % tdir}
    bad = lvworkers.name_problem(worker_name)
    if bad:
        return {"ok": False, "error": bad.replace("del proyecto", "del worker")}
    if worker_name.lower().endswith(".lvclass"):
        worker_name = worker_name[:-8]
    proj = _abs(project_path)
    if not (proj.endswith(".lvproj") and os.path.isfile(proj)):
        return {"ok": False, "error": "no existe el proyecto %s" % proj}
    dest = _abs(folder) if folder else os.path.join(os.path.dirname(proj), "Workers",
                                                     worker_name)
    cls = os.path.join(dest, worker_name + ".lvclass")
    if os.path.exists(dest):
        return {"ok": False, "error": "ya existe %s: elige otro nombre o carpeta" % dest}
    if lvworkers.project_has_item(proj, worker_name + ".lvclass"):
        return {"ok": False, "error": "el proyecto ya tiene una clase %s.lvclass"
                % worker_name}
    gui = [p for p in _labview_running() if "--headless" not in p]
    t0 = time.time()
    staging = os.path.join(os.path.dirname(dest), ".lvmcp-%s-tmp" % worker_name)
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(dest)
    before = lvworkers.snapshot(tdir)
    res = {"ok": False, "class": cls, "folder": dest}
    try:
        staged = lvworkers.stage_template(root, staging)
        with lvworkers.ReadOnly(tdir):
            out, txt = _call("lvworkers_save_class_as",
                             {"Class Path": staged, "New Class Path": cls})
    finally:
        if not gui:
            lvenv.kill_headless()
        fixed = lvworkers.restore_snapshot(tdir, before)
        shutil.rmtree(staging, ignore_errors=True)
    if fixed:
        res["templateRestored"] = fixed
    if out is None:
        shutil.rmtree(dest, ignore_errors=True)
        res["error"] = "LabVIEW no respondió"
        res["cli"] = txt[-1500:]
        return res
    err = _error_of(out, "error out")
    member_errors = _member_errors(out, "save")
    missing = lvworkers.fix_class_urls(cls) if os.path.isfile(cls) else ["(la clase)"]
    owner = [] if missing else lvworkers.wrong_owner(dest, worker_name + ".lvclass")
    if not (err or member_errors or missing or owner):
        # Response Cases.ctl se carga desde vi.lib (la plantilla la enlaza por esa ruta),
        # así que el paso anterior solo la copió y Initialization Data.ctl sigue apuntando
        # a vi.lib. Segunda pasada: abrir la clase nueva desde su carpeta y guardar todo
        # en su lugar (en un LabVIEW recién abierto si es el sin ventana).
        try:
            with lvworkers.ReadOnly(tdir):
                out2, txt = _call("lvworkers_save_class_as",
                                  {"Class Path": cls, "New Class Path": cls})
        finally:
            if not gui:
                lvenv.kill_headless()
            fixed2 = lvworkers.restore_snapshot(tdir, before)
        if fixed2:
            res["templateRestored"] = sorted(set(res.get("templateRestored", []) + fixed2))
        if out2 is None:
            err = {"status": True, "code": -1, "source": "LabVIEW no respondió (2a pasada)"}
        else:
            err = _error_of(out2, "error out")
            member_errors = _member_errors(out2, "resave")
            missing = lvworkers.fix_class_urls(cls)
    stale = [] if missing else lvworkers.stale_links(dest, os.path.basename(staging))
    if stale and not (err or member_errors or owner):
        err = ("los archivos %s siguen enlazados a la plantilla o a la carpeta temporal"
               % ", ".join(stale))
    if err or member_errors or missing or owner or stale:
        shutil.rmtree(dest, ignore_errors=True)
        res.update({"error": err or ("no se guardaron todos los miembros" if member_errors
                                     or missing else
                                     "los archivos quedaron a nombre de la plantilla: el "
                                     "LabVIEW usado ya tenía 'Worker Template.lvclass' en "
                                     "memoria. Cierra LabVIEW sin guardar y repite."),
                    "memberErrors": member_errors, "missing": missing,
                    "wrongOwner": owner, "staleLinks": stale})
        return res
    res["files"] = sorted(os.listdir(dest))
    res["projectUrl"] = lvworkers.add_class_to_project(proj, cls)
    res["project"] = proj
    res["ok"] = True
    if verify:
        st = _exec_state(os.path.join(dest, "Main.vi"))
        res["mainState"] = st.get("execState", st)
        if not str(res["mainState"]).startswith("idle"):
            res["ok"] = False
            res["broken"] = st
        elif gui:
            res["runTest"] = ("omitida: tu LabVIEW con ventana está abierto y la prueba "
                              "dejaría el worker corriendo en él")
        else:
            launcher = os.path.join(lvenv.HELPERS, "lvworkers_worker_launcher.vi")
            if not os.path.isfile(launcher):
                res["runTest"] = "omitida: falta helpers/lvworkers_worker_launcher.vi"
            else:
                try:
                    out, txt = _call("lvworkers_try_worker", {
                        "Launcher Path": launcher, "Class Path": cls, "Wait ms": 6000})
                finally:
                    lvenv.kill_headless()
                if out is None:
                    res["runTest"] = {"ok": False, "cli": txt[-1500:]}
                else:
                    state = out.get("Launcher State")
                    e = _error_of(out, "error out")
                    # el estado llega como enum: 2 / "Run top level" = sigue corriendo
                    running = state in (2, "2", "Run top level") and not e
                    res["runTest"] = {"ok": running, "launcherState": state,
                                      "meaning": ("Main.vi del worker sigue corriendo a "
                                                  "los 6 s" if running else
                                                  "el worker no quedó corriendo"),
                                      **({"error": e} if e else {})}
                    if not running:
                        res["ok"] = False
    res["templateUnchanged"] = not fixed
    res["seconds"] = round(time.time() - t0, 1)
    res["next"] = ("Abre %s: la clase está en My Computer. Agrega mensajes con los casos "
                   "de Main.vi y lánzala desde un launcher (como Launchers/ de un ejemplo) "
                   "o como subWorker de otro worker." % proj)
    return res


@mcp.tool()
def patch_workers_linux(apply: bool = False, backup_dir: str = "") -> dict:
    """Arregla en Linux las herramientas de Workers 5 que arman rutas con texto al estilo
    Windows ("vi.lib\\addons\\_Workers\\..."): en Linux Build Path toma ese texto como UN
    nombre y la herramienta falla (error 7). Cambia \\ por / SOLO en las constantes de texto
    que son rutas, por scripting y sin recomponer el VI. No toca formatos (\\n), separadores
    de ID ni rutas C:\\ del autor.
    La mayoría de esos VIs están protegidos con contraseña por su autor (error 1040): se
    listan en 'protected' y no se tocan; esas herramientas (Create Example Projects, Create
    New Worker, Error Log) seguirán fallando; para los ejemplos usa create_workers_example.
    apply=False (por defecto) solo informa. apply=True guarda antes un respaldo fechado
    (.tgz de las carpetas de Workers) en backup_dir (por defecto ~/Documents/LabVIEW)."""
    miss = _workers_missing()
    if miss:
        return {"ok": False, "error": miss}
    root = lvenv.LV_ROOT
    plan, protected, clean, missing, failed = [], [], [], [], []
    for rel in lvworkers.AFFECTED:
        p = os.path.join(root, rel)
        if not os.path.isfile(p):
            missing.append(rel)
            continue
        rc, so, se = _export(p, use_cache=True)
        if rc != 0:
            failed.append({"vi": rel, "error": (se or so)[-300:]})
            continue
        consts = lvworkers.path_constants(so)
        if not consts:
            clean.append(rel)
            continue
        plan.append((rel, p, consts))
    res = {"apply": apply}
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    if apply and plan:
        dest = _abs(backup_dir) if backup_dir else os.path.expanduser("~/Documents/LabVIEW")
        os.makedirs(dest, exist_ok=True)
        res["backup"] = lvworkers.backup(root, dest, stamp)
    changed = []
    for rel, p, consts in plan:
        new = [lvworkers.linux_path(v) for v in consts]
        out, txt = _call("lvworkers_replace_string_constants", {
            "VI Path": p, "Old Values": consts, "New Values": new, "Apply?": apply})
        if out is None:
            failed.append({"vi": rel, "cli": txt[-500:]})
            continue
        err = out.get("error out") or {}
        if err.get("code") == 1040:
            protected.append(rel)
            continue
        if err.get("status"):
            failed.append({"vi": rel, "error": err})
            continue
        item = {"vi": rel, "changes": dict(zip(consts, new)),
                "matched": out.get("Matched Values") or []}
        if apply:
            item["saved"] = bool(out.get("Saved?"))
            st = _exec_state(p)
            item["execState"] = st.get("execState", st)
            if not str(item["execState"]).startswith("idle"):
                failed.append({"vi": rel, "error": st})
        changed.append(item)
    res.update({"ok": not failed, ("patched" if apply else "wouldPatch"): changed,
                "protected": protected, "alreadyLinux": clean, "missing": missing,
                "failed": failed,
                "note": ("Los VIs en 'protected' tienen contraseña de su autor y no se tocan: "
                         "Create Example Projects, Create New Worker y el Error Log siguen "
                         "fallando en Linux. Para los ejemplos usa create_workers_example.")})
    return res


@mcp.tool()
def close_labview() -> str:
    """Cierra el LabVIEW SIN VENTANA que usan las herramientas (libera memoria y VIs
    cargados). Un LabVIEW con ventana es tuyo: no se toca."""
    procs = _labview_running()
    if not procs:
        return "LabVIEW no está abierto"
    gui = [p for p in procs if "--headless" not in p]
    n = lvenv.kill_headless()
    msg = "cerradas %d instancias sin ventana" % n
    if gui:
        msg += "; hay %d LabVIEW con ventana (tuyos): no se tocan" % len(gui)
    return msg

if __name__ == "__main__":
    mcp.run()
