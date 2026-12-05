"""DQMH sin LabVIEW: nombres, reglas de eventos, plan de cableado de un handler y lectura
de un módulo desde sus archivos.

La lógica de reglas y del plan es un port de las herramientas DQMH de Zühlke
(LabVIEWMCP/Tools/DqmhTools.cs y DqmhFrameTools.cs, MIT); el scripting lo hace Delacor
(DQMH 7.x) a través de los auxiliares lvdqmh_* compuestos por build_helpers.py.
"""
import os
import re
import xml.etree.ElementTree as ET

import lvclass

EVENT_TYPES = ["Request", "Broadcast", "Request and Wait for Reply", "Round Trip"]
SCOPINGS = ["Public Request", "Private Request", "Local Instance"]
CONSUMING_LOOP = "Event Handling Loop"
# archivos nuevos por evento (Zühlke, DqmhHeadless.ExpectedNewFiles)
EXPECTED_NEW_FILES = {0: 2, 1: 2, 2: 3, 3: 4}

# Terminales de fontanería del frame que nunca son argumentos ni campos de respuesta
PLUMBING = ["input cluster", "output cluster", "Wait Notifier", "wait for reply"]
CODE_NEEDED = "^#[A-Z_]*CodeNeeded"
EMPTY_ARGUMENT = "Boolean"      # el argumento que Delacor pone a un evento sin argumentos
REPLY_FED = "Module ID"         # campo de respuesta que Delacor ya alimenta (Cloneable)
MERGE_ERRORS_CLASS = "Bundler"

# Eventos que trae la plantilla de DQMH (no los creó el usuario)
FRAMEWORK_REQUESTS = {"Stop Module", "Get Module Execution Status", "Show Panel", "Hide Panel",
                      "Show Diagram"}
FRAMEWORK_BROADCASTS = {"Error Reported", "Module Did Init", "Module Did Stop",
                        "Status Updated", "Update Module Execution Status"}
BROADCAST_PLUMBING = {"Destroy Broadcast Events", "Obtain Broadcast Events"}
EXAMPLES = {"Do Something", "Did Something", "Do Something Else",
            "Do Something Else and Wait for Reply"}  # los de ejemplo (remove_dqmh_do_something)

_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


# ------------------------------------------------------------------ nombres
def bare_module(name):
    n = (name or "").strip()
    return n[:-6] if n.lower().endswith(".lvlib") else n


def library_name(name):
    """Delacor identifica el módulo por el nombre de su librería: 'Heater.lvlib'."""
    return bare_module(name) + ".lvlib"


def name_problem(name, what):
    if not name or not name.strip():
        return "%s vacío" % what
    if name != name.strip():
        return "%s '%s' empieza o termina con espacios" % (what, name)
    if _BAD_CHARS.search(name):
        return "%s '%s' tiene caracteres no permitidos en un nombre de archivo (\\ / : * ? \" < > |)" % (what, name)
    if name.endswith("."):
        return "%s '%s' termina en punto" % (what, name)
    try:
        name.encode("cp1252")
    except UnicodeEncodeError:
        return "%s '%s' tiene caracteres fuera de Windows-1252" % (what, name)
    return None


def pick(options, value, what):
    """Índice de una opción por nombre (sin mayúsculas) o número; ValueError si no existe."""
    if isinstance(value, int) and 0 <= value < len(options):
        return value
    v = str(value).strip()
    if v.isdigit() and int(v) < len(options):
        return int(v)
    low = [o.lower() for o in options]
    if v.lower() in low:
        return low.index(v.lower())
    raise ValueError("%s '%s' no existe; opciones: %s" % (what, value, options))


# ------------------------------------------------------------------ eventos
def normalize_event(e, existing):
    """Valida una entrada de add_dqmh_events y la deja lista para Delacor. Devuelve
    (evento, problema)."""
    if not isinstance(e, dict):
        return None, "cada evento es un objeto {name, type, ...}"
    unknown = set(e) - {"name", "type", "arguments", "reply", "round_trip_broadcast",
                        "description", "tester_button", "scoping", "consuming_loop"}
    if unknown:
        return None, "claves desconocidas %s" % sorted(unknown)
    name = e.get("name", "")
    p = name_problem(name, "El nombre del evento")
    if p:
        return None, p
    if name.lower() in existing:
        return None, "ya existe un evento '%s' en el módulo" % name
    try:
        ti = pick(EVENT_TYPES, e.get("type", "Request"), "El tipo de evento")
        si = pick(SCOPINGS, e.get("scoping", "Public Request"), "El alcance (scoping)")
        args = lvclass.parse_fields(e.get("arguments", "") or "")
        reply = lvclass.parse_fields(e.get("reply", "") or "")
    except ValueError as ex:
        return None, "%s: %s" % (name, ex)
    for _, fname, _ in args + reply:
        if "\n" in fname or "\r" in fname:
            return None, "%s: el campo '%s' tiene un salto de línea" % (name, fname)
    rt = (e.get("round_trip_broadcast") or "").strip()
    if reply and ti not in (2, 3):
        return None, ("%s: '%s' no tiene respuesta; reply solo vale para 'Request and Wait for "
                      "Reply' y 'Round Trip'" % (name, EVENT_TYPES[ti]))
    if rt and ti != 3:
        return None, "%s: round_trip_broadcast solo vale para 'Round Trip'" % name
    if ti == 3:
        if not rt:
            return None, "%s: un 'Round Trip' necesita round_trip_broadcast (nombre del broadcast)" % name
        p = name_problem(rt, "El broadcast del round trip")
        if p:
            return None, p
        if rt.lower() in existing or rt.lower() == name.lower():
            return None, "ya existe un evento '%s' en el módulo" % rt
    loop = (e.get("consuming_loop") or "").strip() or CONSUMING_LOOP
    if si != 0 and ti in (1, 3):
        return None, "%s: scoping solo vale para Request y Request and Wait for Reply" % name
    if si == 0 and loop != CONSUMING_LOOP:
        return None, ("%s: consuming_loop es para peticiones privadas o de instancia local; una "
                      "pública la consume siempre el %s" % (name, CONSUMING_LOOP))
    desc = e.get("description", "") or ""
    try:
        desc.encode("cp1252")
    except UnicodeEncodeError:
        return None, "%s: description tiene caracteres fuera de Windows-1252" % name
    return {"name": name, "typeIndex": ti, "type": EVENT_TYPES[ti], "arguments": args,
            "reply": reply, "roundTripBroadcast": rt, "description": desc,
            "testerButton": bool(e.get("tester_button", True)), "scopingIndex": si,
            "consumingLoop": loop}, None


# ------------------------------------------------------------------ proyecto
def _url_path(project_path, url):
    # LabVIEW escribe la URL relativa al ARCHIVO del proyecto: "../" quita su nombre
    return os.path.normpath(os.path.join(os.path.abspath(project_path), url))


def module_library(project_path, module):
    """Ruta del .lvlib del módulo según la entrada del .lvproj (None si no la hay)."""
    if not os.path.exists(project_path):
        return None
    want = library_name(module).lower()
    for it in ET.parse(project_path).getroot().iter("Item"):
        if it.get("Type") == "Library" and (it.get("Name") or "").lower() == want and it.get("URL"):
            p = _url_path(project_path, it.get("URL"))
            return p if os.path.exists(p) else None
    return None


def project_libraries(project_path):
    if not os.path.exists(project_path):
        return []
    return [it.get("Name") for it in ET.parse(project_path).getroot().iter("Item")
            if it.get("Type") == "Library"]


def sweep_project(project_path, dirs):
    """Quita del .lvproj las entradas de una línea cuyo archivo está bajo dirs (auxiliares o
    portadores que LabVIEW adoptó mientras el proyecto estaba abierto). Devuelve los nombres."""
    if not os.path.exists(project_path):
        return []
    roots = [os.path.normcase(os.path.abspath(d)) + os.sep for d in dirs if d]
    text = open(project_path, encoding="utf-8-sig").read()
    keep, removed = [], []
    for ln in text.split("\n"):
        t = ln.strip()
        if t.startswith("<Item ") and t.endswith("/>") and "URL=" in t:
            try:
                it = ET.fromstring(t)
            except ET.ParseError:
                it = None
            if it is not None:
                p = os.path.normcase(_url_path(project_path, it.get("URL")))
                if any(p.startswith(r) for r in roots):
                    removed.append(it.get("Name"))
                    continue
        keep.append(ln)
    if removed:
        bom = open(project_path, "rb").read(3) == b"\xef\xbb\xbf"
        with open(project_path, "w", encoding="utf-8-sig" if bom else "utf-8") as f:
            f.write("\n".join(keep))
    return removed


# ------------------------------------------------------------------ lectura del módulo
def tester_path(lib_path):
    folder = os.path.dirname(lib_path)
    name = bare_module(os.path.basename(lib_path))
    p = os.path.join(folder, "Test %s API.vi" % name)
    return p if os.path.exists(p) else None


def _origin(stem, framework):
    return "framework" if stem in framework else "example" if stem in EXAMPLES else "user"


def module_events(lib_path):
    """Peticiones y broadcasts del módulo, por carpetas de su .lvlib (sin LabVIEW)."""
    info = lvclass.read_library(lib_path)
    req, bc = [], []
    for it in info["items"]:
        n = it["name"]
        if not n.lower().endswith(".vi"):
            continue
        stem = n[:-3]
        if it["folder"] == "Public API/Requests":
            req.append({"name": stem, "path": it["path"], "origin": _origin(stem, FRAMEWORK_REQUESTS)})
        elif it["folder"] == "Broadcasts" and stem not in BROADCAST_PLUMBING:
            bc.append({"name": stem, "path": it["path"], "origin": _origin(stem, FRAMEWORK_BROADCASTS)})
    return info, req, bc


def event_names(lib_path):
    _, req, bc = module_events(lib_path)
    return {e["name"].lower() for e in req + bc}


def terminals_from_aixml(text, any_level=False):
    """(entradas, salidas) de un export AIXML: [{name, type}] de los Control/Indicator.
    any_level: también los que están dentro de una estructura pero tienen conIdx (el
    indicador de respuesta de un Request and Wait for Reply vive en un case)."""
    root = ET.fromstring(text.split("<?lvmcp")[0])
    ins, outs = [], []
    for el in root.iter():
        if el.tag not in ("Control", "Indicator"):
            continue
        if el.get("uid_parent") != "root" and not (any_level and el.get("conIdx") is not None):
            continue
        d = {"name": el.get("_name"), "type": el.get("type")}
        (ins if el.tag == "Control" else outs).append(d)
    return ins, outs


def classify_request(inputs, outputs):
    names = {t["name"] for t in inputs}
    if any(n.startswith("wait for reply") for n in names):
        return "Request and Wait for Reply"
    return "Request"


# ------------------------------------------------------------------ plan del handler
def unmarked(name):
    return name[:-len(" <wired>")] if name.endswith(" <wired>") else name


def split_reply_sinks(sinks):
    """Campos de respuesta que debe alimentar el handler / los que Delacor ya alimenta."""
    def fed(s):
        return unmarked(s) != s or s == REPLY_FED
    return ([s for s in sinks if not fed(s)],
            [unmarked(s) for s in sinks if fed(s) and unmarked(s) not in PLUMBING])


def frame_name_for(frames, event):
    want = '"%s"' % event
    for f in frames:
        if f.strip().lower() == want.lower():
            return f
    return None


def plan(event, h_in, h_out, arg_terms, reply_terms):
    """Qué cables tender (port de Zühlke DqmhFrameTools.Plan, sin datos del módulo).
    Toda entrada del handler salvo error in debe ser un argumento del mensaje con ese nombre,
    y todo campo de respuesta debe ser una salida del handler con ese nombre; el campo de
    error de la respuesta ('error' en 7.x, '<Evento>_error' en 5.x) lo da su error out."""
    args = [a for a in arg_terms if a not in PLUMBING]
    replies = [r for r in reply_terms if r not in PLUMBING]
    problems, warnings = [], []
    wired = [i for i in h_in if i != "error in"]
    for i in wired:
        if i not in args:
            problems.append("La entrada '%s' del handler no es un argumento del mensaje (%s)."
                            % (i, ", ".join(args) or "ninguno"))
    placeholder_only = args == [EMPTY_ARGUMENT] and EMPTY_ARGUMENT not in h_in
    for a in args:
        if a not in wired and not placeholder_only:
            warnings.append("El argumento '%s' no lo toma el handler y queda sin cablear." % a)
    reply_wires = []
    for f in replies:
        if f in ("error", "%s_error" % event) and f not in h_out:
            if "error out" in h_out:
                reply_wires.append(("error out", f))
            else:
                problems.append("El campo de respuesta '%s' necesita el error out del handler." % f)
        elif f in h_out:
            reply_wires.append((f, f))
        else:
            problems.append("El campo de respuesta '%s' no tiene una salida del handler con ese "
                            "nombre." % f)
    unused = [o for o in h_out if o != "error out" and all(w[0] != o for w in reply_wires)]
    if not replies and unused:
        warnings.append("Este frame no envía respuesta: las salidas del handler salvo error out "
                        "quedan sin cablear (%s)." % ", ".join(unused))
    if not replies and "error out" in h_out and "error in" not in h_in:
        warnings.append("Un Request no tiene respuesta que lleve el error out del handler y el "
                        "handler no tiene error in para ponerlo en serie: queda sin cablear.")
    return {"arguments": [a for a in wired if a in args], "errorIn": "error in" in h_in,
            "replies": reply_wires, "problems": problems, "warnings": warnings}
