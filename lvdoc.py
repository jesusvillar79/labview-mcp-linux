"""Documentación Word (.docx) de una librería, clase, proyecto o carpeta de LabVIEW.

Port a Linux del agente labview-doc-generator de Zühlke labview-mcp. Aquí todo lo hace Python
en una sola llamada:

  1. estructura y ámbito de acceso, leídos del .lvlib/.lvclass/.lvproj (sin LabVIEW);
  2. clases y herencia (bloque "Parent Libraries" o NI.LVClass.Geneology);
  3. por cada VI público: descripción y terminales, de la exportación AIXML (pylabview, sin
     LabVIEW); el despacho dinámico se lee de la exportación (connection="dynamic");
  4. icono y panel de conectores: LabVIEW los dibuja con Print.VI To HTML (auxiliar
     lvmcp_print_docs, todos los VIs en una sola llamada);
  5. el .docx lo genera scripts/generate_labview_doc.py de Zühlke (python-docx, diagramas
     SVG -> PNG con Chrome/Chromium sin ventana).

Este módulo arma los DATOS (el JSON del generador); no decide nada de maquetación.
"""
import datetime
import os
import re
import shutil
import xml.etree.ElementTree as ET

SCOPES = {"1": "public", "2": "private", "3": "protected", "4": "community"}
KINDS = {".vi": "vi", ".vim": "vim", ".ctl": "ctl", ".lvclass": "class", ".lvlib": "library",
         ".xctl": "library", ".lvsc": "other"}
SKIP_ITEMS = {"Dependencies", "Build Specifications"}
BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
            "microsoft-edge", "microsoft-edge-stable", "msedge")
ERR_TYPE = "cluster{bool.status,int32.code,string.source}"

# Etiquetas en español (el generador trae "en" y "de"; el resto se pasa en "labels")
LABELS_ES = {
    "toc": "Índice",
    "toc_placeholder": "El índice se actualiza al abrir el documento en Word (F9) o en "
                       "LibreOffice (Herramientas > Actualizar > Actualizar todo).",
    "structure": "Estructura",
    "uml": "Diagrama de clases",
    "public_vis": "VIs públicos",
    "appendix": "Anexo",
    "no_description": "Sin descripción.",
    "derived": "(deducida)",
    "version": "Versión",
    "locked": "bloqueada",
    "generated_on": "generado",
    "structure_intro": "El siguiente diagrama muestra cómo está organizado {name}: carpetas con "
                       "su ámbito de acceso, y los VIs, definiciones de tipo y clases que contienen.",
    "uml_intro": "El siguiente diagrama de clases muestra las relaciones de herencia y los "
                 "métodos de cada clase.",
    "terminals": "Terminales",
    "no_terminals": "Sin terminales en el panel de conectores.",
    "t_name": "Nombre",
    "t_type": "Tipo",
    "t_dir": "Dirección",
    "t_default": "Valor por defecto",
    "t_desc": "Descripción",
    "dir_in": "Entrada",
    "dir_out": "Salida",
    "fp_only": "solo panel frontal",
    "req_required": "obligatorio",
    "req_recommended": "recomendado",
    "req_optional": "opcional",
    "non_public": "Elementos no públicos",
    "non_public_intro": "Estos elementos no son públicos y por eso no se documentan uno por uno.",
    "unreadable": "Archivos no legibles",
    "missing": "Archivos que faltan",
    "notes": "Notas de esta ejecución",
    "np_name": "Nombre",
    "np_scope": "Ámbito",
    "np_folder": "Carpeta",
    "u_reason": "Motivo",
    "reason_typedef": "definición de tipo (.ctl): no se puede leer como VI",
    "reason_password": "protegido con contraseña",
    "reason_diagram": "diagrama de bloques no legible",
    "short_password": "protegido",
    "short_diagram": "diagrama no legible",
    "scope_public": "Público",
    "scope_private": "Privado",
    "scope_protected": "Protegido",
    "scope_community": "Comunidad",
    "scope_unknown": "desconocido",
    "legend_folder": "Carpeta",
    "legend_vi": "VI",
    "legend_vim": "VI maleable",
    "legend_ctl": "Definición de tipo",
    "legend_class": "Clase",
    "legend_inherits": "hereda de",
    "legend_external": "clase externa",
    "continued": "continuación",
    "collapsed": "{n} elementos: ver anexo",
    "structure_collapsed_note": "Las carpetas no públicas se muestran contraídas; sus "
                                "elementos se listan uno por uno en el anexo.",
    "more": "{n} más",
    "page": "Página",
    "page_of": "de",
    "items_count": "elementos",
    "no_images": "No se pudieron generar el icono y el panel de conectores.",
}

DOC_SUFFIX = {"en": "_Documentation", "de": "_Dokumentation", "es": "_Documentacion"}


def find_browser():
    for b in BROWSERS:
        p = shutil.which(b)
        if p:
            return p
    return None


def lv_version_text(v):
    """'26008000' -> '2026 (26008000)'."""
    if not v:
        return ""
    return "20%s (%s)" % (v[:2], v) if len(v) == 8 and v[:2].isdigit() else v


def _props(node):
    return {p.get("Name"): (p.text or "") for p in node.findall("Property")}


def resolve_url(owner_file, url, lv_root=None):
    """Una URL de Item se resuelve respecto al PROPIO archivo (no a su carpeta); las rutas
    simbólicas /<vilib>/, /<userlib>/, /<instrlib>/ van a la instalación de LabVIEW."""
    if url is None:
        return None
    m = re.match(r"/<(vilib|userlib|instrlib|resource)>/(.*)", url)
    if m:
        sub = {"vilib": "vi.lib", "userlib": "user.lib", "instrlib": "instr.lib",
               "resource": "resource"}[m.group(1)]
        return os.path.normpath(os.path.join(lv_root or "", sub, m.group(2)))
    if url.startswith("file:"):
        url = re.sub(r"^file:/*", "/", url)
    if os.path.isabs(url):
        return os.path.normpath(url)
    return os.path.normpath(os.path.join(os.path.abspath(owner_file), url))


def _decode(s):
    """Escapes AIXML (\\3A, \\0A, ...) -> texto."""
    return re.sub(r"\\([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), s or "")


def _split_top(s):
    """Divide por comas de primer nivel (fuera de llaves)."""
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur:
        parts.append(cur)
    return parts


def _brace(s, start):
    """Contenido de la llave que abre en s[start] y el índice tras su cierre."""
    depth = 0
    for i in range(start, len(s)):
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth == 0:
                return s[start + 1:i], i + 1
    return s[start + 1:], len(s)


def compact_type(t):
    """Tipo AIXML -> etiqueta corta: 'cluster (3 fields)', 'enum uint16 (27)', 'ref (Queue)'."""
    t = (t or "").strip()
    if not t:
        return ""
    if t == ERR_TYPE:
        return "error cluster"
    if t.startswith("array{"):
        inner, _ = _brace(t, 5)
        dims = 1
        while inner.startswith("array{"):
            inner, _ = _brace(inner, 5)
            dims += 1
        return "%s%s array" % (compact_type(inner), "" if dims == 1 else " %dD" % dims)
    if t.startswith("cluster{"):
        inner, _ = _brace(t, 7)
        return "cluster (%d)" % len(_split_top(inner))
    if t.startswith("ref{"):
        inner, end = _brace(t, 3)
        if inner == "UDClassInst":
            rest = t[end:]
            m = re.search(r"([^{}:]+\.lvclass)", rest)
            return m.group(1) if m else "class"
        return "ref (%s)" % inner
    m = re.match(r"(u?int\d+|double|single)\{", t)
    if m:
        inner, _ = _brace(t, len(m.group(1)))
        return "enum %s (%d)" % (m.group(1), len(_split_top(inner)))
    if "{" in t:
        head = t.split("{", 1)[0]
        return head or (t[:40] + "…")
    return t


def clean_description(text, typ=""):
    """Texto de descripción: sin etiquetas HTML de LabVIEW (<B>...</B>) y sin el texto
    estándar de NI de los clusters de error (es igual en todos los VIs y no aporta)."""
    t = re.sub(r"</?[A-Za-z][^>]*>", "", _decode(text or "")).strip()
    if typ == ERR_TYPE and re.match(r"The (error in|error out) cluster", t):
        return ""
    return re.sub(r"[ \t]+", " ", t)


def compact_default(value, typ):
    if typ == ERR_TYPE or (value or "").startswith("[false,0,"):
        return "no error" if typ == ERR_TYPE else value
    v = _decode(value or "")
    return v if len(v) <= 40 else v[:39] + "…"


def vi_doc_from_aixml(text):
    """Descripción, terminales y despacho dinámico de una exportación AIXML."""
    m = re.search(r"<VI\b[^>]*>", text)
    if not m:
        return None
    try:
        root = ET.fromstring(text[m.start():text.index("</VI>") + 5])
    except (ValueError, ET.ParseError):
        root = ET.fromstring(m.group(0).rstrip(">").rstrip("/") + "/>")
    terms, dynamic = [], False
    for el in root:
        if el.tag not in ("Control", "Indicator") or el.get("uid_parent") != "root":
            continue
        conn = el.get("connection") or ""
        if conn == "dynamic":
            dynamic = True
        ci = el.get("conIdx")
        typ = el.get("type", "")
        terms.append({
            "name": _decode(el.get("_name", "")),
            "type": compact_type(typ),
            "conIdx": int(ci) if ci is not None and ci.isdigit() else None,
            "direction": "input" if el.tag == "Control" else "output",
            "required": "required" if conn in ("required", "dynamic") else conn,
            "default": compact_default(el.get("value", ""), typ) if el.tag == "Control" else "",
            "description": clean_description(el.get("description", ""), typ),
            "dispatch": conn == "dynamic",
        })
    desc = clean_description(root.get("description", ""))
    return {"description": desc, "terminals": terms, "dynamic": dynamic,
            "bytes": len(text)}


def parse_export(export, path):
    rc, so, se = export(path)
    if rc != 0:
        low = (se or so or "").lower()
        reason = "password" if "password" in low else "diagram-withheld"
        return {"error": reason, "detail": (se or so or "")[-300:]}
    d = vi_doc_from_aixml(so)
    return d if d else {"error": "diagram-withheld", "detail": ""}


def collect(target, export, lv_root, no_error, owning_library, workers=None):
    """Recorre el objetivo dos veces: en seco para saber qué VIs hay que exportar, luego
    exporta esos VIs EN PARALELO (pylabview tarda 1-4 s por VI) y recorre de nuevo con los
    datos. Devuelve (collector, structure)."""
    from concurrent.futures import ThreadPoolExecutor

    def walk(col):
        if os.path.isdir(target):
            st = col.folder(target, owning_library)
        else:
            st = col.container(target)
        col.finish_classes()
        return st

    dry = Collector(None, lv_root, no_error)
    walk(dry)
    paths = list(dict.fromkeys(dry.requested))
    workers = workers or min(8, os.cpu_count() or 2)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        docs = dict(zip(paths, ex.map(lambda p: parse_export(export, p), paths)))
    col = Collector(export, lv_root, no_error)
    col._aixml = docs
    return col, walk(col)


class Collector:
    """Recorre el objetivo y junta estructura, clases y VIs."""

    def __init__(self, export, lv_root=None, no_error="no error"):
        self.export = export          # export(vi_path) -> (rc, aixml_text, err)
        self.no_error = no_error      # texto del valor por defecto de "error in"
        self.lv_root = lv_root
        self.vis = []                 # VIs públicos a documentar (en orden de archivo)
        self.non_public = []
        self.unreadable = []
        self.missing = []
        self.classes = []
        self._class_names = set()
        self._seen = set()
        self._aixml = {}
        self.requested = []           # en modo "dry": VIs que habría que exportar

    # -- exportación con caché
    def doc_of(self, path):
        if path not in self._aixml:
            if self.export is None:   # pasada en seco: solo anotar qué VIs hacen falta
                self.requested.append(path)
                return {"description": "", "terminals": [], "dynamic": False}
            self._aixml[path] = parse_export(self.export, path)
        return self._aixml[path]

    # -- un archivo de VI
    def _vi_node(self, name, path, scope, folder, qualified):
        ext = os.path.splitext(name)[1].lower()
        kind = KINDS.get(ext, "other")
        node = {"name": name, "kind": kind, "scope": scope, "documented": False}
        if path and not os.path.exists(path):
            self.missing.append(path)
            return node
        if scope != "public" or kind not in ("vi", "vim"):
            if scope != "public":
                self.non_public.append({"name": name, "scope": scope, "folder": folder})
            return node
        d = self.doc_of(path)
        if d.get("error"):
            node["unreadable"] = d["error"]
            self.unreadable.append({"name": name, "reason": d["error"]})
            return node
        node["documented"] = True
        owner = [q for q in qualified.split(":") if q.endswith(".lvclass")]
        terms = []
        for t in d["terminals"]:
            t = dict(t)
            if t.pop("dispatch", False) and owner:
                t["type"] = owner[-1]      # terminal de despacho = la clase dueña
            if t["default"] == "no error":
                t["default"] = self.no_error
            terms.append(t)
        self.vis.append({"name": name, "qualified_name": qualified, "path": path,
                         "scope": scope, "description": d["description"],
                         "description_derived": False, "terminals": terms})
        return node

    # -- .lvlib / .lvclass / .lvproj
    def container(self, path, prefix="", parent_scope="public"):
        """Nodos de estructura de un .lvlib, .lvclass o .lvproj."""
        path = os.path.abspath(path)
        if path in self._seen:
            return []
        self._seen.add(path)
        root = ET.parse(path).getroot()
        is_class = root.tag == "LVClass"
        is_project = root.tag == "Project"
        own = os.path.basename(path)
        qual = prefix if is_project else (prefix + own + ":")
        cls = None
        if is_class:
            cls = self._class_info(path, root)

        def walk(node, folder, inherited):
            out = []
            for it in node.findall("Item"):
                name, typ = it.get("Name", ""), it.get("Type", "")
                props = _props(it)
                if typ in ("Parent Libraries", "Friends List") or name in SKIP_ITEMS:
                    continue
                if is_class:
                    raw = props.get("NI.ClassItem.MethodScope") or props.get("NI.LibItem.Scope")
                else:
                    raw = props.get("NI.LibItem.Scope")
                scope = SCOPES.get((raw or "").strip(), inherited) if raw else inherited
                if parent_scope != "public" and scope == "public":
                    scope = parent_scope
                url = it.get("URL")
                ipath = resolve_url(path, url, self.lv_root) if url else None
                if typ in ("Folder", "My Computer") or (typ not in ("VI", "LVClass", "Library",
                                                                     "Class Private Data")
                                                        and url is None and it.find("Item") is not None):
                    full = "%s/%s" % (folder, name) if folder else name
                    kids = walk(it, full, scope)
                    if typ == "My Computer" or (is_project and typ != "Folder"):
                        out.extend(kids)          # el target no es una carpeta del árbol
                    else:
                        out.append({"name": name, "kind": "folder", "scope": scope,
                                    "children": kids})
                    continue
                if typ == "Class Private Data":
                    continue
                if typ in ("LVClass", "Library") and ipath:
                    if not os.path.exists(ipath):
                        self.missing.append(ipath)
                        out.append({"name": name, "kind": "class" if typ == "LVClass" else
                                    "library", "scope": scope, "documented": False})
                        continue
                    kids = self.container(ipath, qual, scope)
                    out.append({"name": os.path.basename(ipath),
                                "kind": "class" if typ == "LVClass" else "library",
                                "scope": scope, "documented": False, "children": kids})
                    if scope != "public":
                        self.non_public.append({"name": os.path.basename(ipath), "scope": scope,
                                                "folder": folder})
                    continue
                if typ == "VI" or (ipath and os.path.splitext(ipath)[1].lower() in KINDS):
                    out.append(self._vi_node(name, ipath, scope, folder, qual + name))
                    if cls is not None and ipath and os.path.exists(ipath):
                        d = self.doc_of(ipath) if name.lower().endswith((".vi", ".vim")) else {}
                        cls["methods"].append({"name": name, "scope": scope,
                                               "dynamic_dispatch": bool(d.get("dynamic"))})
                    continue
                if ipath:  # documento u otro archivo que la librería contiene
                    out.append({"name": name, "kind": "other", "scope": scope,
                                "documented": False})
            return out

        return walk(root, "", "public")

    def _class_info(self, path, root):
        props = _props(root)
        name = os.path.basename(path)
        parent, parent_lib = "", ""
        for it in root.iter("Item"):
            if it.get("Type") == "Parent Libraries":
                for p in it.findall("Item"):
                    q = p.get("Name", "")
                    parts = q.split(":")
                    parent = parts[-1]
                    parent_lib = parts[-2] if len(parts) > 1 else ""
                    break
                break
        if not parent:
            gen = props.get("NI.LVClass.ParentClassLinkInfo") or ""
            if gen:
                from lvclass import _lv_decode
                names = re.findall(r"[\w \-\.\(\)]{2,}\.lv(?:class|lib)",
                                   _lv_decode(gen).decode("latin-1"))
                cl = [n for n in names if n.endswith(".lvclass")]
                if cl:
                    parent = cl[-1]
                    libs = [n for n in names if n.endswith(".lvlib")]
                    parent_lib = libs[-1] if libs else ""
        pd = ""
        for it in root.iter("Item"):
            if it.get("Type") == "Class Private Data":
                pd = it.get("Name", "")
        info = {"name": name, "parent": parent, "parent_library": parent_lib,
                "external_parent": False, "private_data": pd, "methods": []}
        self.classes.append(info)
        self._class_names.add(name)
        return info

    def finish_classes(self):
        for c in self.classes:
            if c["parent"] and c["parent"] not in self._class_names:
                c["external_parent"] = True

    # -- carpeta
    def folder(self, path, owning_library):
        out = []
        for name in sorted(os.listdir(path), key=str.lower):
            p = os.path.join(path, name)
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if os.path.isdir(p):
                kids = self.folder(p, owning_library)
                if kids:
                    out.append({"name": name, "kind": "folder", "scope": "public",
                                "children": kids})
            elif ext in (".lvlib", ".lvclass"):
                kids = self.container(p)
                out.append({"name": name, "kind": KINDS[ext], "scope": "public",
                            "documented": False, "children": kids})
            elif ext in (".vi", ".vim", ".ctl"):
                if owning_library(p):
                    continue  # lo documenta su librería
                out.append(self._vi_node(name, p, "public", os.path.relpath(path), name))
        return out


def target_info(path):
    """Descripción, versión, bloqueo y versión de LabVIEW del objetivo."""
    if os.path.isdir(path):
        return {"path": path, "kind": "folder", "description": ""}
    root = ET.parse(path).getroot()
    props = _props(root)
    kind = {"Library": "library", "LVClass": "class", "Project": "project"}.get(root.tag, "other")
    info = {"path": path, "kind": kind,
            "description": _decode(props.get("NI.Lib.Description", "")
                                   or props.get("NI.Project.Description", "")).strip()}
    if props.get("NI.Lib.Version"):
        info["version"] = props["NI.Lib.Version"]
    if props.get("NI.Lib.Locked"):
        info["locked"] = props["NI.Lib.Locked"].strip().lower() in ("true", "1")
    lv = root.get("LVVersion")
    if lv:
        info["labview"] = lv_version_text(lv)
    return info


def default_output(target, language):
    base = os.path.splitext(os.path.basename(os.path.normpath(target)))[0]
    folder = os.path.dirname(os.path.normpath(target)) if not os.path.isdir(target) else target
    return os.path.join(folder, base + DOC_SUFFIX.get(language, "_Documentation") + ".docx")


def today():
    return datetime.date.today().isoformat()
