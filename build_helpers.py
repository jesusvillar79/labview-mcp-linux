#!/usr/bin/env python3
"""Genera los VIs auxiliares que LabVIEWCLI RunVI puede ejecutar.

LabVIEWCLI -OperationName RunVI llama al VI por referencia con un conector fijo
(patrón 4815): entrada array de strings en conIdx 11, salida string en conIdx 2
y salida int32 (código de retorno) en conIdx 3. Este script toma los VIs auxiliares
de Zühlke (lvai_run_and_read_typed, lvai_exec_state), que tienen controles string
sueltos, y los adapta a ese conector:

  * cada control string de entrada se sustituye por un Index Array sobre "Inputs"
    que produce el MISMO nombre de cable (en AIXML el cable es solo un nombre);
  * las salidas string se concatenan con un separador en "Output";
  * una salida int32 opcional va a "Return Code".
"""
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(HERE, "vendor")
HELPERS = os.path.join(HERE, "helpers")
SEP = "\\0A@@LVMCP@@\\0A"  # separador entre salidas (codificado AIXML)

SPECS = {
    "mcp_run_and_read.vi": {
        "src": "lvai_run_and_read_typed.xml",
        "inputs": ["VI Path", "Input Names", "Input Values"],
        "outputs": ["values xml", "error xml"],
        "code": None,
        "desc": "RunVI wrapper: Inputs[0]=VI path, [1]=names, [2]=values (newline separated). "
                "Output = values xml + SEP + error xml.",
    },
    "mcp_exec_state.vi": {
        "src": "lvai_exec_state.xml",
        "inputs": ["vi path"],
        "outputs": ["exec state", "linker errors xml", "errors xml", "details xml", "source"],
        "code": "code",
        "desc": "RunVI wrapper: Inputs[0]=VI path. Output = exec state, linker errors, errors, "
                "details, source separated by SEP; Return Code = error code.",
    },
}


# Auxiliares de Zühlke que se adaptan con la regla GENERAL (adapt_generic): sus controles son
# strings (así los diseñó Zühlke, para que se puedan asignar por VI Server) y un "error in"
# opcional. Todas sus salidas se devuelven, en el orden del archivo, separadas por SEP.
GENERIC = [
    # diagrama e icono
    "lvai_cleanup_diagram",
    "lvdoc_get_icon",
    "lvdoc_set_icon",
    # ejecutar VIs que no terminan solos
    "lvai_run_for_ms",
    # proyectos
    "lvai_open_project",
    "lvai_close_active_project",
    # clases e interfaces LVOOP
    "lvai_create_class",
    "lvai_create_interface",
    "lvai_set_class_interfaces",
    "lvai_create_accessors",
    # librerías .lvlib
    "lvai_create_library",
    "lvai_add_one_to_library",
    "lvai_remove_one_from_library",
    "lvai_move_to_folder_library",
    "lvai_set_library_description",
    # LUnit
    "lvlu_add_test_method",
    "lvlu_run_tests",
    # documentación Word (propio, en helpers-src/): imprime VIs a HTML para sacar sus imágenes
    "lvmcp_print_docs",
    # Workers (propio): cambia el valor de constantes de texto por scripting, sin recomponer
    "lvworkers_replace_string_constants",
    # Workers (propio): guarda una copia de una clase con otro nombre sin tocar el original
    "lvworkers_save_class_as",
    # Workers (propio): lanza un launcher de prueba con la ruta de una clase y dice si sigue corriendo
    "lvworkers_try_worker",
]

ERR_TYPE = "cluster{bool.status,int32.code,string.source}"

# DQMH 7.x (Delacor): envoltorios de Zühlke que llaman a los VIs de scripting de Delacor como
# subVIs. Solo se generan si DQMH está instalado (LabVIEW/project/Delacor/DQMH): el composer
# resuelve esas llamadas buscando ahí. Los SUB se componen TAL CUAL (otros envoltorios los
# llaman por nombre con su propio conector); los GENERIC pasan por el adaptador.
DQMH_SUB = [
    "lvdqmh_close_modules_dqmh7",
    "lvdqmh_pick_event_dqmh7",
    "lvdqmh_find_testers_dqmh7",
    "lvbd_fill_unwired_inputs",
    "lvbd_connect_by_names",
    "lvbd_splice_by_names",
]
DQMH_GENERIC = [
    "lvdqmh_new_module_dqmh7",
    "lvdqmh_script_new_event_dqmh7",
    "lvdqmh_remove_event_dqmh7",
    "lvdqmh_rename_event_dqmh7",
    "lvdqmh_remove_do_something_dqmh7",
    "lvdqmh_dirty_members",
    "lvdqmh_save_library",
    "lvdqmh_wire_tester_event",
    "lvdqmh_place_frame_handler",
]


# Workers 5 (Scarfe Controls): launcher genérico que create_worker usa para probar un worker
# nuevo. Llama a Worker Launcher Template.vi de Workers: solo se genera si Workers está instalado.
WORKERS_SUB = [
    "lvworkers_worker_launcher",
]


def workers_dir():
    from lvenv import LV_ROOT
    d = os.path.join(LV_ROOT or "", "vi.lib", "addons", "_Workers")
    return d if os.path.isdir(d) else None


def dqmh_dir():
    from lvenv import LV_ROOT
    d = os.path.join(LV_ROOT or "", "project", "Delacor", "DQMH")
    return d if os.path.isdir(d) else None


def helper_source(name):
    """AIXML original: engine/helpers-src (lo descarga setup.sh), vendor/ o helpers-src/
    (auxiliares propios de este proyecto)."""
    for d in (os.path.join(HERE, "engine", "helpers-src"), VENDOR, os.path.join(HERE, "helpers-src")):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    sys.exit("no se encuentra %s (ejecuta ./setup.sh --force-engine)" % name)


def hoist_nested_controls(text):
    """Sube al diagrama raíz los controles que están DENTRO de estructuras (los envoltorios de
    Zühlke para DQMH los ponen en el marco de caso donde se usan: RunVIAsTopLevel los asigna
    por nombre). RunVI solo ve el conector, así que el control se mueve a la raíz y su valor
    entra por un túnel en cada nivel: en una Case Structure, un túnel en la estructura y uno
    en CADA marco (sin conectar en los demás); en un bucle, un túnel simple. Dentro, el cable
    conserva su nombre original, así que los nodos que lo usan no cambian."""
    head, sep, tail = text.partition("</VI>")
    root = ET.fromstring(head + sep)
    by_uid = {el.get("uid"): el for el in root.iter() if el.get("uid")}
    parent_of = {c: p for p in root.iter() for c in p}
    nested = [el for el in root.iter("Control") if el.get("uid_parent") not in (None, "root")]
    if not nested:
        return text
    uid = [30000]

    def new_uid():
        uid[0] += 1
        return str(uid[0])

    def next_in(struct):
        ids = [int(t.get("_id")[2:]) for t in struct if t.tag == "Tunnel"
               and (t.get("_id") or "").startswith("In") and t.get("_id")[2:].isdigit()]
        return "In%d" % (max(ids) + 1 if ids else 1)

    for ctl in nested:
        wire_inner = re.match(r"value:(.+)", ctl.get("outputs")).group(1)
        # cadena de contenedores desde la raíz hasta el del control
        chain, el = [], by_uid[ctl.get("uid_parent")]
        while el is not None and el is not root:
            chain.append(el)
            el = parent_of.get(el)
        chain.reverse()
        wire = "%s.hoist" % ctl.get("uid")
        i = 0
        while i < len(chain):
            st = chain[i]
            kind = st.get("_name", "")
            if st.tag == "Structure" and kind == "Case Structure":
                frame = chain[i + 1]
                last = i + 1 == len(chain) - 1
                tid = next_in(st)
                out_w = wire_inner if last else "%s.h%d" % (ctl.get("uid"), i)
                t = ET.Element("Tunnel", {"_id": tid, "inputs": "value:" + wire, "uid": new_uid(),
                                          "uid_parent": st.get("uid")})
                st.insert(0, t)
                for fr in [c for c in st if c.tag == "CaseFrame"]:
                    ft = ET.Element("Tunnel", {"_id": tid, "outputs": "value:" + (
                        out_w if fr is frame else ""), "uid": new_uid(), "uid_parent": fr.get("uid")})
                    fr.insert(0, ft)
                wire = out_w
                i += 2
            elif st.tag == "Structure" and kind in ("For Loop", "While Loop"):
                last = i == len(chain) - 1
                tid = next_in(st)
                out_w = wire_inner if last else "%s.h%d" % (ctl.get("uid"), i)
                tu = new_uid()
                st.insert(0, ET.Element("Tunnel", {"_id": tid, "inputs": "value:" + wire,
                                                   "outputs": "value:" + out_w, "uid": tu,
                                                   "uid_parent": st.get("uid")}))
                wire = out_w
                i += 1
            else:
                sys.exit("hoist: estructura no soportada %s %s" % (st.tag, kind))
        parent_of[ctl].remove(ctl)
        ctl.set("uid_parent", "root")
        ctl.set("outputs", "value:%s.hoist" % ctl.get("uid"))
        root.insert(0, ctl)
    ET.indent(root, "  ")
    return ET.tostring(root, encoding="unicode") + tail


def adapt_generic(src_name):
    """Adapta un auxiliar de Zühlke al conector de RunVI (4815).

    * cada control string -> Index Array sobre "Inputs" (mismo nombre de cable);
    * "error in" -> constante sin error con el mismo cable;
    * cada indicador -> string tal cual, o Flatten To XML si es de otro tipo;
    Devuelve (xml, manifest) con los nombres de entradas y salidas en orden."""
    lines = hoist_nested_controls(open(helper_source(src_name + ".xml"),
                                       encoding="utf-8").read()).splitlines()
    out, ins, outs = [], [], []
    for ln in lines:
        s = ln.strip()
        if s == "</VI>":
            break
        m = re.match(r'<(Control|Indicator) _name="([^"]+)"', s)
        if m and 'uid_parent="root"' not in s:
            # terminal dentro de una estructura (p. ej. un contador en un bucle): se queda
            # como está, fuera del conector
            ln = re.sub(r' conIdx="\d+"', "", ln)
            ln = re.sub(r' connection="\w+"', "", ln)
            m = None
        if m:
            kind, name = m.groups()
            typ = re.search(r'type="([^"]+)"', s).group(1)
            if kind == "Control":
                w = re.search(r'outputs="value:([^"]+)"', s).group(1)
                if typ == "string":
                    ins.append((name, w, None, None))
                    continue
                if typ != ERR_TYPE:
                    # otro tipo: llega como XML de LabVIEW (Flatten To XML) y se convierte con
                    # Unflatten From XML; el control se vuelve la constante de "type"
                    uid = re.search(r' uid="(\d+)"', s).group(1)
                    val = re.search(r' value="([^"]*)"', s)
                    out.append('  <Constant _name="type of %s" outputs="value:%s.typ" type="%s" '
                               'uid="%s" uid_parent="root" value="%s"/>'
                               % (name, uid, typ, uid, val.group(1) if val else ""))
                    ins.append((name, w, typ, "%s.typ" % uid))
                    continue
                if typ == ERR_TYPE:
                    uid = re.search(r' uid="(\d+)"', s).group(1)
                    out.append('  <Constant _name="no error" outputs="value:%s" type="%s" uid="%s" '
                               'uid_parent="root" value="[false,0,]"/>' % (w, ERR_TYPE, uid))
                    continue
            w = re.search(r'inputs="value:([^"]*)"', s).group(1)
            outs.append((name, typ, w))
            if name in ("Inputs", "Output", "Return Code"):
                # choca con los terminales de RunVI: se renombra la etiqueta (el manifest
                # conserva el nombre original)
                ln = ln.replace('_name="%s"' % name, '_name="%s (helper)"' % name, 1)
            ln = re.sub(r' conIdx="\d+"', "", ln)
            ln = re.sub(r' connection="\w+"', "", ln)
        out.append(ln)

    uid = 9000  # por encima de los uids de Zühlke
    new = ['  <Control _name="Inputs" conIdx="11" connection="recommended" description="Arguments '
           'from LabVIEWCLI RunVI." outputs="value:%d.value" type="array{string}" uid="%d" '
           'uid_parent="root" value="[]"/>' % (uid, uid)]
    arr = "%d.value" % uid
    for i, (name, w, _typ, typw) in enumerate(ins):
        uid += 1
        new.append('  <Constant _name="idx %d" outputs="value:%d.value" type="int32" uid="%d" '
                   'uid_parent="root" value="%d"/>' % (i, uid, uid, i))
        idx = uid
        uid += 1
        el = w if typw is None else "%d.element" % uid
        new.append('  <Node _name="Index Array" inputs="array:%s,index:%d.value" outputs="element:%s" '
                   'uid="%d" uid_parent="root"/>' % (arr, idx, el, uid))
        if typw is not None:
            uid += 1
            new.append('  <Node _name="Unflatten From XML" inputs="xml string:%s,type:%s" '
                       'outputs="value:%s" uid="%d" uid_parent="root"/>'
                       % (el, typw, w, uid))
    uid += 1
    sep = uid
    new.append('  <Constant _name="separator" outputs="value:%d.value" type="string" uid="%d" '
               'uid_parent="root" value="%s"/>' % (sep, sep, SEP))
    parts = []
    for i, (name, typ, w) in enumerate(outs):
        if typ != "string":
            uid += 1
            new.append('  <Node _name="Flatten To XML" inputs="anything:%s" outputs="xml string:%d.xml" '
                       'uid="%d" uid_parent="root"/>' % (w, uid, uid))
            w = "%d.xml" % uid
        if i:
            parts.append("string:%d.value" % sep)
        parts.append("string:%s" % w)
    uid += 1
    cat = uid
    new.append('  <Node _name="Concatenate Strings" inputs="%s" outputs="concatenated string:%d.cat" '
               'uid="%d" uid_parent="root"/>' % (",".join(parts), cat, cat))
    uid += 1
    new.append('  <Indicator _name="Output" conIdx="2" connection="recommended" description="All '
               'results separated by @@LVMCP@@." inputs="value:%d.cat" type="string" uid="%d" '
               'uid_parent="root" value=""/>' % (cat, uid))
    uid += 1
    new.append('  <Constant _name="zero" outputs="value:%d.value" type="int32" uid="%d" '
               'uid_parent="root" value="0"/>' % (uid, uid))
    zero = uid
    uid += 1
    new.append('  <Indicator _name="Return Code" conIdx="3" connection="recommended" '
               'inputs="value:%d.value" type="int32" uid="%d" uid_parent="root" value="0"/>'
               % (zero, uid))
    xml = "\n".join(out + new + ["</VI>", '<?lvmcp pane="4815"?>', ""])
    manifest = {"inputs": [[n, t or "string"] for n, _, t, _w in ins], "outputs": [[n, t] for n, t, _ in outs]}
    return xml, manifest


def attr_escape(s):
    return (s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def build_xml(spec):
    text = open(helper_source(spec["src"]), encoding="utf-8").read()
    lines = text.splitlines()
    out = []
    in_wires = {}
    out_wires = {}
    code_wire = None
    for ln in lines:
        s = ln.strip()
        m = re.match(r'<(Control|Indicator) _name="([^"]+)"', s)
        if m:
            kind, name = m.groups()
            if kind == "Control" and name in spec["inputs"]:
                w = re.search(r'outputs="value:([^"]+)"', s).group(1)
                in_wires[name] = w
                continue  # se elimina; lo sustituye un Index Array
            if kind == "Indicator":
                w = re.search(r'inputs="value:([^"]*)"', s).group(1)
                if name in spec["outputs"]:
                    out_wires[name] = w
                if spec["code"] and name == spec["code"]:
                    code_wire = w
            # fuera del conector: quitar conIdx/connection
            ln = re.sub(r' conIdx="\d+"', "", ln)
            ln = re.sub(r' connection="\w+"', "", ln)
        if s == "</VI>":
            break
        out.append(ln)

    missing = [n for n in spec["inputs"] if n not in in_wires] + \
              [n for n in spec["outputs"] if n not in out_wires]
    if missing:
        sys.exit("faltan terminales en %s: %s" % (spec["src"], missing))

    uid = 4200
    new = []
    new.append('  <Control _name="Inputs" conIdx="11" connection="recommended" description="Arguments '
               'from LabVIEWCLI RunVI." outputs="value:%d.value" type="array{string}" uid="%d" '
               'uid_parent="root" value="[]"/>' % (uid, uid))
    arr = "%d.value" % uid
    for i, name in enumerate(spec["inputs"]):
        uid += 1
        new.append('  <Constant _name="idx %d" outputs="value:%d.value" type="int32" uid="%d" '
                   'uid_parent="root" value="%d"/>' % (i, uid, uid, i))
        idx = "%d.value" % uid
        uid += 1
        new.append('  <Node _name="Index Array" inputs="array:%s,index:%s" outputs="element:%s" '
                   'uid="%d" uid_parent="root"/>' % (arr, idx, in_wires[name], uid))
    uid += 1
    sep_uid = uid
    new.append('  <Constant _name="separator" outputs="value:%d.value" type="string" uid="%d" '
               'uid_parent="root" value="%s"/>' % (uid, uid, SEP))
    parts = []
    for i, name in enumerate(spec["outputs"]):
        if i:
            parts.append("string:%d.value" % sep_uid)
        parts.append("string:%s" % out_wires[name])
    uid += 1
    cat = uid
    new.append('  <Node _name="Concatenate Strings" inputs="%s" outputs="concatenated string:%d.cat" '
               'uid="%d" uid_parent="root"/>' % (",".join(parts), cat, cat))
    uid += 1
    new.append('  <Indicator _name="Output" conIdx="2" connection="recommended" description="All '
               'results separated by @@LVMCP@@." inputs="value:%d.cat" type="string" uid="%d" '
               'uid_parent="root" value=""/>' % (cat, uid))
    if code_wire is None:
        uid += 1
        new.append('  <Constant _name="zero" outputs="value:%d.value" type="int32" uid="%d" '
                   'uid_parent="root" value="0"/>' % (uid, uid))
        code_wire = "%d.value" % uid
    uid += 1
    new.append('  <Indicator _name="Return Code" conIdx="3" connection="recommended" description='
               '"Error code." inputs="value:%s" type="int32" uid="%d" uid_parent="root" value="0"/>'
               % (code_wire, uid))
    # descripción del VI
    out[0] = re.sub(r'description="[^"]*"', 'description="%s"' % attr_escape(spec["desc"]), out[0], 1)
    return "\n".join(out + new + ["</VI>", '<?lvmcp pane="4815"?>', ""])


def compose(aixml_path, vi_path, search=()):
    from lvenv import run_engine
    extra = []
    for d in search:
        extra += ["--search", d]
    return run_engine("aixml2vi.py", [aixml_path, vi_path] + extra, timeout=900)


def _write_and_compose(vi, xml, search=()):
    ET.fromstring(xml.split("<?lvmcp")[0])  # XML bien formado
    xp = os.path.join(HELPERS, vi.replace(".vi", ".xml"))
    open(xp, "w", encoding="utf-8").write(xml)
    rc, so, se = compose(xp, os.path.join(HELPERS, vi), search)
    print(vi, "rc=%d" % rc, (so + se).strip().splitlines()[-1:])
    if rc:
        print(se[-3000:])
        sys.exit(1)


def main():
    import json
    sys.path.insert(0, HERE)
    os.makedirs(HELPERS, exist_ok=True)
    only = set(sys.argv[1:])  # opcional: regenerar solo algunos
    for vi, spec in SPECS.items():
        if not only or vi[:-3] in only:
            _write_and_compose(vi, build_xml(spec))
    manifest = {}
    for name in GENERIC:
        xml, manifest[name + ".vi"] = adapt_generic(name)
        if not only or name in only:
            _write_and_compose(name + ".vi", xml)
    dq = dqmh_dir()
    if dq is None:
        print("DQMH no está instalado (LabVIEW/project/Delacor/DQMH): se omiten sus auxiliares")
    else:
        for name in DQMH_SUB:
            if not only or name in only or "dqmh" in only:
                _write_and_compose(name + ".vi", open(helper_source(name + ".xml"),
                                                      encoding="utf-8").read(), [dq])
        for name in DQMH_GENERIC:
            xml, manifest[name + ".vi"] = adapt_generic(name)
            if not only or name in only or "dqmh" in only:
                _write_and_compose(name + ".vi", xml, [dq])
    if workers_dir() is None:
        print("Workers no está instalado (vi.lib/addons/_Workers): se omite su launcher de prueba")
    else:
        for name in WORKERS_SUB:
            if not only or name in only or "workers" in only:
                _write_and_compose(name + ".vi", open(helper_source(name + ".xml"),
                                                      encoding="utf-8").read())
    with open(os.path.join(HELPERS, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
