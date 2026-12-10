"""Register NLR's openstudio-mcp server in Claude's user config and point its
three Docker mounts at one project's folders (a school or any other building).

Only mcpServers["openstudio-mcp"] changes: for an existing entry, only the
values of its -v mounts for /inputs, /runs and /measures. Everything else in
the file is kept. Each write keeps a dated backup, goes through a temp file,
and is read back to confirm. Claude rewrites this file while it runs, so the
change takes effect in the next session.
"""
import datetime as dt
import json
import os
import shutil
import tempfile
from pathlib import Path

SERVER = "openstudio-mcp"
IMAGE = "nrel/openstudio-mcp:v1.3.1"
MOUNTS = (("inputs", "/inputs", ":ro"), ("runs", "/runs", ""), ("measures", "/measures", ""))


class ConfigError(Exception):
    """Nothing was written."""


def default_config_path(environ=None):
    """Claude Code's user config file: inside CLAUDE_CONFIG_DIR when that is set, else ~/.claude.json."""
    environ = os.environ if environ is None else environ
    if environ.get("CLAUDE_CONFIG_DIR"):
        return Path(environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
    return Path.home() / ".claude.json"


def _host(path):
    return Path(path).resolve().as_posix()


def server_entry(school_dir, image=IMAGE):
    args = ["run", "--rm", "-i"]
    for folder, target, mode in MOUNTS:
        args += ["-v", f"{_host(Path(school_dir) / folder)}:{target}{mode}"]
    args += ["-e", "OPENSTUDIO_MCP_MODE=prod", image, "openstudio-mcp"]
    return {"type": "stdio", "command": "docker", "args": args, "env": {}}


def _split_mount(value):
    """('C:/x/inputs', '/inputs') from 'C:/x/inputs:/inputs:ro' (drive colon kept)."""
    for _, target, _mode in MOUNTS:
        marker = ":" + target
        i = value.rfind(marker)
        if i > 0 and value[i + len(marker):] in ("", ":ro", ":rw"):
            return value[:i], target
    return None, None


def mounts(entry):
    """{container target: host path} for the three school mounts in an entry."""
    args, out = entry.get("args", []), {}
    for i, a in enumerate(args[:-1]):
        if a == "-v":
            host, target = _split_mount(args[i + 1])
            if target:
                out[target] = host
    return out


def _read(path):
    """The file's bytes, or None when it doesn't exist."""
    return path.read_bytes() if path.exists() else None


def _load(path, raw=None):
    raw = _read(path) if raw is None else raw
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"can't parse {path} ({e}); nothing was changed") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path} is not a JSON object; nothing was changed")
    return data


def _check_school(school_dir):
    school = Path(school_dir)
    missing = [f for f, _, _ in MOUNTS if not (school / f).is_dir()]
    if missing:
        raise ConfigError(f"{school} has no {', '.join(missing)} folder; make the project folder first (new_school.py for a K-12 audit)")
    return school


def _updated_entry(old, school):
    if not old:
        return server_entry(school)
    entry = json.loads(json.dumps(old))
    args, seen = entry.setdefault("args", []), set()
    for i, a in enumerate(args[:-1]):
        if a == "-v":
            _, target = _split_mount(args[i + 1])
            for folder, t, mode in MOUNTS:
                if target == t:
                    args[i + 1] = f"{_host(school / folder)}:{t}{mode}"
                    seen.add(t)
    if len(seen) != len(MOUNTS):
        raise ConfigError(f"the existing {SERVER} entry doesn't mount all of /inputs, /runs, /measures; "
                          "fix it by hand or remove it and run again")
    return entry


def _backup(path, now):
    stamp = now.strftime("%Y%m%d-%H%M%S")
    for n in range(100):
        b = path.with_name(f"{path.name}.bak-{stamp}" + (f"-{n}" if n else ""))
        if not b.exists():
            shutil.copy2(path, b)
            return b
    raise ConfigError("too many backups this second; nothing was changed")


def _write_atomic(path, data, expected):
    """Replace path with data only if it still holds the bytes that were read
    (expected; None = it didn't exist). This narrows, not closes, the window in
    which a running Claude could rewrite the file; closing Claude rules it out."""
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if _read(path) != expected:
            raise ConfigError(f"{path} changed after it was read (Claude may have rewritten it); nothing was "
                              "changed. Close Claude and run again")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


REMOVE_DOCKER_ENTRY = f"claude mcp remove {SERVER} -s user"


def docker_entry_warning(config_path=None):
    """One line when Claude's user config still registers the 0.3.x Docker openstudio-mcp (set_school.py wrote
    it there), else None. That entry has the same name as the plugin's native server, so both would load.
    Reads only; an unreadable file gives None."""
    path = Path(config_path or default_config_path())
    try:
        entry = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}).get(SERVER)
        command = entry.get("command", "") if isinstance(entry, dict) else ""
    except (OSError, ValueError, AttributeError):
        return None
    if Path(str(command).replace("\\", "/")).name.lower() not in ("docker", "docker.exe"):
        return None
    return (f"the old Docker {SERVER} entry is still in {path} and loads next to the plugin's server; "
            "to remove it, run install.bat again and answer Y (it backs up the file first), or, where the claude "
            f"command is on PATH, run: {REMOVE_DOCKER_ENTRY}")


def native_config_path():
    """~/.config/ceg/eam/school.json, read by server/launch_openstudio_mcp.py."""
    return Path.home() / ".config" / "ceg" / "eam" / "school.json"


def set_school_native(school_dir, config_path=None, dry_run=False, now=None):
    """Write school.json for the bundled (Docker-free) server. Returns {before, after, backup, path}.
    An existing file is copied to a dated backup first; nothing is overwritten silently."""
    path, school = Path(config_path or native_config_path()), _check_school(school_dir)
    after = {"school_dir": _host(school), **{f: _host(school / f) for f, _, _ in MOUNTS}}
    raw = _read(path)
    before = _load(path, raw)
    result = {"before": before, "after": after, "backup": None, "path": str(path)}
    if dry_run:
        return result
    if raw is not None:
        result["backup"] = str(_backup(path, now or dt.datetime.now()))
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, after, raw)
    if _load(path) != after:
        raise ConfigError(f"{path} changed under us; restore {result['backup']} if needed and run again")
    return result


def set_school(config_path, school_dir, dry_run=False, now=None):
    """Point openstudio-mcp at school_dir. Returns {before, after, backup}."""
    path, school = Path(config_path), _check_school(school_dir)
    raw = _read(path)
    data = _load(path, raw)
    servers = data.setdefault("mcpServers", {})
    old = servers.get(SERVER)
    entry = _updated_entry(old, school)
    result = {"before": mounts(old) if old else {}, "after": mounts(entry), "backup": None}
    if dry_run:
        return result
    if path.exists():
        result["backup"] = str(_backup(path, now or dt.datetime.now()))
    servers[SERVER] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, data, raw)
    if mounts(_load(path).get("mcpServers", {}).get(SERVER, {})) != result["after"]:
        raise ConfigError(f"{path} changed under us (Claude may have rewritten it); restore {result['backup']} "
                          "if needed, close Claude, and run again")
    return result
