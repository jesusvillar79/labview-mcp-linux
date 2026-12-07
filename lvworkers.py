"""Workers 5 (Scarfe Controls) example projects on Linux, without LabVIEW.

Workers' own "Create Example Projects" tool builds the source path from text with
Windows separators ("ProjectTemplates\\Source\\Workers\\..."). On Linux, Build Path
takes that whole text as ONE file name, so Project:Open fails with error 7.

This module does the same job in Python: it copies an example folder and rewrites
the project's links that point outside it (all of them go up to the LabVIEW
folder, e.g. "../../../../../vi.lib/addons/_Workers/Library/Workers.lvlib") into
LabVIEW's symbolic form ("/<vilib>/addons/_Workers/Library/Workers.lvlib"), so the
copy opens from any folder. Nothing installed by Workers is modified.
"""
import html
import os
import re
import shutil

# key -> (folder under the LabVIEW folder, project file, title shown by Workers' tool)
EXAMPLES = {
    "fundamentals": (
        "ProjectTemplates/Source/Workers/Fundamentals Sample Project",
        "Fundamentals Sample Project.lvproj", "Workers Fundamentals"),
    "continuous-measurement": (
        "ProjectTemplates/Source/Workers/Continuous Measurement and Logging",
        "Workers Continuous Measurement and Logging.lvproj",
        "Continuous Measurement and Logging"),
    "hal-dmm": (
        "ProjectTemplates/Source/Workers/HAL DMM Demo Project",
        "HAL DMM Demo Project.lvproj", "DMM HAL Demo Project"),
    "message-pump": (
        "user.lib/_Workers/Worker User Library/Message Pump",
        "Message Pump Example.lvproj", "Message Pump (Worker User Library)"),
    "tcp-server-client": (
        "user.lib/_Workers/Worker User Library/TCP Server and Client",
        "TCP Server and Client Example.lvproj",
        "TCP Server and Client (Worker User Library)"),
}

# LabVIEW folder -> symbolic prefix used in .lvproj URLs
SYMBOLIC = (("vi.lib", "vilib"), ("user.lib", "userlib"), ("instr.lib", "instrlib"),
            ("resource", "resource"))

WORKERS_LIB = "vi.lib/addons/_Workers/Library/Workers.lvlib"
BAD_NAME = re.compile(r'[\\/:*?"<>|]')
URL_ATTR = re.compile(r'URL="([^"]*)"')


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def resolve_key(example: str) -> str | None:
    """Accepts a key, the title Workers' tool shows, or the project name."""
    want = _norm(example)
    for key, (folder, proj, title) in EXAMPLES.items():
        names = (key, title, os.path.basename(folder), proj[:-len(".lvproj")])
        if want in (_norm(n) for n in names):
            return key
    return None


def catalog(lv_root: str) -> list[dict]:
    out = []
    for key, (folder, proj, title) in EXAMPLES.items():
        src = os.path.join(lv_root, folder)
        out.append({"example": key, "title": title, "source": src,
                    "installed": os.path.isfile(os.path.join(src, proj))})
    return out


def workers_installed(lv_root: str) -> bool:
    return os.path.isfile(os.path.join(lv_root, WORKERS_LIB))


def name_problem(name: str) -> str | None:
    if not name or not name.strip():
        return "el nombre del proyecto está vacío"
    if BAD_NAME.search(name) or name.strip() != name or name.startswith("."):
        return ("el nombre del proyecto no puede llevar \\ / : * ? \" < > | ni empezar o "
                "terminar con espacio, ni empezar con punto")
    return None


def _inside(path: str, folder: str) -> bool:
    return os.path.commonpath([path, folder]) == folder


def rewrite_url(url: str, src_proj: str, dst_proj: str, lv_root: str) -> str:
    """One URL of a copied project. URLs are relative to the project FILE."""
    raw = html.unescape(url)
    if raw.startswith("/") or not raw:
        return url  # already symbolic (/<vilib>/...) or absolute
    src_dir = os.path.dirname(src_proj)
    target = os.path.normpath(os.path.join(src_proj, raw))
    if _inside(target, src_dir):
        return url  # inside the example: copied along, link unchanged
    for folder, sym in SYMBOLIC:
        base = os.path.join(lv_root, folder)
        if _inside(target, base):
            rel = os.path.relpath(target, base).replace(os.sep, "/")
            return html.escape("/<%s>/%s" % (sym, rel), quote=False)
    return html.escape(os.path.relpath(target, dst_proj).replace(os.sep, "/"), quote=False)


def rewrite_project(text: str, src_proj: str, dst_proj: str, lv_root: str):
    changed = []

    def sub(m):
        new = rewrite_url(m.group(1), src_proj, dst_proj, lv_root)
        if new != m.group(1):
            changed.append((html.unescape(m.group(1)), html.unescape(new)))
        return 'URL="%s"' % new
    return URL_ATTR.sub(sub, text), changed


def launchers(project_dir: str) -> list[str]:
    folder = os.path.join(project_dir, "Launchers")
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".vi"))


def create(lv_root: str, key: str, dest_folder: str, project_name: str) -> dict:
    """Copies the example to dest_folder/project_name/project_name.lvproj."""
    folder, proj, title = EXAMPLES[key]
    src_dir = os.path.join(lv_root, folder)
    src_proj = os.path.join(src_dir, proj)
    dst_dir = os.path.join(dest_folder, project_name)
    dst_proj = os.path.join(dst_dir, project_name + ".lvproj")
    shutil.copytree(src_dir, dst_dir,
                    ignore=shutil.ignore_patterns(proj, "*.aliases", "*.lvlps"))
    with open(src_proj, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    new, changed = rewrite_project(text, src_proj, dst_proj, lv_root)
    with open(dst_proj, "w", encoding="utf-8-sig", newline="") as f:
        f.write(new)
    files = sum(len(fs) for _, _, fs in os.walk(dst_dir))
    return {"example": key, "title": title, "project": dst_proj, "folder": dst_dir,
            "files": files, "linksRewritten": changed, "launchers": launchers(dst_dir)}


# --- Workers' own tools on Linux --------------------------------------------------------
# VIs of Workers 5.0 (sc_workers_framework_core 5.0.0.14, sc_workers_development_tools
# 5.0.0.9) with string constants that hold a Windows relative path ("vi.lib\addons\...")
# and feed Build Path. Found by exporting all 1,416 VIs Workers installs. Most of them are
# password protected by their author (LabVIEW error 1040): those are reported, never touched.
AFFECTED = [
    "project/_Workers/_support/Change Inheritance/Setup.vi",
    "project/_Workers/_support/Common/Workers Paths.vi",
    "project/_Workers/_support/Common/Write Create Local API Request VI Flag.vi",
    "project/_Workers/_support/Common/Write Create Experimental Dynamic Dispatch Request VI.vi",
    "project/_Workers/_support/Common/Read Create Case Label for API VIs.vi",
    "project/_Workers/_support/Common/Read API Icon Text Position.vi",
    "project/_Workers/_support/Common/Read Create Experimental Dynamic Dispatch Request VI.vi",
    "project/_Workers/_support/Common/Read Create Local API Request VI Flag.vi",
    "project/_Workers/_support/Common/Read Detect Terminals by Data Type Flag.vi",
    "project/_Workers/_support/Common/Find all Classes Inherited from Worker.lvclass.vi",
    "project/_Workers/_support/Select Parent Class/Create Worker Class Inheritance Tree.vi",
    "project/_Workers/_support/Workers Public API Builder/Create Load Worker VI/Setup.vi",
    "project/_Workers/_support/Workers Public API Builder/Create Request/Setup.vi",
    "project/_Workers/_support/Workers Public API Builder/Create Start Exiting VI/Setup.vi",
    "project/_Workers/_support/Workers Public API Builder/Create Response/Update TypeDefs.vi",
    "project/_Workers/_support/Workers Public API Builder/Create Response/Setup.vi",
    "project/_Workers/_support/Upgrade Project/Replace Debug Client Loader v5 VI.vi",
    "project/_Workers/_support/Upgrade Project/Replace Missing VIs QUICK.vi",
    "project/_Workers/_support/Upgrade Project/Replace Missing VIs.vi",
    "project/_Workers/_support/Upgrade Project/Find all VIs in Target.vi",
    "project/_Workers/_support/Workers Tools Menu/Open Example Project.vi",
    "project/_Workers/_support/Workers Tools Menu/Read Update Project Button State.vi",
    "project/_Workers/_support/Workers Tools Menu/Write Update Project Button State.vi",
    "project/_Workers/_support/Worker User Library/Set Library Folder Paths.vi",
    "project/_Workers/_support/Worker User Library/Check Folder Already Exists.vi",
    "project/_Workers/_support/Worker User Library/Remove Worker Library Paths Dialog.vi",
    "project/_Workers/_support/Worker User Library/Get Library Folder Paths.vi",
    "project/_Workers/_support/Debug Server/Debug Server First Launch Check.vi",
    "project/_Workers/_support/Create Base Class/Setup.vi",
    "project/_Workers/_support/Create Base Class/Create new Base Class.vi",
    "project/_Workers/_support/Worker Call-Chain Viewer/Setup.vi",
    "project/_Workers/_support/Create New Worker/Add Worker to Manager.vi",
    "project/_Workers/_support/Create New Worker/Read Workers Version.vi",
    "project/_Workers/_support/Create New Worker/Add Worker to Managers Block Diagram.vi",
    "project/_Workers/_support/Create New Worker/Write User Template Path to Temp Directory.vi",
    "project/_Workers/_support/Create New Worker/Create new Worker Class NEW.vi",
    "project/_Workers/_support/Create New Worker/Create Set Initialization Data VI.vi",
    "project/_Workers/_support/Create New Worker/Setup.vi",
    "project/_Workers/_support/Create New Worker/Read User Template Path from Temp Directory.vi",
    "project/_Workers/_support/Create New Worker/Add Workers Cluster to Manager Private Data.vi",
    "project/_Workers/_support/Create Launcher/Check Initialization Data CTL Path.vi",
    "project/_Workers/_support/Create Launcher/Create new Standard Launcher VI.vi",
    "project/_Workers/_support/Create Example Projects/Create new Example Project.vi",
    "project/_Workers/_support/MHL Case Viewer/Setup.vi",
    "vi.lib/addons/_Workers/Library/Classes/Worker/Dynamically Call Error Log.vi",
]

# Folders Workers installs (what the backup covers)
INSTALLED_FOLDERS = ["vi.lib/addons/_Workers", "project/_Workers", "user.lib/_Workers",
                     "ProjectTemplates/Source/Workers"]

_STRING_CONST = re.compile(r'<Constant [^>]*type="string"[^>]*value="([^"]*)"')


def is_path_constant(value: str) -> bool:
    """A Windows relative path in a string constant. Not: format codes (\\n), the single
    backslash Workers uses as a WID separator, absolute C:\\ paths of the author's PC, the
    Windows-only Debug Server .exe."""
    if "\\" not in value or re.search(r"\\n", value) or not value.strip("\\"):
        return False
    if re.match(r"[A-Za-z]:\\", value) or ".exe" in value.lower():
        return False
    return True


def path_constants(aixml: str) -> list[str]:
    """String constant values (decoded) of an exported VI that are Windows paths."""
    out = set()
    for m in _STRING_CONST.finditer(aixml):
        v = html.unescape(m.group(1).replace("\\\\", "\\"))
        if is_path_constant(v):
            out.add(v)
    return sorted(out)


def linux_path(value: str) -> str:
    return re.sub(r"\\+", "/", value)


def backup(lv_root: str, dest_dir: str, stamp: str) -> str:
    import tarfile
    path = os.path.join(dest_dir, "Workers-backup-%s.tgz" % stamp)
    with tarfile.open(path, "w:gz") as tar:
        for folder in INSTALLED_FOLDERS:
            full = os.path.join(lv_root, folder)
            if os.path.isdir(full):
                tar.add(full, arcname=folder)
    return path
