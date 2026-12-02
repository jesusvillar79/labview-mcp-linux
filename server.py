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
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lvenv  # noqa: E402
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
A Call target resolves by NAME against vi.lib/user.lib/instr.lib, never by path.
Editing an existing VI = export, edit, regenerate: diagram layout is redone and the icon
may be lost; generate_vi keeps a timestamped backup. Read aixml_reference for details.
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


@mcp.tool()
def generate_vi(aixml_path: str, vi_path: str, overwrite: bool = False,
                verify: bool = True) -> dict:
    """Compone un .vi desde un archivo AIXML (escríbelo antes con la herramienta Write).
    Si el VI existe hace falta overwrite=true y se guarda una copia .bak-<fecha>.
    Con verify=true lo abre en LabVIEW y devuelve si es ejecutable y sus errores."""
    src, dst = _abs(aixml_path), _abs(vi_path)
    if not os.path.exists(src):
        return {"ok": False, "error": "no existe %s" % src}
    backup = None
    if os.path.exists(dst):
        if not overwrite:
            return {"ok": False, "error": "%s ya existe; usa overwrite=true" % dst}
        backup = dst + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(dst, backup)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp-mcp.vi"
    rc, so, se = lvenv.run_engine("aixml2vi.py", [src, tmp], timeout=600)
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


@mcp.tool()
def close_labview() -> str:
    """Cierra la instancia de LabVIEW usada por las herramientas (libera memoria y VIs
    cargados). Si es tu LabVIEW con ventana, también se cerrará: guarda antes."""
    if not _labview_running():
        return "LabVIEW no está abierto"
    rc, txt = lvenv.run_cli("CloseLabVIEW", [], timeout=120, headless=False)
    return "rc=%d %s" % (rc, (lvenv.cli_operation_output(txt) or txt[-500:]).strip())


if __name__ == "__main__":
    mcp.run()
