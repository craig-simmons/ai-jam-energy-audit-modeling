"""Install the plugin into the user's Claude Code, through Claude Code's own commands.

Claude Desktop's Customize > Plugins upload does not reach Claude Code (the Code tab or the CLI), so the installer
does it: it builds a local marketplace folder, finds a Claude Code binary, and runs

  claude plugin marketplace add <folder>        (or marketplace update when it is already added)
  claude plugin install energy-audit-modeling@ceg-local --scope user   (or plugin update when installed)
  claude plugin list --json                     (to verify)

Claude Code keeps its plugin records inside its config folder (CLAUDE_CONFIG_DIR when set, else ~/.claude). Those
files are internal: this module never writes them, only the claude commands do. The child processes inherit this
process's environment, so CLAUDE_CONFIG_DIR is respected as it is.

A local directory marketplace loads the plugin in place from the folder, so the copy here is the installed copy.
Its .mcp.json gets the absolute path of this Python, so Claude starts the model server without relying on PATH
(no restart after a fresh Python install). The repo's .mcp.json keeps the bare "python".

When no binary is found, or a list, add or install command fails, the user gets the exact lines to paste into a
Claude Code session; other failures get their own action. Commands the user is told to run carry the full quoted
path of the binary found, since Claude Desktop's bundled claude.exe is not on PATH.

The same marketplace also carries photo-review when the package holds its zip; install_extra() installs it the same
way (photo-review@ceg-local, user scope) once the marketplace is added, and leaves a copy from another marketplace
alone.

When energy-audit-modeling is already installed from another marketplace, nothing is installed (a second copy
would register a second openstudio-mcp server). An older copy uploaded through Claude Desktop's Customize > Plugins
(marketplace local-desktop-app-uploads, which does register in Claude Code's config) is an upgrade case: the user is
told to remove it there and rerun. A copy older than 0.4.0 has no model server of its own (it used the 0.3.x Docker
entry), so that entry is kept while such a copy is installed.

Standard library only.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

MARKETPLACE_NAME = "ceg-local"
PLUGIN_NAME = "energy-audit-modeling"
PLUGIN_ID = f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"
SERVER = "openstudio-mcp"
OWNER = "CEG AI Team"
UPLOADS_MARKETPLACE = "local-desktop-app-uploads"   # Claude Desktop's Customize > Plugins uploads
FIRST_NATIVE_VERSION = "0.4.0"                       # first version with its own model server (no Docker entry)


# ---------------------------------------------------------------------------
# where things are
# ---------------------------------------------------------------------------

def config_dir(environ=None, home=None):
    """Claude Code's config folder: CLAUDE_CONFIG_DIR when set, else ~/.claude."""
    environ = os.environ if environ is None else environ
    if environ.get("CLAUDE_CONFIG_DIR"):
        return Path(environ["CLAUDE_CONFIG_DIR"])
    return Path(home or Path.home()) / ".claude"


def _version_key(name):
    parts = name.split(".")
    if not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def desktop_binaries(appdata):
    """claude.exe files Claude Desktop bundles (<appdata>/Claude/claude-code/<version>/<hash>/claude.exe), highest
    version first; within a version, the newest file first. Folders that are not a dotted version are skipped."""
    root = Path(appdata) / "Claude" / "claude-code"
    if not root.is_dir():
        return []
    found = []
    for vdir in root.iterdir():
        key = _version_key(vdir.name)
        if key is None or not vdir.is_dir():
            continue
        for exe in vdir.glob("*/claude.exe"):
            if exe.is_file():
                found.append((key, exe.stat().st_mtime, exe))
    return [exe for _, _, exe in sorted(found, key=lambda t: (t[0], t[1]), reverse=True)]


def binary_candidates(environ=None, which=None, home=None):
    """(source, path) in the order they are tried: Claude Desktop's bundled binary (highest version), `claude` on
    PATH, the native installer's ~/.local/bin/claude.exe, npm's %APPDATA%/npm/claude.cmd. Duplicates dropped."""
    environ = os.environ if environ is None else environ
    which = which or shutil.which
    home = Path(home or Path.home())
    appdata = environ.get("APPDATA") or str(home / "AppData" / "Roaming")
    out = [("Claude Desktop", p) for p in desktop_binaries(appdata)]
    on_path = which("claude")
    if on_path:
        out.append(("PATH", Path(on_path)))
    out.append(("native installer", home / ".local" / "bin" / "claude.exe"))
    out.append(("npm", Path(appdata) / "npm" / "claude.cmd"))
    seen, result = set(), []
    for source, p in out:
        key = str(p).lower()
        if key not in seen and Path(p).is_file():
            seen.add(key)
            result.append((source, Path(p)))
    return result


def find_binary(environ=None, which=None, home=None, runner=None):
    """(source, path, version text) of the first candidate whose --version answers, or None."""
    runner = runner or run
    for source, p in binary_candidates(environ, which, home):
        code, out = runner([str(p), "--version"], timeout=60)
        if code == 0 and out.strip():
            return source, p, out.strip().splitlines()[0]
    return None


def run(cmd, timeout=300, cwd=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL, cwd=cwd)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)


def last_json(out):
    """The JSON claude printed: the whole output when it parses (plugin list --json is pretty-printed over many
    lines), else the last line that parses on its own (the --json result line after other text), else None."""
    text = (out or "").strip()
    starts = [i for i in (text.find("["), text.find("{")) if i >= 0]
    for chunk in (text, text[min(starts):] if starts else None):   # whole, then from the first bracket on
        if chunk:
            try:
                return json.loads(chunk)
            except ValueError:
                pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith(("{", "[")):
            try:
                return json.loads(line)
            except ValueError:
                pass
    return None


# ---------------------------------------------------------------------------
# the marketplace folder
# ---------------------------------------------------------------------------

def marketplace_json(version, description, extras=()):
    """extras: other plugins the package carries (photo-review), each a dict with name, version, description."""
    plugins = [{"name": PLUGIN_NAME, "source": f"./plugins/{PLUGIN_NAME}", "version": version,
                "description": description}]
    plugins += [{"name": e["name"], "source": f"./plugins/{e['name']}", "version": e["version"],
                 "description": e.get("description", "")} for e in extras]
    return {"name": MARKETPLACE_NAME,
            "owner": {"name": OWNER},
            "description": "CEG plugins installed from the SharePoint package by install.bat.",
            "plugins": plugins}


def write_marketplace(folder, version, description, extras=()):
    """Write <folder>/.claude-plugin/marketplace.json. Returns its path."""
    p = Path(folder) / ".claude-plugin" / "marketplace.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(marketplace_json(version, description, extras), indent=2) + "\n", encoding="utf-8")
    return p


def plugin_folder(marketplace, name=PLUGIN_NAME):
    return Path(marketplace) / "plugins" / name


def pin_python(plugin_dir, python):
    """Write the absolute python into the installed copy's .mcp.json (openstudio-mcp's command only). Returns the
    path written. Every other key is kept."""
    p = Path(plugin_dir) / ".mcp.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    entry = data.get("mcpServers", {}).get(SERVER)
    if not isinstance(entry, dict):
        raise ValueError(f"{p} has no {SERVER} server entry")
    entry["command"] = str(Path(python).resolve())
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# what Claude Code has now
# ---------------------------------------------------------------------------

def installed_copies(plugins, name=PLUGIN_NAME):
    """Entries of `claude plugin list --json` that are this plugin (energy-audit-modeling unless named), from any
    marketplace."""
    return [p for p in plugins or [] if isinstance(p, dict) and str(p.get("id", "")).split("@")[0] == name]


def other_copies(plugins):
    return [p for p in installed_copies(plugins) if p.get("id") != PLUGIN_ID]


def version_tuple(text):
    """'0.3.0' -> (0, 3, 0); None when it doesn't start with a dotted number."""
    m = re.match(r"\s*(\d+(?:\.\d+)*)", str(text or ""))
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def is_older(version, than):
    """True when version is below than. An unreadable version counts as older (the cautious reading)."""
    a, b = version_tuple(version), version_tuple(than)
    if a is None or b is None:
        return True
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) < b + (0,) * (width - len(b))


def marketplace_of(entry):
    return str(entry.get("id", "")).partition("@")[2]


def quoted(path):
    """A path as a user types it in a command window: always in double quotes."""
    return f'"{path}"'


def command_line(binary, *args):
    """The full command the user runs, with the binary's quoted path (Claude Desktop's claude.exe is not on PATH)."""
    exe = quoted(binary[1]) if binary else "claude"
    return " ".join([exe, *args])


def paste_text(marketplace):
    """What the user pastes into a Claude Code session when the installer can't run claude itself. A folder with a
    space is quoted; one without is left bare (the form the other lines were written for)."""
    folder = str(Path(marketplace))
    return (f"/plugin marketplace add {quoted(folder) if ' ' in folder else folder}\n"
            f"/plugin install {PLUGIN_ID}")


# ---------------------------------------------------------------------------
# the install
# ---------------------------------------------------------------------------

class Result:
    """What happened. status: installed | updated | current | duplicate | old-upload | no-binary | failed.

    old-upload: an older copy from a Customize > Plugins upload is installed; the user removes it there and reruns.
    paste_applies: the /plugin paste lines can help (no binary, or a list, add or install command failed).
    docker_entry_in_use: another installed copy predates 0.4.0, so it still runs the 0.3.x Docker server entry."""

    def __init__(self):
        self.status = None
        self.binary = None          # (source, path, version)
        self.message = ""
        self.paste = None
        self.paste_applies = False
        self.action = ""            # the to-do for a failure the paste lines can't fix (what happened and what to do)
        self.entry = None           # this plugin's line in plugin list --json
        self.others = []            # other marketplaces' copies
        self.old_uploads = []       # the others that are older Customize > Plugins uploads
        self.server_command = None

    @property
    def docker_entry_in_use(self):
        return any(is_older(p.get("version"), FIRST_NATIVE_VERSION) for p in self.others)

    @property
    def pinned_python_active(self):
        return self.status in ("installed", "updated", "current") and bool(self.server_command)


def install(marketplace, version, python=None, runner=None, binary=None, cwd=None, log=print):
    """Add the marketplace and install (or update) the plugin at user scope, then verify. marketplace holds the
    plugin already unpacked under plugins/energy-audit-modeling with its .mcp.json pinned. binary is the result of
    find_binary(); None means none was found. cwd is where the claude commands run (not a project folder, so a
    project-scope install elsewhere can't confuse the list)."""
    runner = runner or run
    res = Result()
    res.paste = paste_text(marketplace)
    if binary is None:
        res.status, res.message = "no-binary", "no Claude Code binary found"
        res.paste_applies = True
        return res
    res.binary = binary
    exe = str(binary[1])

    def claude(*args, timeout=300):
        code, out = runner([exe, *args], timeout=timeout, cwd=cwd) if cwd else runner([exe, *args], timeout=timeout)
        log(f"      claude {' '.join(args)} -> exit {code}")
        return code, out

    def fail(what, out, paste=True):
        res.status = "failed"
        res.message = f"{what} failed: {(out or '').strip()[-400:]}"
        res.paste_applies = paste
        if not paste:
            res.action = f"{res.message}. Run install.bat again; if it fails the same way, send Mat the log"
        return res

    code, out = claude("plugin", "list", "--json")
    plugins = last_json(out) if code == 0 else None
    if not isinstance(plugins, list):
        return fail("claude plugin list --json", out)
    res.others = other_copies(plugins)
    if res.others:
        res.old_uploads = [p for p in res.others
                           if marketplace_of(p) == UPLOADS_MARKETPLACE and is_older(p.get("version"), version)]
        res.status = "old-upload" if res.old_uploads else "duplicate"
        res.message = ", ".join(f"{p.get('id')} {p.get('version', '')}".strip() for p in res.others)
        return res
    mine = next((p for p in installed_copies(plugins) if p.get("id") == PLUGIN_ID), None)

    code, out = claude("plugin", "marketplace", "list", "--json")
    markets = last_json(out) if code == 0 else None
    if not isinstance(markets, list):
        return fail("claude plugin marketplace list --json", out)
    known = next((m for m in markets if isinstance(m, dict) and m.get("name") == MARKETPLACE_NAME), None)
    if known and _norm(known.get("path") or known.get("installLocation")) != _norm(marketplace):
        elsewhere = known.get("path") or known.get("installLocation")
        res.status = "failed"
        res.message = (f"a marketplace named {MARKETPLACE_NAME} already points at {elsewhere}, not {marketplace}; "
                       "left as it is")
        res.action = (f"another marketplace named {MARKETPLACE_NAME} is already added, from {elsewhere}, so nothing "
                      "was installed. If you don't "
                      "need it, remove it with "
                      f"{command_line(binary, 'plugin', 'marketplace', 'remove', MARKETPLACE_NAME)} "
                      "(that also uninstalls its plugins), then run install.bat again. Otherwise send Mat the log")
        return res
    if known:
        code, out = claude("plugin", "marketplace", "update", MARKETPLACE_NAME, "--json")
        if code != 0:
            return fail(f"claude plugin marketplace update {MARKETPLACE_NAME}", out, paste=False)
    else:
        code, out = claude("plugin", "marketplace", "add", str(marketplace), "--json")
        if code != 0:
            return fail("claude plugin marketplace add", out)

    if mine is None:
        code, out = claude("plugin", "install", PLUGIN_ID, "--scope", "user", "--json")
        if code != 0:
            return fail(f"claude plugin install {PLUGIN_ID}", out)
        res.status = "installed"
    elif mine.get("version") != version:
        code, out = claude("plugin", "update", PLUGIN_ID, "--scope", mine.get("scope") or "user", "--json")
        if code != 0:
            return fail(f"claude plugin update {PLUGIN_ID}", out, paste=False)
        res.status = "updated"
    else:
        res.status = "current"

    code, out = claude("plugin", "list", "--json")
    plugins = last_json(out) if code == 0 else None
    entry = next((p for p in installed_copies(plugins if isinstance(plugins, list) else [])
                  if p.get("id") == PLUGIN_ID), None)
    if entry is None:
        return fail(f"verifying {PLUGIN_ID} in claude plugin list", out, paste=False)
    res.entry = entry
    res.server_command = ((entry.get("mcpServers") or {}).get(SERVER) or {}).get("command")
    problems = []
    rerun = "quit Claude Desktop and run install.bat again"
    if entry.get("version") != version:
        problems.append(f"claude plugin list shows version {entry.get('version')}, expected {version} ({rerun})")
    if entry.get("enabled") is False:
        enable = command_line(binary, "plugin", "enable", PLUGIN_ID)
        problems.append(f"it is disabled (turn it on with: {enable}, then start a new Code session)")
    if python and res.server_command and _norm(res.server_command) != _norm(Path(python).resolve()):
        problems.append(f"its {SERVER} command is {res.server_command}, expected {Path(python).resolve()} ({rerun})")
        res.server_command = None
    if problems:
        res.status, res.message = "failed", "; ".join(problems)
        res.action = f"installed, but {res.message}. If this line comes back, send Mat the log"
    return res


def install_extra(name, version, binary, runner=None, cwd=None, log=print):
    """Install (or update) another plugin the ceg-local marketplace carries, after install() has added or updated
    the marketplace. Every path that ends with our copy in place, "current" included, checks that claude plugin list
    shows it at this version and enabled. Returns (status, detail):
      installed | updated | current   detail is empty
      old-upload                      an older copy from a Customize > Plugins upload is installed; nothing done
                                      (the user removes it there and reruns); detail names it
      duplicate                       a copy from another marketplace is installed; detail names it; nothing done
      failed                          detail says what failed and what to do"""
    runner = runner or run
    exe = str(binary[1])
    plugin_id = f"{name}@{MARKETPLACE_NAME}"

    def claude(*args):
        code, out = runner([exe, *args], timeout=300, cwd=cwd) if cwd else runner([exe, *args], timeout=300)
        log(f"      claude {' '.join(args)} -> exit {code}")
        return code, out

    code, out = claude("plugin", "list", "--json")
    plugins = last_json(out) if code == 0 else None
    if not isinstance(plugins, list):
        return "failed", f"claude plugin list --json failed: {(out or '').strip()[-300:]}"
    copies = installed_copies(plugins, name)
    others = [p for p in copies if p.get("id") != plugin_id]
    if others:
        named = ", ".join(f"{p.get('id')} {p.get('version', '')}".strip() for p in others)
        uploads = [p for p in others
                   if marketplace_of(p) == UPLOADS_MARKETPLACE and is_older(p.get("version"), version)]
        return ("old-upload" if uploads else "duplicate"), named
    entry = next((p for p in copies if p.get("id") == plugin_id), None)
    if entry is None or entry.get("version") != version:
        verb, status = ("install", "installed") if entry is None else ("update", "updated")
        scope = "user" if entry is None else entry.get("scope") or "user"
        code, out = claude("plugin", verb, plugin_id, "--scope", scope, "--json")
        if code != 0:
            return "failed", f"claude plugin {verb} {plugin_id} failed: {(out or '').strip()[-300:]}"
        code, out = claude("plugin", "list", "--json")
        plugins = last_json(out) if code == 0 else None
        entry = next((p for p in installed_copies(plugins if isinstance(plugins, list) else [], name)
                      if p.get("id") == plugin_id), None)
        if entry is None:
            return "failed", f"{plugin_id} does not show in claude plugin list after the {verb}"
    else:
        status = "current"
    if entry.get("version") != version:
        return "failed", f"claude plugin list shows {plugin_id} {entry.get('version')}, expected {version}"
    if entry.get("enabled") is False:
        return "failed", f"{plugin_id} is disabled (turn it on with: "                          f"{command_line(binary, 'plugin', 'enable', plugin_id)}, then start a new Code session)"
    return status, ""


def _norm(p):
    return os.path.normcase(os.path.normpath(str(p))) if p else ""


# ---------------------------------------------------------------------------
# the 0.3.x Docker server entry (asked, backed up, removed through claude)
# ---------------------------------------------------------------------------

def ask_yes_no(question, reader=input):
    """True only for an explicit yes. No answer, an empty line or end of input is No."""
    try:
        answer = reader(f"{question} [y/N] ")
    except (EOFError, KeyboardInterrupt, OSError):
        return False
    return (answer or "").strip().lower() in ("y", "yes")


def backup_file(path, now=None):
    """Copy path to <name>.bak-eam-<stamp> next to it and return the copy (never overwrites one)."""
    path = Path(path)
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    for n in range(100):
        b = path.with_name(f"{path.name}.bak-eam-{stamp}" + (f"-{n}" if n else ""))
        if not b.exists():
            shutil.copy2(path, b)
            return b
    raise OSError(f"too many backups of {path} this second")


def remove_docker_entry(config_path, binary, still_there, reader=input, runner=None, now=None, log=print):
    """Offer to remove the 0.3.x Docker openstudio-mcp entry. still_there(config_path) says whether it is there
    (mcp_config.docker_entry_warning). Returns (status, detail):
      absent    nothing to do
      declined  the user said no (or gave no answer); nothing changed
      no-binary no claude to run; nothing changed
      removed   backed up, then removed with `claude mcp remove openstudio-mcp -s user`; detail is the backup
      failed    the command failed or the entry is still there; detail says what, the backup is kept
    The file itself is never written here; only the claude command changes it."""
    runner = runner or run
    if not still_there(config_path):
        return "absent", ""
    log(f"  The old 0.3.x Docker {SERVER} server is still registered in {config_path}.")
    log("  It has the same name as the plugin's own server, so both would start.")
    if not ask_yes_no(f"  Remove it now? A dated backup of {Path(config_path).name} is written first.", reader):
        return "declined", ""
    if binary is None:
        return "no-binary", ""
    backup = backup_file(config_path, now)
    log(f"      backup: {backup}")
    code, out = runner([str(binary[1]), "mcp", "remove", SERVER, "-s", "user"], timeout=120)
    if code != 0 or still_there(config_path):
        return "failed", f"{(out or '').strip()[-300:]} (backup kept at {backup})"
    return "removed", str(backup)


def strip_version_suffix(text):
    """'2.1.308 (Claude Code)' -> '2.1.308'."""
    m = re.match(r"\s*([\d.]+)", text or "")
    return m.group(1) if m else (text or "").strip()
