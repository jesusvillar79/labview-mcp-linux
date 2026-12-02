"""Entorno común: rutas, motor pylabview y LabVIEWCLI."""
import glob
import os
import re
import subprocess
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VENV_PY = os.path.join(HERE, ".venv", "bin", "python")
ENGINE = os.path.join(HERE, "engine", "scripts", "aixml-pylabview")
PYLV_APP = os.path.join(HERE, "engine", "pylabview", "app")
HELPERS = os.path.join(HERE, "helpers")
WORK = os.path.join(tempfile.gettempdir(), "labview-mcp-linux-%d" % os.getuid())
os.makedirs(WORK, exist_ok=True)

SEP = "\n@@LVMCP@@\n"


def labview_root():
    env = os.environ.get("LABVIEW_ROOT")
    if env:
        return env
    for f in sorted(glob.glob("/etc/natinst/labview-*/labview.dir"), reverse=True):
        try:
            d = open(f).read().strip()
            if os.path.isdir(d):
                return d
        except OSError:
            pass
    c = sorted(glob.glob("/usr/local/natinst/LabVIEW-*"), reverse=True)
    return c[0] if c else None


LV_ROOT = labview_root()
LV_EXE = os.path.join(LV_ROOT, "labview") if LV_ROOT else None
CLI = os.environ.get("LABVIEWCLI", "/usr/local/bin/LabVIEWCLI")
CLI_PORT = os.environ.get("LABVIEW_PORT", "3363")


def run_engine(script, args, timeout=300):
    """Ejecuta un script del motor pylabview (sin LabVIEW). Devuelve (rc, stdout, stderr)."""
    env = dict(os.environ)
    env["PYTHONPATH"] = PYLV_APP + os.pathsep + ENGINE
    cmd = [VENV_PY, os.path.join(ENGINE, script)] + list(args)
    if LV_ROOT and script in ("aixml2vi.py", "vi2aixml.py"):
        cmd += ["--labview-root", LV_ROOT]
    p = subprocess.run(cmd, cwd=WORK, env=env, capture_output=True, text=True,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout, p.stderr


_NOISE = re.compile(r"keysym|xkbcomp|XOpenIM|^> |Errors from xkbcomp")


def run_cli(operation, args, timeout=600, headless=True):
    """Ejecuta una operación de LabVIEWCLI. LabVIEW queda abierto entre llamadas.

    La salida va a un archivo, NO a una tubería: LabVIEW hereda los descriptores del
    CLI y una tubería no se cerraría hasta que LabVIEW terminase.
    """
    out_path = os.path.join(WORK, "cli-%d-%d.out" % (os.getpid(), time.time_ns()))
    log_path = out_path.replace(".out", ".log")
    cmd = [CLI, "-OperationName", operation, "-LabVIEWPath", LV_EXE, "-PortNumber", CLI_PORT,
           "-LogFilePath", log_path]
    cmd += list(args)
    if headless:
        cmd.append("-Headless")
    with open(out_path, "w") as fo:
        p = subprocess.Popen(cmd, stdout=fo, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             cwd=WORK, start_new_session=True)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            rc = -9
    raw = open(out_path, errors="replace").read()
    for f in (out_path, log_path):
        try:
            os.remove(f)
        except OSError:
            pass
    text = "\n".join(l for l in raw.splitlines() if not _NOISE.search(l))
    return rc, text


def cli_operation_output(text):
    """Extrae el bloque entre 'Operation output:' y '<Op> operation succeeded/failed'."""
    m = re.search(r"Operation output:\s*\n(.*?)\n(?:\w+ operation (?:succeeded|failed)\.|Error code)",
                  text, re.S)
    return m.group(1) if m else None
