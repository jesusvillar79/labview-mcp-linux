"""Clases LVOOP sin LabVIEW: proyectos .lvproj, VI "portador" de campos y lectura de .lvclass.

La creación de la clase la hacen los VIs PROPIOS de NI (Add Class to Project, Add Member Data),
llamados desde los auxiliares de Zühlke (lvai_create_class, ...). Aquí está solo lo que se hace
con archivos de texto, siguiendo el diseño de Zühlke labview-mcp (ClassTools.cs / LvClass.cs):

  * LabVIEW trabaja SIEMPRE en un proyecto desechable: así nunca abre, adopta ni guarda encima
    del proyecto del usuario. La entrada de la clase se escribe después en el .lvproj del
    usuario, con LabVIEW sin tocarlo.
  * Los campos del private data se pasan como controles de un VI portador (uno por campo).
  * La verificación se hace leyendo el ARCHIVO .lvclass.
"""
import glob
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter

import lvenv

# Tipos escalares que puede tener un campo (como en Zühlke) y su valor por defecto en AIXML
FIELD_TYPES = {
    "string": "", "timestamp": "", "path": "", "bool": "false",
    "double": "0", "single": "0",
    "int8": "0", "int16": "0", "int32": "0", "int64": "0",
    "uint8": "0", "uint16": "0", "uint32": "0", "uint64": "0",
}

_STAMP = None


def lv_version_stamp():
    """LVVersion de esta instalación (p. ej. 26008000), leído de los .lvproj de ejemplo."""
    global _STAMP
    if _STAMP:
        return _STAMP
    c = Counter()
    for f in glob.glob(os.path.join(lvenv.LV_ROOT or "", "examples", "**", "*.lvproj"),
                       recursive=True)[:400]:
        m = re.search(r'LVVersion="([0-9A-Fa-f]{8})"', open(f, errors="replace").read(400))
        if m:
            c[m.group(1)] += 1
    _STAMP = c.most_common(1)[0][0] if c else "26008000"
    return _STAMP


# ------------------------------------------------------------------ campos
def parse_fields(text):
    """'string.Fabricante,double.Ganancia=1' -> [(tipo, nombre, defecto)]."""
    out = []
    for part in [p.strip() for p in (text or "").split(",") if p.strip()]:
        if "." not in part:
            raise ValueError("campo '%s': usa tipo.nombre, p. ej. double.Ganancia" % part)
        typ, rest = part.split(".", 1)
        name, _, default = rest.partition("=")
        typ, name = typ.strip(), name.strip()
        if typ not in FIELD_TYPES:
            raise ValueError("campo '%s': tipo '%s' no admitido (admitidos: %s; un cluster, "
                             "array o enum no)" % (part, typ, ", ".join(FIELD_TYPES)))
        if not name or re.search(r'[,{}"<>&]', name):
            raise ValueError("campo '%s': nombre vacío o con caracteres no válidos" % part)
        if any(n.lower() == name.lower() for _, n, _ in out):
            raise ValueError("el campo '%s' está repetido" % name)
        out.append((typ, name, default.strip() if default else None))
    return out


def _x(s):
    return (s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def carrier_aixml(class_name, fields):
    """VI portador: un control por campo. NI convierte cada control en un campo."""
    ctl = []
    for i, (typ, name, default) in enumerate(fields):
        if default is None:
            val = FIELD_TYPES[typ]
        elif typ == "bool":
            val = default.lower()
        else:
            val = _x(default).replace("\\", "\\5C")
        uid = 4200 + i * 10
        ctl.append('  <Control _name="%s" outputs="value:" type="%s" uid="%d" uid_parent="root" '
                   'value="%s"/>' % (_x(name), typ, uid, val))
    return ('<VI _name="%s-fields.vi" description="Carrier for the private data fields of '
            '%s.lvclass. Each front-panel control becomes a field. Nothing here runs.">\n%s\n</VI>\n'
            % (_x(class_name), _x(class_name), "\n".join(ctl)))


# ------------------------------------------------------------------ proyectos
def relative_url(project_path, target):
    """Una URL de Item se resuelve respecto al PROPIO archivo .lvproj (no a su carpeta)."""
    return os.path.relpath(os.path.abspath(target), os.path.abspath(project_path)).replace(os.sep, "/")


ITEM_TYPES = {".lvclass": "LVClass", ".lvlib": "Library", ".vi": "VI", ".ctl": "VI",
              ".vim": "VI", ".lvsc": "LVStatechart"}


def item_type(path):
    """Tipo de Item de proyecto/librería según la extensión (None si no se conoce)."""
    return ITEM_TYPES.get(os.path.splitext(path)[1].lower())


def write_project(path, items=()):
    """Crea un .lvproj mínimo con [(nombre, ruta)] (clases, librerías o VIs)."""
    entries = "".join('\t\t<Item Name="%s" Type="%s" URL="%s"/>\n'
                      % (_x(n), item_type(p), _x(relative_url(path, p))) for n, p in items)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("<?xml version='1.0' encoding='UTF-8'?>\n"
                '<Project Type="Project" LVVersion="%s">\n'
                '\t<Item Name="My Computer" Type="My Computer">\n'
                '\t\t<Property Name="server.app.propertiesEnabled" Type="Bool">true</Property>\n'
                '%s'
                '\t\t<Item Name="Dependencies" Type="Dependencies"/>\n'
                '\t\t<Item Name="Build Specifications" Type="Build"/>\n'
                '\t</Item>\n</Project>\n' % (lv_version_stamp(), entries))


def project_items(project_path, types=None):
    """Elementos con archivo que lista un .lvproj: {nombre: ruta absoluta}."""
    root = ET.parse(project_path).getroot()
    out = {}
    for it in root.iter("Item"):
        if it.get("URL") and (types is None or it.get("Type") in types):
            out[it.get("Name")] = os.path.normpath(os.path.join(os.path.abspath(project_path),
                                                                it.get("URL")))
    return out


def project_classes(project_path):
    """Clases que lista un .lvproj: {nombre: ruta absoluta}."""
    return project_items(project_path, ("LVClass",))


def add_item_to_project(project_path, item_path):
    """Añade una clase, librería o VI a 'My Computer' del .lvproj (lo crea si no existe).
    Edición de texto para no reformatear el archivo que LabVIEW escribió."""
    name = os.path.basename(item_path)
    if not os.path.exists(project_path):
        write_project(project_path, [(name, item_path)])
        return "created"
    if os.path.abspath(item_path) in project_items(project_path).values():
        return "already listed"
    text = open(project_path, encoding="utf-8").read()
    m = re.search(r'(<Item Name="My Computer" Type="My Computer">\s*\n)', text)
    if not m:
        raise ValueError("%s no tiene el elemento 'My Computer'" % project_path)
    entry = '\t\t<Item Name="%s" Type="%s" URL="%s"/>\n' % (
        _x(name), item_type(item_path), _x(relative_url(project_path, item_path)))
    # después de las Property iniciales de My Computer, antes del primer Item
    pos = m.end()
    props = re.match(r'(?:\s*<Property [^\n]*</Property>\s*\n)*', text[pos:])
    pos += props.end() if props else 0
    with open(project_path, "w", encoding="utf-8") as f:
        f.write(text[:pos] + entry + text[pos:])
    return "added"


add_class_to_project = add_item_to_project


def remove_loose_entries(project_path, item_paths):
    """Quita del .lvproj las entradas sueltas (de una línea, directamente bajo My Computer)
    de esos archivos: ahora llegan al proyecto a través de su librería. Devuelve los nombres
    quitados."""
    if not os.path.exists(project_path):
        return []
    wanted = {os.path.normcase(os.path.abspath(p)) for p in item_paths}
    lines = open(project_path, encoding="utf-8").read().split("\n")
    removed, keep, depth = [], [], 0
    for ln in lines:
        t = ln.strip()
        if depth == 2 and t.startswith("<Item ") and t.endswith("/>"):
            it = ET.fromstring(t)
            url = it.get("URL")
            if url and it.get("Type") not in ("Library", "Folder") and os.path.normcase(
                    os.path.normpath(os.path.join(os.path.abspath(project_path), url))) in wanted:
                removed.append(it.get("Name"))
                continue
        if t.startswith("<Item ") and not t.endswith("/>"):
            depth += 1
        elif t.startswith("<Project "):
            depth = 1
        elif t == "</Item>":
            depth -= 1
        keep.append(ln)
    if removed:
        with open(project_path, "w", encoding="utf-8") as f:
            f.write("\n".join(keep))
    return removed


def _empty_folders(lines):
    out = set()
    for i in range(len(lines) - 1):
        t = lines[i].strip()
        if t.startswith("<Item ") and 'Type="Folder"' in t and not t.endswith("/>") \
                and lines[i + 1].strip() == "</Item>":
            out.add((lines[i].strip(), len(lines[i]) - len(lines[i].lstrip())))
    return out


def remove_from_library_file(lib_path, item_paths):
    """Quita los <Item> de esos archivos del .lvlib o .lvclass (edición de texto) y las carpetas que
    quedan vacías por ello. Necesario porque, tras DisconnectFromLibrary, el guardado de la
    librería de LabVIEW la sigue listando (medido por Zühlke). Devuelve los nombres quitados."""
    wanted = {os.path.normcase(os.path.abspath(p)) for p in item_paths}
    text = open(lib_path, encoding="utf-8").read()
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    empty_before = _empty_folders(lines)
    keep, removed, skip_until = [], [], None
    for ln in lines:
        t = ln.strip()
        indent = len(ln) - len(ln.lstrip())
        if skip_until is not None:
            if t == "</Item>" and indent == skip_until:
                skip_until = None
            continue
        if t.startswith("<Item ") and "URL=" in t:
            m = re.search(r'URL="([^"]*)"', t)
            url = m.group(1).replace("&amp;", "&") if m else ""
            full = os.path.normcase(os.path.normpath(os.path.join(os.path.abspath(lib_path), url)))
            if full in wanted:
                removed.append(re.search(r'Name="([^"]*)"', t).group(1))
                if not t.endswith("/>"):
                    skip_until = indent
                continue
        keep.append(ln)
    # carpetas vaciadas por esta llamada (no las que ya estaban vacías)
    changed = True
    while changed:
        changed = False
        for i in range(len(keep) - 1):
            t = keep[i].strip()
            ind = len(keep[i]) - len(keep[i].lstrip())
            if (t.startswith("<Item ") and 'Type="Folder"' in t and not t.endswith("/>")
                    and keep[i + 1].strip() == "</Item>" and (t, ind) not in empty_before):
                del keep[i:i + 2]
                changed = True
                break
    if removed:
        with open(lib_path, "w", encoding="utf-8", newline="") as f:
            f.write(nl.join(keep))
    return removed


def vi_owning_library(vi_path):
    """Nombre de la librería que el VI dice tener (bloque LIBN, al principio del archivo) o
    None. Solo mira la cabecera."""
    head = open(vi_path, "rb").read(512)
    m = re.search(rb"\x01([\x01-\xff])([^\x00]+?\.(?:lvlib|lvclass|xctl|lvsc))", head)
    return m.group(2).decode("latin-1") if m and len(m.group(2)) == m.group(1)[0] else None


# ------------------------------------------------------------------ lectura de .lvlib
def read_library(lib_path):
    """Lee un .lvlib sin LabVIEW: versión, descripción, carpetas y miembros (con carpeta,
    tipo, ruta absoluta y ámbito public/private)."""
    root = ET.parse(lib_path).getroot()
    if root.tag != "Library":
        raise ValueError("%s no es un .lvlib" % lib_path)
    desc = None
    for pr in root.findall("Property"):
        if pr.get("Name") == "NI.Lib.Description":
            desc = pr.text or ""
    items, folders = [], []

    def walk(node, folder):
        for it in node.findall("Item"):
            if it.get("Type") == "Folder":
                name = it.get("Name")
                full = "%s/%s" % (folder, name) if folder else name
                folders.append(full)
                walk(it, full)
                continue
            scope = None
            for pr in it.findall("Property"):
                if pr.get("Name") == "NI.LibItem.Scope":
                    scope = {"1": "public", "2": "private", "3": "protected",
                             "4": "community"}.get((pr.text or "").strip(), pr.text)
            url = it.get("URL")
            items.append({"name": it.get("Name"), "type": it.get("Type"), "folder": folder,
                          "scope": scope or "public",
                          "path": os.path.normpath(os.path.join(os.path.abspath(lib_path), url))
                          if url else None})
    walk(root, "")
    return {"library": os.path.basename(lib_path), "lvVersion": root.get("LVVersion"),
            "description": desc, "folders": folders, "items": items}


# ------------------------------------------------------------------ lectura de .lvclass
def _lv_decode(text):
    out, bits, n = bytearray(), 0, 0
    for ch in text:
        if ch in "\r\n\t ":
            continue
        bits = (bits << 6) | ((ord(ch) - 0x21) & 0x3F)
        n += 6
        if n >= 8:
            n -= 8
            out.append((bits >> n) & 0xFF)
    return bytes(out)


def read_class(class_path):
    """Lee un .lvclass sin LabVIEW: nombre, interfaz o no, padres, miembros y el .ctl de
    private data (extraído a un archivo para poder leer los campos)."""
    root = ET.parse(class_path).getroot()
    props = {p.get("Name"): (p.text or "") for p in root.findall("Property")}
    info = {
        "class": os.path.basename(class_path),
        "lvVersion": root.get("LVVersion"),
        "isInterface": props.get("NI.LVClass.IsInterface", "").lower() == "true",
        "members": [],
        "privateData": None,
        "parents": [],
    }
    for it in root.iter("Item"):
        t = it.get("Type")
        if t == "Class Private Data":
            info["privateData"] = it.get("Name")
        elif t in ("VI", "Property Definition", "Folder"):
            info["members"].append({"name": it.get("Name"), "type": t})
    # padres: clase base e interfaces (Parent Libraries / Geneology)
    for it in root.iter("Item"):
        if it.get("Name") == "Parent Libraries":
            for p in it.iter("Item"):
                if p is not it and p.get("URL"):
                    info["parents"].append(p.get("Name"))
    gen = props.get("NI.LVClass.Geneology") or props.get("NI.LVClass.ParentClassLinkInfo")
    if gen and not info["parents"]:
        names = re.findall(rb"([\w .-]+\.lvclass)", _lv_decode(gen))
        info["parents"] = [n.decode(errors="replace") for n in names
                           if n.decode(errors="replace") != info["class"]]
    blob = props.get("NI.LVClass.FlattenedPrivateDataCTL")
    if blob:
        data = _lv_decode(blob)
        if len(data) >= 33:
            length = int.from_bytes(data[29:33], "big")
            info["privateDataBytes"] = length
            info["_ctl"] = data[33:33 + length]
    return info


def private_data_fields(class_path, work_dir):
    """Campos del private data: extrae el .ctl y lo lee con el motor de Zühlke."""
    info = read_class(class_path)
    ctl = info.pop("_ctl", None)
    if not ctl:
        return info, []
    import shutil
    import subprocess
    import tempfile
    os.makedirs(work_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(dir=work_dir)
    try:
        p = os.path.join(tmp, "private.ctl")
        with open(p, "wb") as f:
            f.write(ctl)
        # pylabview extrae los bloques del .ctl; VCTP es la tabla de tipos
        env = dict(os.environ, PYTHONPATH=os.path.join(lvenv.HERE, "engine", "pylabview", "app"))
        script = os.path.join(lvenv.HERE, "engine", "pylabview", "app", "pylabview", "readRSRC.py")
        subprocess.run([lvenv.VENV_PY, script, "-x", "-i", p, "-m", os.path.join(tmp, "x.xml")],
                       cwd=tmp, env=env, capture_output=True, timeout=120)
        try:
            root = ET.parse(os.path.join(tmp, "x.xml")).getroot()
        except (OSError, ET.ParseError) as e:
            info["fieldsError"] = "no se pudo leer el private data: %s" % e
            return info, []
        return info, _fields_from_vctp(root)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_TD = {"String": "string", "Path": "path", "Boolean": "bool", "NumFloat64": "double",
       "NumFloat32": "single", "NumFloatExt": "ext", "NumInt8": "int8", "NumInt16": "int16",
       "NumInt32": "int32", "NumInt64": "int64", "NumUInt8": "uint8", "NumUInt16": "uint16",
       "NumUInt32": "uint32", "NumUInt64": "uint64", "MeasureData": "timestamp",
       "Array": "array", "Cluster": "cluster", "Refnum": "refnum", "LVVariant": "variant",
       "TypeDef": "typedef", "UnitUInt16": "enum", "UnitUInt8": "enum", "UnitUInt32": "enum"}


def _fields_from_vctp(root):
    sec = root.find(".//VCTP/Section")
    if sec is None:
        return []
    flat = sec.findall("TypeDesc")

    def resolve(td):
        tid = td.get("TypeID")
        return flat[int(tid)] if tid is not None and int(tid) < len(flat) else td

    for td in root.iter("TypeDesc"):
        if td.get("Type") == "Cluster" and td.get("Label") == "Cluster of class private data":
            out = []
            for ch in td.findall("TypeDesc"):
                r = resolve(ch)
                t = r.get("Type", "?")
                label = r.get("Label")
                if t == "TypeDef":  # campo con typedef: el nombre del .ctl va en <Label>
                    inner = r.find("TypeDesc")
                    label = label or (inner.get("Label") if inner is not None else None)
                    ctl = [l.get("Text") for l in r.findall("Label")]
                    out.append({"name": label, "type": "typedef",
                                "typedef": ctl[-1] if ctl else None})
                    continue
                out.append({"name": label, "type": _TD.get(t, t)})
            return out
    return []
