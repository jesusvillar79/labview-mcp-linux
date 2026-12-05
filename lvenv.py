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


def _run_cli_once(cmd, timeout):
    out_path = os.path.join(WORK, "cli-%d-%d.out" % (os.getpid(), time.time_ns()))
    log_path = out_path.replace(".out", ".log")
    cmd = cmd[:5] + ["-LogFilePath", log_path] + cmd[5:]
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
        if os.environ.get("LVMCP_KEEP_LOGS"):
            break  # depuración: conservar salida y log del CLI en WORK
        try:
            os.remove(f)
        except OSError:
            pass
    return rc, "\n".join(l for l in raw.splitlines() if not _NOISE.search(l))


def run_cli(operation, args, timeout=600, headless=True):
    """Ejecuta una operación de LabVIEWCLI. LabVIEW queda abierto entre llamadas.

    La salida va a un archivo, NO a una tubería: LabVIEW hereda los descriptores del
    CLI y una tubería no se cerraría hasta que LabVIEW terminase.

    Dos fallos medidos de LabVIEW sin ventana, que se tratan aquí:
    * a veces el LabVIEW recién lanzado no contesta en el puerto en los 60 s del CLI (la
      operación NO se ejecutó): se cierra y se reintenta una vez con uno nuevo;
    * si nuestro LabVIEW sigue vivo pero ya no contesta, el CLI lanza OTRA instancia, ejecuta
      ahí la operación (sin el proyecto activo ni lo cargado), deja un LabVIEW con ventana
      (_LabVIEWCLI_StopService.vi) y en cada llamada siguiente lanzaría uno más: se cierran
      todos y la llamada se da por fallida.
    """
    cmd = [CLI, "-OperationName", operation, "-LabVIEWPath", LV_EXE, "-PortNumber", CLI_PORT]
    cmd += list(args)
    if headless:
        cmd.append("-Headless")
    for attempt in (1, 2):
        before = headless_pids()
        rc, text = _run_cli_once(cmd, timeout)
        launched = "LabVIEW launched successfully" in text
        connected = "Connection established" in text
        if launched and not connected and attempt == 1 and headless:
            kill_headless()
            continue
        off_port = connected and "at port number" not in text
        if launched and (before or off_port):
            killed = kill_headless()
            _kill_stop_service()
            return -350001, (text + "\n\nLVMCP: el LabVIEW sin ventana dejó de responder; se "
                             "cerraron %d instancias. Repite la operación." % killed)
        return rc, text
    return rc, text


def _kill_stop_service(seconds=8):
    """El CLI, cuando tuvo que lanzar LabVIEW por su cuenta, abre al terminar
    _LabVIEWCLI_StopService.vi con la asociación de escritorio de .vi (un LabVIEW CON
    ventana). Es un artefacto de esa llamada: se cierra."""
    t = time.time()
    while time.time() - t < seconds:
        r = subprocess.run(["pgrep", "-f", r"labview -launch .*_LabVIEWCLI_StopService\.vi"],
                           capture_output=True, text=True)
        pids = [int(x) for x in r.stdout.split()]
        for pid in pids:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        if pids:
            return
        time.sleep(1)


def headless_pids():
    """PIDs de los LabVIEW sin ventana (los que arranca LabVIEWCLI -Headless)."""
    r = subprocess.run(["pgrep", "-f", r"natinst/LabVIEW.*/labview --headless"],
                       capture_output=True, text=True)
    return [int(x) for x in r.stdout.split()]


def kill_headless(wait=20):
    """SIGTERM (y SIGKILL si hace falta) a todos los LabVIEW sin ventana. Nunca toca un
    LabVIEW con ventana."""
    pids = headless_pids()
    for sig in (15, 9):
        for p in pids:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        t = time.time()
        while time.time() - t < wait and any(os.path.exists("/proc/%d" % p) for p in pids):
            time.sleep(0.5)
        if not any(os.path.exists("/proc/%d" % p) for p in pids):
            break
    return len(pids)


def cli_operation_output(text):
    """Extrae el bloque entre 'Operation output:' y '<Op> operation succeeded/failed'."""
    m = re.search(r"Operation output:\s*\n(.*?)\n(?:\w+ operation (?:succeeded|failed)\.|Error code)",
                  text, re.S)
    return m.group(1) if m else None
