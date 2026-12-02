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


def attr_escape(s):
    return (s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def build_xml(spec):
    text = open(os.path.join(VENDOR, spec["src"]), encoding="utf-8").read()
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


def compose(aixml_path, vi_path):
    from lvenv import run_engine
    return run_engine("aixml2vi.py", [aixml_path, vi_path])


def main():
    sys.path.insert(0, HERE)
    os.makedirs(HELPERS, exist_ok=True)
    for vi, spec in SPECS.items():
        xml = build_xml(spec)
        ET.fromstring(xml.split("<?lvmcp")[0])  # XML bien formado
        xp = os.path.join(HELPERS, vi.replace(".vi", ".xml"))
        open(xp, "w", encoding="utf-8").write(xml)
        rc, so, se = compose(xp, os.path.join(HELPERS, vi))
        print(vi, "rc=%d" % rc, (so + se).strip().splitlines()[-1:] )
        if rc:
            print(se[-3000:])
            sys.exit(1)


if __name__ == "__main__":
    main()
