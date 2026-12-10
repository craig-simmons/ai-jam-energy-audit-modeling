"""Set up one Windows machine for the energy audit modeling workflow.

Run by install.bat with Python 3.12. Safe to rerun: every step checks first and
skips what is already in place. Two modes, decided by how install.bat was started:

  normal          per-user pieces only; admin-only items are checked and listed
                  in a "needs IT" file
  administrator   only runs the bundled installer for OpenStudio Application 1.11
                  (the CLI and EnergyPlus the model server uses), interactively, so
                  the person at the keyboard reads and accepts its license themselves.
                  install.bat does this itself, without Python; this script does the
                  same when started elevated by hand. Nothing per-user runs, since it
                  would land in the administrator's profile.

The model server runs natively from a per-user venv (no admin rights needed). Its two
OpenStudio measure libraries (common measures, ComStock) come as zips in the package's
measure-libraries folder and are unpacked to %LOCALAPPDATA%\\CEG\\openstudio-mcp\\measures,
outside any project and outside the tools copy (which a new version replaces). Flag
--with-docker also pulls the container image, for a user who wants that path.

In normal mode it installs the plugin into the user's Claude Code (claude_install.py): a
local marketplace folder under %LOCALAPPDATA%\\CEG, then `claude plugin marketplace add`
and `claude plugin install`, run with a Claude Code binary it finds. The installed copy's
.mcp.json starts the model server with this Python's absolute path. The same marketplace
carries photo-review when the package holds its zip, installed the same way and then
checked with its own check_deps.py under this Python.

Never touches the openstudio-modeling plugin or ~/.openstudio-bridge/config.json, and
never writes Claude's config files itself: plugin installs and the optional removal of
the 0.3.x Docker server entry (asked Y/N, default No, dated backup first) go through the
claude commands. Never prints or reads back the NLR key.
"""
import argparse
import ctypes
import datetime as dt
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))   # install.bat runs "python -I", which leaves the script's folder off sys.path
import claude_install  # noqa: E402

PACKAGE = HERE.parent
LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
CEG = LOCALAPPDATA / "CEG"
TOOLS_DIR = CEG / "energy-audit-modeling"
MARKETPLACE_DIR = CEG / "claude-marketplace"
LOG_PATH = CEG / "energy-audit-modeling-install.log"
NEEDS_IT = CEG / "energy-audit-modeling-needs-IT.txt"
NREL_ENV = Path.home() / ".config" / "nrel" / "nrel.env"
IMAGE = "nrel/openstudio-mcp:v1.3.1"
VENV_NAME = "venv-osmcp"
SERVER_VERSION = "1.3.1"
BINDINGS = "openstudio==3.11.0"
BUILD_TOOLS = ["setuptools>=69", "wheel"]
SOURCE_ZIP = "openstudio-mcp-src.zip"
MEASURES_ROOT = CEG / "openstudio-mcp" / "measures"   # the launcher looks here too
LIBRARY_DIR = "measure-libraries"
LIBRARY_MARKER = "measure-library.json"
APP_INSTALLER = "*OpenStudioApplication-1.11*.exe"   # the download site prefixes it (assets_v1.11.1_...)
PLACEHOLDER = "PASTE_KEY_HERE"
NLR_KEY_URL = "https://developer.nlr.gov/docs/api-key"
SCHOOL_PHRASE = "Set up this project: <project folder>"


class SetupError(Exception):
    """A step that must work did not."""


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------

def log(msg=""):
    try:
        print(msg)
    except UnicodeEncodeError:   # claude's own messages carry characters a cp1252 pipe can't show
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(str(msg).encode(enc, errors="replace").decode(enc, errors="replace"))
    CEG.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")


def step(n, title):
    log(f"\n[{n}] {title}")


@dataclass
class Report:
    done: list = field(default_factory=list)       # (item, note)
    needs_it: list = field(default_factory=list)   # (item, why, what IT does)
    user: list = field(default_factory=list)       # (item, what the user does)
    optional: list = field(default_factory=list)   # (item, note): not a to-do, only needed for some work

    def maybe(self, item, note):
        self.optional.append((item, note))
        log(f"  ..  {item} (optional): {note}")

    def ok(self, item, note=""):
        self.done.append((item, note))
        log(f"  OK  {item}" + (f": {note}" if note else ""))

    def it(self, item, why, action):
        self.needs_it.append((item, why, action))
        log(f"  IT  {item}: {why}")

    def todo(self, item, action):
        self.user.append((item, action))
        log(f"  --  {item}: {action}")


def needs_it_text(report, user, machine):
    """The note to hand IT. Empty string when nothing needs admin rights."""
    if not report.needs_it:
        return ""
    lines = [f"Energy audit modeling setup: admin installs needed on {machine} for {user}", "",
             "Run install.bat once more as administrator (right-click, Run as administrator).",
             "It installs each item below from the bundled installers and asks before each one.", ""]
    for i, (item, why, action) in enumerate(report.needs_it, 1):
        lines += [f"{i}. {item}", f"   Why: {why}", f"   What it does: {action}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# small probes (each returns facts, never raises)
# ---------------------------------------------------------------------------

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run(cmd, timeout=120):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)


def venv_python(venv):
    return Path(venv) / "Scripts" / "python.exe"


def installed_server_version(venv, runner=None):
    """Version of openstudio-mcp in the venv, or None (no venv, not installed, unreadable)."""
    py = venv_python(venv)
    if not py.is_file():
        return None
    code, out = (runner or run)([str(py), "-m", "pip", "show", "openstudio-mcp"])
    if code != 0:
        return None
    for line in out.splitlines():
        if line.startswith("Version:"):
            return line.split(":", 1)[1].strip()
    return None


def site_packages_writable():
    import sysconfig
    return os.access(sysconfig.get_paths()["purelib"], os.W_OK)


IMPORT_NAME = {"pyyaml": "yaml", "pillow": "PIL", "python-docx": "docx", "pillow-heif": "pillow_heif"}


def import_names(req):
    """Module names to import for each package in requirements.txt."""
    names = []
    for line in Path(req).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            pkg = line.split(";")[0].split("[")[0]
            for op in ("==", ">=", "<=", "~=", ">", "<", "!="):
                pkg = pkg.split(op)[0]
            pkg = pkg.strip().lower()
            names.append(IMPORT_NAME.get(pkg, pkg.replace("-", "_")))
    return names



def docker_cli():
    return shutil.which("docker") or next(
        (str(p) for p in [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker" / "Docker" /
                          "resources" / "bin" / "docker.exe"] if p.is_file()), None)


def docker_running(docker):
    code, out = run([docker, "info", "--format", "{{.ServerVersion}}"], timeout=60)
    return code == 0 and out.strip() != ""


def image_present(docker, image=IMAGE):
    code, out = run([docker, "images", "-q", image], timeout=60)
    return code == 0 and out.strip() != ""


def nrel_key_state(path=NREL_ENV):
    """'set', 'placeholder' or 'missing'. Reads only whether values are filled in."""
    if not path.is_file():
        return "missing"
    vals = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip()
    filled = [vals.get(k, "") not in ("", PLACEHOLDER) for k in ("NREL_API_KEY", "NREL_EMAIL")]
    return "set" if all(filled) else "placeholder"


def write_nrel_template(path=NREL_ENV):
    """Create the key file with placeholders. Never overwrites an existing file."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8") as f:
        f.write("# NLR developer key for NSRDB solar. Needed only for actual-year (AMY) weather, which is the\n"
                "# separate weather bundle (energy-audit-weather).\n"
                f"# Use your own free key and your own email: get one at {NLR_KEY_URL}\n"
                "# Never share a key between people, and never paste it into a chat.\n"
                f"NREL_EMAIL={PLACEHOLDER}\nNREL_API_KEY={PLACEHOLDER}\n")
    return True


def plugin_manifest(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if n.endswith(".claude-plugin/plugin.json"))
        return json.loads(z.read(name))


def plugin_version(zip_path):
    return plugin_manifest(zip_path)["version"]


# ---------------------------------------------------------------------------
# the tools copy the runbook uses
# ---------------------------------------------------------------------------

def unpack_tools(zip_path, target=TOOLS_DIR, now=None):
    """Unpack the plugin zip to target. An existing copy of another version is
    renamed aside (kept, never deleted). Same version already there: no change."""
    version = plugin_version(zip_path)
    marker = target / ".claude-plugin" / "plugin.json"
    if marker.is_file() and json.loads(marker.read_text(encoding="utf-8")).get("version") == version:
        return version, None
    staging = target.with_name(target.name + ".unpacking")
    if staging.exists():
        shutil.rmtree(staging)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(staging)
    inner = [p for p in staging.iterdir()]
    root = inner[0] if len(inner) == 1 and inner[0].is_dir() and not (staging / ".claude-plugin").exists() else staging
    kept = None
    if target.exists():
        old = "unknown"
        if marker.is_file():
            old = json.loads(marker.read_text(encoding="utf-8")).get("version", "unknown")
        kept = target.with_name(f"{target.name}.old-{old}-{(now or dt.datetime.now()):%Y%m%d-%H%M%S}")
        try:
            target.rename(kept)
        except OSError as e:
            shutil.rmtree(staging, ignore_errors=True)
            raise SetupError(f"Could not move the earlier tools copy at {target} aside ({e}). Close Claude (the model "
                             "server may be running from its venv) and run install.bat again.") from e
    shutil.move(str(root), str(target))
    if kept and (kept / VENV_NAME).is_dir():
        shutil.move(str(kept / VENV_NAME), str(target / VENV_NAME))   # a venv breaks when its folder is renamed
    if staging.exists():
        shutil.rmtree(staging)
    return version, kept


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------

def find_bundled(pattern, package=PACKAGE):
    hits = sorted((Path(package) / "installers").glob(pattern))
    return hits[-1] if hits else None


def pip_install_command(python, wheels, req):
    """pip run under -I, the way the tools run. Without it pip sees user site-packages (%APPDATA%\\Python\\Python312),
    counts a package there as already installed and skips it, and the tools, which ignore that folder, can't import it."""
    return [str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check", "--no-index",
            "--find-links", str(wheels), "-r", str(req)]


def step_packages(r, python=None, here=None, runner=None):
    step(1, "Python packages")
    python, here, runner = python or sys.executable, here or HERE, runner or run
    req, wheels = here / "requirements.txt", here / "wheels"
    # No --user fallback: the workflow runs "python -I", which ignores user site-packages.
    if not site_packages_writable():
        raise SetupError(f"{python} is an all-users Python this account can't install into. Install the "
                         "bundled Python 3.12 for this user only (leave 'for all users' unchecked), then run "
                         "install.bat again.")
    code, out = runner(pip_install_command(python, wheels, req), timeout=1800)
    if code != 0:
        log(out[-2000:])
        raise SetupError("Could not install the Python packages from the bundled wheels. See the log.")
    mods = import_names(req)
    probe = "import " + ", ".join(mods)
    code, out = runner([str(python), "-I", "-c", probe], timeout=300)
    if code != 0:
        log(out[-2000:])
        if runner([str(python), "-c", probe], timeout=300)[0] == 0:
            # pip just installed into Python itself, so a copy there is broken; the user-site copy only masks it
            raise SetupError("The packages don't import the way the tools run Python (python -I), though a copy in "
                             "your personal Python folder (%APPDATA%\\Python\\Python312) does. The copy in Python "
                             "itself is likely damaged. Send the log.")
        raise SetupError("The packages installed but don't import under 'python -I'. See the log.")
    r.ok("Python packages", f"from {wheels.name}, {len(mods)} import under python -I")


def step_tools(r, zip_path):
    step(2, "Workflow tools copy for the runbook")
    version, kept = unpack_tools(zip_path)
    r.ok(f"energy-audit-modeling {version} tools", str(TOOLS_DIR))
    if kept:
        log(f"      earlier copy kept at {kept}")
    return version


def openstudio_paths_module(zip_path=None):
    """shared/openstudio_paths.py from the tools copy, or from the plugin zip when there is no tools copy yet
    (the administrator run, which never unpacks one)."""
    mod = tools_module(TOOLS_DIR, "openstudio_paths")
    if mod is not None or zip_path is None:
        return mod
    with zipfile.ZipFile(zip_path) as z:
        name = min((n for n in z.namelist() if n.endswith("shared/openstudio_paths.py")), key=len, default=None)
        if name is None:
            raise SetupError(f"{zip_path.name} has no shared/openstudio_paths.py. Re-download the whole folder.")
        with tempfile.TemporaryDirectory(prefix="eam-setup-") as tmp:
            z.extract(name, tmp)
            return tools_module((Path(tmp) / name).parent.parent, "openstudio_paths")   # loaded before tmp goes


def step_openstudio(r, admin, zip_path=None):
    step(3, "OpenStudio Application 1.11")
    openstudio_paths = openstudio_paths_module(zip_path)
    if openstudio_paths is None:
        raise SetupError("The tools copy has no shared/openstudio_paths.py. Re-download the whole folder.")
    app = openstudio_paths.find_app()
    if app:
        r.ok("OpenStudio Application", f"{app.name} at {app.path}")
        return
    inst = find_bundled(APP_INSTALLER)
    if admin and inst:
        log(f"  Starting {inst.name}. Read and accept its license, keep the default folder, then close it.")
        subprocess.run([str(inst)])
        app = openstudio_paths.find_app()
        if app:
            r.ok("OpenStudio Application", f"installed {app.name}")
            return
    r.it("OpenStudio Application 1.11", "not installed; its installer needs admin rights",
         f"runs the bundled {inst.name if inst else 'OpenStudioApplication-1.11 installer'}")


def choose_server_source(package, environ):
    """(kind, where) for the first source that exists, in order: offline (bundled wheels and source archive),
    PyPI plus the bundled archive, PyPI plus EAM_OSMCP_SOURCE. None when there is no source."""
    zip_path = Path(package) / SOURCE_ZIP
    wheels = Path(package) / "setup" / "wheels"
    if zip_path.is_file() and list(wheels.glob("openstudio-3.11.0-*.whl")):
        return "offline", zip_path
    if zip_path.is_file():
        return "pypi+bundled", zip_path
    env_src = environ.get("EAM_OSMCP_SOURCE")
    if env_src and Path(env_src).is_dir():
        return "pypi+env", Path(env_src)
    return None


def server_install_commands(python, wheels, source_dir, offline):
    """The pip commands that fill a fresh venv. Offline builds the source without network, so the build
    tools come from the bundled wheels and build isolation is off."""
    base = [python, "-m", "pip", "install", "--disable-pip-version-check"]
    if offline:
        base += ["--no-index", "--find-links", str(wheels)]
        return [(f"installing {BINDINGS} and build tools", [*base, BINDINGS, *BUILD_TOOLS]),
                ("installing openstudio-mcp", [*base, "--no-build-isolation", str(source_dir)])]
    return [(f"installing {BINDINGS}", [*base, BINDINGS]),
            ("installing openstudio-mcp", [*base, str(source_dir)])]


def step_model_server(r, venv=None, package=PACKAGE, environ=None, runner=None, python=None):
    step(4, "Model server (native)")
    venv = Path(venv) if venv else TOOLS_DIR / VENV_NAME
    environ = os.environ if environ is None else environ
    runner = runner or run
    python = python or sys.executable
    have = installed_server_version(venv, runner)
    if have == SERVER_VERSION:
        r.ok("Model server", f"openstudio-mcp {have} already in {venv}")
        return
    source = choose_server_source(package, environ)
    if source is None:
        raise SetupError(f"No model server source: {SOURCE_ZIP} is missing next to install.bat. Re-download the "
                         f"whole folder, or set EAM_OSMCP_SOURCE to a copy of openstudio-mcp v{SERVER_VERSION}.")
    kind, where = source
    log(f"  Source: {kind} ({where})")

    def go(label, cmd):
        log(f"  {label}: {' '.join(cmd)}")
        code, out = runner(cmd, timeout=1800)
        if code != 0:
            log(out[-2000:])
            raise SetupError(f"Model server setup failed while {label}. See the log.")

    if not venv_python(venv).is_file():
        go("creating the venv", [python, "-m", "venv", str(venv)])
    with tempfile.TemporaryDirectory(dir=CEG) as tmp:
        src_dir = Path(where)
        if src_dir.is_file():
            with zipfile.ZipFile(src_dir) as z:
                z.extractall(tmp)
            src_dir = next(Path(tmp).iterdir())
        else:   # pip builds a source folder in place (build/, *.egg-info), so it gets a temp copy
            src_dir = Path(shutil.copytree(src_dir, Path(tmp) / src_dir.name,
                                           ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__")))
        for label, cmd in server_install_commands(str(venv_python(venv)), Path(package) / "setup" / "wheels",
                                                  src_dir, offline=kind == "offline"):
            go(label, cmd)
    have = installed_server_version(venv, runner)
    if have != SERVER_VERSION:
        raise SetupError(f"openstudio-mcp {SERVER_VERSION} is not in {venv} after the install (found {have}).")
    r.ok("Model server", f"openstudio-mcp {have} in {venv} ({kind})")


def library_marker(folder):
    """The measure-library.json in an installed or unpacked library folder, or None."""
    try:
        return json.loads((Path(folder) / LIBRARY_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def zip_library_marker(zip_path):
    """(top folder, measure-library.json) of a library zip. Raises ValueError when the zip isn't one."""
    with zipfile.ZipFile(zip_path) as z:
        tops = {n.split("/", 1)[0] for n in z.namelist()}
        if len(tops) != 1:
            raise ValueError(f"{Path(zip_path).name} has {len(tops)} top folders, not one")
        top = tops.pop()
        try:
            return top, json.loads(z.read(f"{top}/{LIBRARY_MARKER}"))
        except KeyError as e:
            raise ValueError(f"{Path(zip_path).name} has no {LIBRARY_MARKER}") from e


def overlay_sources(overlay, venv, tools=TOOLS_DIR):
    """Where the vendored server's copy of an overlay folder can be: the venv's installed mcp_server package,
    then the tools copy's vendored source."""
    rel = Path(overlay["source"])
    return [Path(venv) / "Lib" / "site-packages" / "mcp_server" / rel,
            Path(tools) / "vendor" / "openstudio-mcp-src" / "mcp_server" / rel]


def apply_overlay(folder, overlay, sources):
    """Upstream's Dockerfile step for the ComStock fork: delete the listed upstream files of the measure, then copy
    the server's fork over it. Returns the source used. Raises SetupError when no source has the fork."""
    src = next((s for s in sources if (Path(s) / "measure.rb").is_file()), None)
    if src is None:
        raise SetupError(f"the server's {overlay['measure']} fork was not found in " +
                         " or ".join(str(s) for s in sources))
    target = Path(folder) / overlay["measure"]
    for name in overlay.get("remove", []):
        (target / name).unlink(missing_ok=True)
    shutil.copytree(src, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    return src


def long_path(path):
    r"""An absolute path Windows file calls accept beyond 260 characters (\\?\ prefix). Elsewhere: unchanged."""
    p = Path(os.path.abspath(path))
    if os.name != "nt" or str(p).startswith("\\\\?\\"):
        return p
    return Path("\\\\?\\UNC\\" + str(p)[2:]) if str(p).startswith("\\\\") else Path("\\\\?\\" + str(p))


def extract_library(zip_path, top, dest):
    """Unpack the zip's top folder straight into dest (no extra level, so paths stay short). A member outside top,
    or with an absolute or .. part, stops it."""
    dest = long_path(dest)
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            parts = info.filename.replace("\\", "/").split("/")
            if parts[0] != top or ".." in parts or ":" in info.filename:
                raise ValueError(f"{Path(zip_path).name}: unexpected member {info.filename}")
            rel = [p for p in parts[1:] if p]
            if not rel:
                continue
            target = dest.joinpath(*rel)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def install_library(zip_path, root, venv, tools=TOOLS_DIR):
    """Unpack one library zip to root/<its top folder> and apply its overlay (from the venv's server package, else
    the tools copy's vendored source). Returns (folder, marker, done) where done is False when the same tag and
    commit were already there. Unpacks to root/<top>.new first, so a failure never leaves a half-written library
    where the launcher looks."""
    top, marker = zip_library_marker(zip_path)
    final = Path(root) / top
    have = library_marker(final)
    if have and (have.get("tag"), have.get("commit")) == (marker.get("tag"), marker.get("commit")):
        return final, marker, False
    staging = long_path(Path(root) / f"{top}.new")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        extract_library(zip_path, top, staging)
        if marker.get("overlay"):
            apply_overlay(staging, marker["overlay"], overlay_sources(marker["overlay"], venv, tools))
        if final.exists():   # a broken or other-commit copy under the same name: it is rebuilt from the zip
            shutil.rmtree(long_path(final))
        staging.rename(long_path(final))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return final, marker, True


def step_measure_libraries(r, package=None, root=None, venv=None, tools=None):
    """The measure libraries the server's common-measures and ComStock tools need. A library that fails is a to-do
    line, never a stop: the server starts without it, and only those tools are missing."""
    step("4b", "Measure libraries for the model server")
    package, root, tools = package or PACKAGE, root or MEASURES_ROOT, tools or TOOLS_DIR
    venv = Path(venv) if venv else Path(tools) / VENV_NAME
    zips = sorted((Path(package) / LIBRARY_DIR).glob("*.zip"))
    if not zips:
        r.todo("Measure libraries", f"the {LIBRARY_DIR} folder is missing next to install.bat; re-download the whole "
                                    "folder and run install.bat again (the common measures and ComStock tools "
                                    "stay unavailable until then)")
        return
    for z in zips:
        try:
            folder, marker, done = install_library(z, root, venv, tools)
        except (OSError, ValueError, zipfile.BadZipFile, SetupError) as e:
            log(f"      {z.name}: {e}")
            r.todo(f"Measure library {z.stem}", f"could not unpack it ({e}); close Claude and run install.bat again")
            continue
        label = f"{marker.get('name', z.stem)} {marker.get('tag', '')}".strip()
        r.ok(f"Measure library {label}", f"{'unpacked to' if done else 'already in'} {folder}")
    log("      gbXML import (import_gbxml) is not supported yet: its measure library is not installed")


def step_docker_image(r):
    """Optional (--with-docker): the container path, for a user who still wants it. Docker Desktop's own
    subscription terms apply to organizations above its size threshold, so this is never on by default."""
    step("optional", f"Model server image {IMAGE}")
    docker = docker_cli()
    if not docker:
        r.todo("Model server image", "Docker Desktop isn't installed; install it yourself, then run install.bat --with-docker")
        return
    if not docker_running(docker):
        r.todo("Model server image", "start Docker Desktop, wait for it to say it's running, then run install.bat again")
        return
    if image_present(docker):
        r.ok("Model server image", IMAGE)
        return
    log("  Pulling about 5.8 GB from Docker Hub. This can take a while.")
    code = subprocess.run([docker, "pull", IMAGE]).returncode
    if code != 0:
        raise SetupError(f"docker pull {IMAGE} failed. See the window above.")
    r.ok("Model server image", IMAGE)


def optional_steps(args):
    return ["docker image pull"] if args.with_docker else []


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Set up this machine for the energy audit modeling workflow.")
    ap.add_argument("--with-docker", action="store_true",
                    help="also pull the model server container image (needs Docker Desktop, already installed)")
    ap.add_argument("--user", action="store_true",
                    help="do the per-user install even when elevated: for an engineer whose own account always runs "
                         "elevated (UAC off), so install.bat would otherwise install OpenStudio only, every time")
    return ap.parse_args(argv)


def path_python_problem(found):
    """Why the python Claude starts the model server with can't do it, or None. .mcp.json runs bare `python`
    from PATH, not this installer's interpreter; one under WindowsApps is the Microsoft Store alias."""
    if not found:
        return "there is no python on PATH"
    if "windowsapps" in (part.lower() for part in Path(found).parts):
        return f"python on PATH is the Microsoft Store alias ({found})"
    return None


def python312_in_path(path_value):
    """True when a PATH string (as stored, %VARS% unexpanded) holds a Python312 folder or its Scripts folder ahead
    of any WindowsApps folder (the Microsoft Store alias wins when it comes first, and a restart would not help)."""
    for entry in (path_value or "").split(";"):
        parts = [p.lower() for p in entry.replace("\\", "/").strip().strip('"').rstrip("/").split("/") if p]
        if "windowsapps" in parts:
            return False
        if parts and ("python312" == parts[-1] or (len(parts) > 1 and parts[-2:] == ["python312", "scripts"])):
            return True
    return False


def registry_user_path():
    """The user's PATH as stored in the registry (HKCU\\Environment), read only, or "" when it can't be read.
    A window that was open before the Python install still holds the old PATH; the registry has the new one."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, "Path")[0])
    except (ImportError, OSError):
        return ""


# Only reached when the plugin Claude loads is not this installer's copy (for example one installed from GitHub),
# whose .mcp.json still runs a bare "python" from PATH. This installer's copy runs an absolute path, so no restart.
RESTART_CLAUDE = ("Python 3.12 is installed and on your PATH, but programs that were already open (this window, and "
                  "Claude Desktop if it was running) still see the PATH from before, and the energy-audit-modeling "
                  "copy Claude loads starts its model server with the python on PATH. Quit Claude Desktop fully "
                  "(right-click its icon in the system tray, then Quit; closing the window is not enough) and open it "
                  "again. To confirm, run install.bat once more: this line should be gone")


def tools_module(tools, name):
    """shared/<name>.py from the tools copy, or None when that copy doesn't have it."""
    path = Path(tools) / "shared" / f"{name}.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"eam_tools_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def step_self_check(r, tools=TOOLS_DIR, python=None, runner=None, which=None, claude_config=None,
                    just_installed=None, user_path=None, pinned_python=None, docker_entry_note=None):
    """Run the launcher's --check, after two things it can't see: the python Claude starts the server with, and
    a 0.3.x Docker openstudio-mcp entry left in Claude's user config (read only here). A missing project folder
    is expected here (the setting-up-a-project skill picks it), so only the venv and the OpenStudio CLI decide pass or fail.

    pinned_python is the absolute python the installed plugin's .mcp.json runs (verified in claude plugin list).
    Then PATH does not matter and is not checked. Otherwise (no install, or another marketplace's copy with a bare
    "python") the PATH check runs against this process's PATH, which install.bat's window inherited before any
    Python install in this run. When install.bat installed Python just now (EAM_PYTHON_JUST_INSTALLED=1) or the
    user PATH in the registry already holds the Python312 folder, the fix is to restart Claude Desktop.

    docker_entry_note: when set, a 0.3.x Docker entry is logged with this note instead of listed for removal (an
    installed copy older than 0.4.0 still runs it, or this is the administrator run, which never asks about it)."""
    step(8, "Self-check")
    if pinned_python:
        log(f"      Claude starts the model server with {pinned_python} (absolute path, PATH not needed)")
        found, problem = None, None
    else:
        found = (which or shutil.which)("python")
        problem = path_python_problem(found)
    if just_installed is None:
        just_installed = os.environ.get("EAM_PYTHON_JUST_INSTALLED") == "1"
    if pinned_python:
        pass
    elif problem and (just_installed or python312_in_path(registry_user_path() if user_path is None else user_path)):
        log(f"      {problem} in this window; the new PATH is not loaded here yet")
        r.todo("Restart Claude Desktop", RESTART_CLAUDE)
    elif problem:
        r.todo("python on PATH", f"{problem}, and Claude starts the model server with it. Add Python 3.12 to PATH "
                                 "(rerun its installer, Modify, tick 'Add Python to environment variables', or "
                                 "reinstall with PrependPath=1), then restart Claude")
    else:
        log(f"      Claude starts the model server with {found}")
    config = tools_module(tools, "mcp_config")
    warning = config.docker_entry_warning(claude_config) if config else None
    if warning and docker_entry_note:
        log(f"      old Docker model server entry: {docker_entry_note}")
    elif warning:
        r.todo("Old Docker model server entry", f"{warning}, then start a new Claude session")
    launcher = Path(tools) / "server" / "launch_openstudio_mcp.py"
    code, out = (runner or run)([python or sys.executable, str(launcher), "--check"], timeout=300)
    try:
        info = json.loads(out[out.index("{"):])
    except ValueError:
        info = {}
    good = bool(info.get("venv", {}).get("valid")) and bool(info.get("cli", {}).get("found"))
    if not good:
        for p in info.get("problems") or [out.strip()[-300:] or "the launcher check did not run"]:
            log(f"      {p}")
        r.todo("Model server check", f"fix the item above and run install.bat again (check: python {launcher.as_posix()} --check)")
        return
    r.ok("Model server check", "venv and OpenStudio 3.11 CLI found")
    for lib in info.get("measure_libraries") or []:
        log(f"      measure library {lib.get('name')} {lib.get('tag')}: "
            + ("found" if lib.get("found") else f"missing ({lib.get('why')})"))
    for w in info.get("warnings") or []:
        log(f"      warning: {w}")
    log("\n  Next, for each project: open a new session in Claude's Code tab and say")
    log(f'      "{SCHOOL_PHRASE}"')


def step_nrel(r, path=None):
    """The key is optional: only actual-year (AMY) weather needs it. The template is written once; never a to-do."""
    path = Path(path or NREL_ENV)
    step(5, "NLR key (only for actual-year weather)")
    if write_nrel_template(path):
        log(f"  Created {path} with placeholders.")
    if nrel_key_state(path) == "set":
        r.ok("NLR key file", str(path))
        return
    r.maybe("NLR key", f"only needed for actual-year (AMY) weather. Get your own free key at {NLR_KEY_URL}, then put "
                       f"it and your own email in {path} in place of {PLACEHOLDER}. Without it AMY weather uses "
                       "--solar template.")


def unpack_plugin(zip_path, plugin_dir):
    try:
        _, kept = unpack_tools(zip_path, plugin_dir)
    except SetupError as e:
        raise SetupError(f"Could not replace the plugin copy at {plugin_dir}. Quit Claude (it may be loading that "
                         f"copy) and run install.bat again. ({e})") from e
    if kept:
        log(f"      earlier plugin copy kept at {kept}")


def step_claude_code(r, zip_path, python=None, marketplace=MARKETPLACE_DIR, binary="find", runner=None, cwd=None,
                     extras=()):
    """Install the plugin into Claude Code (claude_install.py). Returns claude_install.Result. extras are other
    plugin zips the package holds (photo-review): each is unpacked into the marketplace folder and listed in its
    marketplace.json here; step_photo_review installs it. An extra that can't be unpacked never stops this step:
    its earlier copy (if any) stays listed, and res.extra_problems[name] says what went wrong."""
    step(6, "Plugin in Claude Code")
    python = python or sys.executable
    manifest = plugin_manifest(zip_path)
    version = manifest["version"]
    plugin_dir = claude_install.plugin_folder(marketplace)
    unpack_plugin(zip_path, plugin_dir)
    listed, extra_problems = [], {}
    for z in extras:
        m = plugin_manifest(z)
        folder = claude_install.plugin_folder(marketplace, m["name"])
        try:
            unpack_plugin(z, folder)
        except SetupError as e:
            extra_problems[m["name"]] = str(e)
            log(f"      {m['name']}: {e}")
            earlier = folder / ".claude-plugin" / "plugin.json"
            if earlier.is_file():   # keep the copy Claude Code already has listed, so an update doesn't drop it
                listed.append(json.loads(earlier.read_text(encoding="utf-8")))
            continue
        listed.append(m)
    claude_install.write_marketplace(marketplace, version, manifest.get("description", ""), listed)
    claude_install.pin_python(plugin_dir, python)
    log(f"  Marketplace folder: {marketplace} ({claude_install.MARKETPLACE_NAME})")
    log(f"  Model server runs with: {Path(python).resolve()}")
    log(f"  Claude Code config: {claude_install.config_dir()}")
    if binary == "find":
        binary = claude_install.find_binary()
    if binary:
        log(f"  Claude Code binary ({binary[0]}): {binary[1]}, {binary[2]}")
    res = claude_install.install(marketplace, version, python=python, runner=runner, binary=binary,
                                 cwd=cwd or str(CEG), log=log)
    res.extra_problems = extra_problems
    if res.status in ("installed", "updated", "current"):
        verb = {"installed": "installed", "updated": "updated", "current": "already installed"}[res.status]
        r.ok("Plugin in Claude Code", f"{claude_install.PLUGIN_ID} {version} {verb} (user scope)")
    elif res.status == "old-upload":
        uninstall = " and ".join(_uninstall_line(binary, p) for p in res.old_uploads)
        r.todo("Plugin in Claude Code",
               f"an older energy-audit-modeling is installed from a Customize > Plugins upload ({res.message}). "
               "Nothing was installed, so you don't get two model servers. In Claude Desktop, open "
               "Customize > Plugins, remove energy-audit-modeling, then run install.bat again. If this line comes "
               f"back, remove it with {uninstall} and run install.bat again, or send Mat the log. The old Docker "
               "model server entry stays until then, because the old copy still uses it")
    elif res.status == "duplicate":
        uninstall = " and ".join(_uninstall_line(binary, p) for p in res.others)
        head = (f"energy-audit-modeling is already installed from another marketplace ({res.message}), so this "
                "installer left it and did not add a second copy (two copies would start two model servers). ")
        if res.docker_entry_in_use:
            r.todo("Plugin in Claude Code",
                   head + f"That copy is older than {claude_install.FIRST_NATIVE_VERSION} and still uses the old "
                   f"Docker model server. Update it, or to switch to this one run {uninstall}, then install.bat again")
        else:
            r.todo("Plugin in Claude Code",
                   head + f"Keep using that copy, or to switch to this one run {uninstall}, then install.bat again")
    elif res.paste_applies:
        log(f"      {res.message or 'it did not run'}")
        lines = "\n".join(f"           {line}" for line in res.paste.splitlines())
        if res.status == "no-binary":
            first = ("Claude Code isn't on this computer yet. Open Claude Desktop, sign in, and open its Code tab once "
                     "(the first time, Claude Desktop downloads Claude Code), quit Claude Desktop, then run "
                     "install.bat again. If this line comes back, open a new session in the Code tab and paste these "
                     "two lines, one at a time:\n")
        else:
            first = ("the installer could not install it itself. Open a new session in Claude's Code tab and paste "
                     "these two lines, one at a time:\n")
        r.todo("Plugin in Claude Code", first + lines)
        log("\n  Paste into a Claude Code session, one line at a time:")
        for line in res.paste.splitlines():
            log(f"      {line}")
    else:
        log(f"      {res.message}")
        r.todo("Plugin in Claude Code", res.action or res.message)
    return res


def photo_review_python(out):
    """The Python check_deps.py --json chose, or None when none passed or the output isn't its JSON."""
    data = claude_install.last_json(out)   # printed with indent=1, over many lines
    return data["python"][0] if isinstance(data, dict) and data.get("ok") and data.get("python") else None


def step_photo_review(r, zip_path, res, binary, marketplace=MARKETPLACE_DIR, python=None, runner=None, cwd=None):
    """Install photo-review from the same ceg-local marketplace, then run its dependency check and confirm it passes
    with this Python (the one the runbook runs the tools with), not some other Python it found. res is
    step_claude_code's result: only an installed, updated or current energy-audit-modeling means the marketplace is
    added. Every outcome leaves a line in the report."""
    name, version = plugin_manifest(zip_path)["name"], plugin_version(zip_path)
    item = "Photo review in Claude Code"
    python = python or sys.executable
    log(f"  {name} {version}, from the same marketplace:")
    if res.status == "duplicate":
        r.maybe(item, f"energy-audit-modeling comes from another marketplace here, so {name} was not installed "
                      "either. Install it from that same marketplace")
        return None
    problem = getattr(res, "extra_problems", {}).get(name)
    if problem:
        r.todo(item, f"not installed: {problem}")
        return None
    if res.status not in ("installed", "updated", "current"):
        r.todo(item, f"not installed yet, because the Plugin in Claude Code step didn't finish. Once that line says "
                     f"OK, run install.bat again and {name} installs too")
        return None
    status, detail = claude_install.install_extra(name, version, binary, runner=runner, cwd=cwd or str(CEG),
                                                  log=log)
    plugin_id = f"{name}@{claude_install.MARKETPLACE_NAME}"
    if status == "duplicate":
        r.maybe(item, f"{name} is already installed from another marketplace ({detail}); left as it is")
        return status
    if status == "old-upload":
        r.todo(item, f"an older {name} is installed from a Customize > Plugins upload ({detail}), so this one was "
                     f"not installed. In Claude Desktop, open Customize > Plugins, remove {name}, then run "
                     "install.bat again")
        return status
    if status == "failed":
        log(f"      {detail}")
        r.todo(item, f"{detail}. Run install.bat again; if it fails the same way, send Mat the log")
        return status
    deps = claude_install.plugin_folder(marketplace, name) / "skills" / "image-verifier" / "tools" / "check_deps.py"
    code, out = run([python, "-I", str(deps), "--json"], timeout=120)
    chosen = photo_review_python(out) if code == 0 else None
    verb = {"installed": "installed", "updated": "updated", "current": "already installed"}[status]
    if chosen is None or claude_install._norm(Path(chosen).resolve()) != claude_install._norm(Path(python).resolve()):
        log(out[-1500:])
        why = (f"passed only with another Python ({chosen}), not {python}" if chosen
               else "failed (see the log)")
        r.todo(item, f"{plugin_id} {version} {verb}, but its dependency check {why}. Run install.bat again; if it "
                     "fails the same way, send Mat the log")
        return status
    r.ok(item, f"{plugin_id} {version} {verb} (user scope), dependency check passed")
    return status


def _uninstall_line(binary, entry):
    scope = entry.get("scope") or "user"
    return claude_install.command_line(binary, "plugin", "uninstall", str(entry.get("id")),
                                       *([] if scope == "user" else ["--scope", scope]))


def step_docker_entry(r, claude_config=None, binary=None, reader=None, runner=None, tools=TOOLS_DIR, in_use_by=None):
    """Offer to remove the 0.3.x Docker openstudio-mcp entry (Y/N, default No, dated backup first). Never silent;
    a No leaves it, and the self-check then lists the command to remove it later. in_use_by names installed copies
    older than 0.4.0: they have no model server but that entry, so it is not offered (status "in-use")."""
    step(7, "Old Docker model server entry")
    config = tools_module(tools, "mcp_config")
    if config is None:
        log("      skipped: the tools copy has no shared/mcp_config.py")
        return "absent"
    path = Path(claude_config or config.default_config_path())
    if in_use_by and config.docker_entry_warning(path):
        log(f"      kept: {', '.join(in_use_by)} still uses it. Once that copy is replaced, run install.bat again")
        return "in-use"
    reader = reader or input
    status, detail = claude_install.remove_docker_entry(
        path, binary, lambda p: bool(config.docker_entry_warning(p)), reader=reader, runner=runner, log=log)
    if status == "absent":
        log("      none found")
    elif status == "removed":
        r.ok("Old Docker model server entry", f"removed; backup at {detail}")
    elif status == "declined":
        log("      left as it is")
    elif status == "no-binary":
        log("      no Claude Code binary to remove it with; left as it is")
    else:
        log(f"      removal failed: {detail}")
    return status


def summary(r, admin):
    log("\n" + "=" * 70)
    log(f"Done: {len(r.done)}   Needs IT: {len(r.needs_it)}   For you to do: {len(r.user)}")
    for item, action in r.user:
        log(f"  YOU  {item}: {action}")
    for item, note in r.optional:
        log(f"  OPTIONAL  {item}: {note}")
    text = needs_it_text(r, os.environ.get("USERNAME", "this user"), os.environ.get("COMPUTERNAME", "this PC"))
    if text:
        NEEDS_IT.write_text(text, encoding="utf-8")
        log(f"  IT   {len(r.needs_it)} item(s) need admin rights. Send IT this file: {NEEDS_IT}")
    elif NEEDS_IT.exists():
        NEEDS_IT.rename(NEEDS_IT.with_suffix(f".done-{dt.datetime.now():%Y%m%d-%H%M%S}.txt"))
    log(f"Log: {LOG_PATH}")


def main(argv=None):
    args = parse_args(argv)
    zips = sorted(PACKAGE.glob("energy-audit-modeling-*.zip"))
    if not zips:
        raise SetupError("The plugin zip is missing next to install.bat. Re-download the whole folder.")
    zip_path = zips[-1]
    extras = sorted(PACKAGE.glob("photo-review-*.zip"))[-1:]
    admin = is_admin()
    log(f"\nEnergy audit modeling setup, {'ADMINISTRATOR' if admin else 'normal'} mode, package {zip_path.name}")
    r = Report()
    if admin and not args.user:
        # install.bat handles the elevated run itself; this covers eam_setup.py started elevated by hand. Every
        # other step is per-user and would land in the administrator's profile, not the engineer's.
        step_openstudio(r, admin, zip_path)
        log("\n      Administrator run: OpenStudio only. The engineer now double-clicks install.bat without admin.")
        log("      If your own account always runs elevated (UAC off), run install.bat --user instead.")
        summary(r, admin)
        return 0
    step_packages(r)
    version = step_tools(r, zip_path)
    step_openstudio(r, admin)
    step_model_server(r)
    step_measure_libraries(r)
    if optional_steps(args):
        step_docker_image(r)
    step_nrel(r)
    pinned, docker_note = None, None
    binary = claude_install.find_binary()
    res = step_claude_code(r, zip_path, binary=binary, extras=extras)
    for z in extras:
        step_photo_review(r, z, res, binary, marketplace=MARKETPLACE_DIR)
    older = [str(p.get("id")) for p in res.others
             if claude_install.is_older(p.get("version"), claude_install.FIRST_NATIVE_VERSION)]
    step_docker_entry(r, binary=binary, in_use_by=older)
    pinned = res.server_command if res.pinned_python_active else None
    if older:
        docker_note = "kept for now, because the older plugin copy still uses it"
    step_self_check(r, pinned_python=pinned, docker_entry_note=docker_note)
    summary(r, admin)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SetupError as e:
        log(f"\n  !!  {e}")
        sys.exit(1)
