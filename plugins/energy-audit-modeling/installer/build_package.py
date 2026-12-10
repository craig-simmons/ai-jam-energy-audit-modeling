"""Assemble the SharePoint install folder for energy-audit-modeling.

Usage:
  python build_package.py --out <new folder> --python-installer <python-3.12.x-amd64.exe>
      --app-installer <OpenStudioApplication-1.11.x installer .exe>
      [--docker-installer <Docker Desktop Installer.exe>] [--no-wheels] [--no-measure-libraries]
      [--library-cache <folder>]
  python build_package.py --dry-run     list what a package would hold; writes nothing

Writes (never into an existing folder):
  install.bat, START-HERE.html
  energy-audit-modeling-<version>.zip    the plugin, files at the zip root, no tests or installer
  photo-review-<version>.zip             the photo-review plugin (same rules, no scripts), which install.bat
                                         puts in the same local marketplace
  openstudio-mcp-src.zip                 the vendored NLR model server source (refuses .git / .claude)
  setup/eam_setup.py, setup/claude_install.py, setup/requirements.txt,
  setup/wheels/                          (pip download for win_amd64 / cp312; holds the
                                         openstudio==3.11.0 wheel and the model server's dependencies)
  measure-libraries/<name>-<tag>.zip    each OpenStudio measure library pinned in server/measure_libraries.json:
                                         the tag archive (SHA-256 checked), only its measures folder without
                                         tests/ folders, plus its license, PROVENANCE.md and measure-library.json,
                                         under one top folder named for the install (eam_setup.py unpacks it)
  installers/  Python and OpenStudio Application, plus Docker Desktop only when --docker-installer is given
  MANIFEST.txt sha256 of every file (so of every zip)

Tests are left out of the plugin zip on purpose: their fixtures hold client data.

The library archives are downloaded from GitHub (--library-cache keeps them between builds). When the OpenStudio
3.11 CLI is on this machine, a gem scan lists the Ruby requires in the kept measures that the CLI's embedded gems
can't load, prints them and writes them into each PROVENANCE.md. No measure is removed.
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
VENDOR = PLUGIN / "vendor" / "openstudio-mcp-src"
PHOTO_REVIEW = PLUGIN.parent / "photo-review"
SKIP_DIRS = {"tests", "installer", "__pycache__", ".pytest_cache"}
PHOTO_REVIEW_SKIP_TOP = {"scripts"}   # its sync script is for maintainers
FORBIDDEN_IN_SOURCE = {".git", ".claude"}
BUILD_TOOLS = ["setuptools>=69", "wheel"]   # offline build of the source archive needs them
INSTALLER_NAMES = {"python": "python-3.12*-amd64.exe", "app": "*OpenStudioApplication-1.11*.exe",
                   "docker": "Docker Desktop Installer*.exe"}
SOURCE_ZIP = "openstudio-mcp-src.zip"
SETUP_FILES = ("eam_setup.py", "claude_install.py", "requirements.txt")   # eam_setup imports claude_install
LIBRARY_PINS = PLUGIN / "server" / "measure_libraries.json"
LIBRARY_DIR = "measure-libraries"
LIBRARY_MARKER = "measure-library.json"   # eam_setup.py and the launcher read the same name
PIN_KEYS = ("name", "repo", "tag", "commit", "archive_url", "archive_sha256", "keep", "license", "install_dir",
            "env_var")


def plugin_version(plugin=PLUGIN):
    return json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]


def tracked_files(folder):
    """The files git tracks under folder, so gitignored scratch (a probe log with personal paths) never ships.
    Without git, or outside a checkout, the build stops instead of falling back to every file on disk."""
    try:
        out = subprocess.run(["git", "-C", str(folder), "ls-files", "-z", "--", "."], capture_output=True,
                             check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise SystemExit(f"git ls-files failed in {folder} ({e}); build the package from a git checkout "
                         "with git on PATH") from e
    names = dict.fromkeys(n for n in out.decode("utf-8").split("\0") if n)   # a conflicted file is listed per stage
    return [p for p in (Path(folder) / n for n in names) if p.is_file()]


def plugin_files(plugin=PLUGIN, lister=tracked_files):
    """Every file that ships in the plugin zip, as (path, name in zip)."""
    for p in sorted(lister(plugin)):
        rel = p.relative_to(plugin)
        if not (set(rel.parts[:-1]) & SKIP_DIRS) and p.suffix != ".pyc":
            yield p, rel.as_posix()


def write_plugin_zip(out_dir, plugin=PLUGIN):
    z = out_dir / f"energy-audit-modeling-{plugin_version(plugin)}.zip"
    with zipfile.ZipFile(z, "x", zipfile.ZIP_DEFLATED) as f:
        for p, name in plugin_files(plugin):
            f.write(p, name)
    return z


def write_photo_review_zip(out_dir, plugin=PHOTO_REVIEW, lister=tracked_files):
    """photo-review as photo-review-<version>.zip: tracked files, files at the zip root, no tests or scripts."""
    if not (plugin / ".claude-plugin" / "plugin.json").is_file():
        raise SystemExit(f"photo-review not found at {plugin}; build from a full checkout of the repo")
    z = Path(out_dir) / f"photo-review-{plugin_version(plugin)}.zip"
    with zipfile.ZipFile(z, "x", zipfile.ZIP_DEFLATED) as f:
        for p, name in plugin_files(plugin, lister):
            if name.split("/")[0] not in PHOTO_REVIEW_SKIP_TOP:
                f.write(p, name)
    return z


def write_source_zip(out_dir, vendor=VENDOR, lister=tracked_files):
    """The vendored server source (tracked files only) as openstudio-mcp-src.zip, under one top folder. A .git
    or .claude folder anywhere in it stops the build."""
    files = [p for p in sorted(lister(vendor)) if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    for p in files:
        bad = FORBIDDEN_IN_SOURCE & set(p.relative_to(vendor).parts)
        if bad:
            raise SystemExit(f"{p} is inside a {sorted(bad)[0]} folder; the source archive must not carry it")
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    z = Path(out_dir) / SOURCE_ZIP
    with zipfile.ZipFile(z, "x", zipfile.ZIP_DEFLATED) as f:
        for p in files:
            f.write(p, f"{vendor.name}/{p.relative_to(vendor).as_posix()}")
    return z


def server_requirements(vendor=VENDOR):
    """What the offline wheels folder must hold: the server's dependencies plus the build tools."""
    deps = tomllib.loads((vendor / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    return [*deps, *BUILD_TOOLS]


# --- measure libraries -------------------------------------------------------

def library_pins(path=LIBRARY_PINS):
    """The pinned measure libraries. A pin missing a key, or with a hash that is not a SHA-256, stops the build."""
    pins = json.loads(Path(path).read_text(encoding="utf-8"))["libraries"]
    for pin in pins:
        missing = [k for k in PIN_KEYS if not pin.get(k)]
        if missing:
            raise SystemExit(f"{Path(path).name}: {pin.get('name', '?')} has no {', '.join(missing)}")
        if not re.fullmatch(r"[0-9a-f]{64}", pin["archive_sha256"]):
            raise SystemExit(f"{Path(path).name}: {pin['name']} archive_sha256 is not a SHA-256")
    return pins


def library_zip_name(pin):
    return f"{pin['name']}-{pin['tag']}.zip"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _download(url, dest):
    with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:   # pinned https URL
        shutil.copyfileobj(r, f)


def fetch_archive(pin, cache_dir, downloader=_download):
    """The pin's tag archive in cache_dir, downloaded when absent. A SHA-256 other than the pin's stops the build;
    the file is renamed .bad so the next build downloads it again."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / f"{pin['name']}-{pin['tag']}.tar.gz"
    if not dest.is_file():
        print(f"downloading {pin['archive_url']} ...")
        part = dest.with_name(dest.name + ".part")
        downloader(pin["archive_url"], part)
        part.replace(dest)
    got = sha256_file(dest)
    if got != pin["archive_sha256"]:
        bad = dest.with_name(dest.name + ".bad")
        bad.unlink(missing_ok=True)
        dest.rename(bad)
        raise SystemExit(f"{pin['name']} {pin['tag']}: archive SHA-256 is {got}, the pin says "
                         f"{pin['archive_sha256']} (kept as {bad}). Check the tag upstream before changing the pin.")
    return dest


def archive_members(tar, pin):
    """([(member, path relative to the keep folder)], license member). Kept: regular files under <top>/<keep>/
    with no tests folder anywhere below it."""
    keep = pin["keep"].strip("/").split("/")
    lic_parts = pin["license"].strip("/").split("/")
    kept, license_member = [], None
    for m in tar.getmembers():
        parts = m.name.split("/")
        if len(parts) < 2 or ".." in parts or not m.isfile():
            continue
        rest = parts[1:]
        if rest == lic_parts:
            license_member = m
        if rest[:len(keep)] != keep or len(rest) == len(keep) or "tests" in rest[len(keep):-1]:
            continue
        kept.append((m, "/".join(rest[len(keep):])))
    if license_member is None:
        raise SystemExit(f"{pin['name']} {pin['tag']}: {pin['license']} is not in the archive")
    if not kept:
        raise SystemExit(f"{pin['name']} {pin['tag']}: nothing under {pin['keep']} in the archive")
    return kept, license_member


REQUIRE = re.compile(r"""^\s*require\s+['"]([^'"#]+)['"]""", re.M)


def scan_requires(texts):
    """{require name: sorted measure folders} for the plain `require 'x'` lines in Ruby sources. texts maps a path
    relative to the measures folder to the file's text. Interpolated and relative requires are left out."""
    found = {}
    for rel, text in texts.items():
        for name in REQUIRE.findall(text):
            if not name.startswith((".", "/")):
                found.setdefault(name, set()).add(rel.split("/")[0])
    return {k: sorted(v) for k, v in sorted(found.items())}


def missing_requires(names, cli, runner=subprocess.run):
    """The names the OpenStudio CLI's embedded Ruby can't `require`, or None when the CLI didn't run."""
    if not names:
        return []
    code = ("%w[" + " ".join(names) + "].each { |r| begin; require r; rescue LoadError, StandardError; "
            "puts 'MISSING ' + r; end }")
    try:
        p = runner([str(cli), "-e", code], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return sorted(line.split(" ", 1)[1].strip() for line in p.stdout.splitlines() if line.startswith("MISSING "))


def find_cli():
    """openstudio.exe of the SDK 3.11 install, or None."""
    sys.path.insert(0, str(PLUGIN / "shared"))
    try:
        import openstudio_paths
    finally:
        sys.path.pop(0)
    inst = next((i for i in openstudio_paths.find_installs() if i.sdk == (3, 11)), None)
    return inst.cli if inst and inst.cli.is_file() else None


def gem_report(requires, missing):
    """Lines for PROVENANCE.md and the build output."""
    if missing is None:
        return ["Gem scan: not run (no OpenStudio 3.11 CLI on the build machine)."]
    if not missing:
        return ["Gem scan: every `require` in these measures loads in the OpenStudio 3.11 CLI."]
    return ["Gem scan: these requires do not load in the OpenStudio 3.11 CLI, so the measures listed with them fail "
            "when run (none was removed):",
            *(f"- `{name}`: {', '.join(requires.get(name, []))}" for name in missing)]


def provenance_text(pin, kept_count, gem_lines):
    return "\n".join([
        f"# {pin['name']} {pin['tag']}", "",
        f"- Upstream: {pin['repo']}",
        f"- Tag `{pin['tag']}`, commit `{pin['commit']}`",
        f"- Archive: {pin['archive_url']}, SHA-256 `{pin['archive_sha256']}`",
        f"- Kept: `{pin['keep']}/` ({kept_count} files) without any `tests/` folders, and the license",
        f"  `{pin['license']}`. Files are unchanged; nothing else from the archive is included.",
        "- Built by energy-audit-modeling `installer/build_package.py` from `server/measure_libraries.json`.", "",
        *gem_lines, ""])


def write_library_zip(out_dir, pin, archive, cli=None, runner=subprocess.run):
    """measure-libraries/<name>-<tag>.zip with everything under <install_dir>/. Returns (zip, gem report lines)."""
    lib_dir = Path(out_dir) / LIBRARY_DIR
    lib_dir.mkdir(parents=True, exist_ok=True)
    top = pin["install_dir"]
    with tarfile.open(archive, "r:gz") as tar:
        kept, lic = archive_members(tar, pin)
        texts = {rel: tar.extractfile(m).read().decode("utf-8", "replace") for m, rel in kept if rel.endswith(".rb")}
        requires = scan_requires(texts)
        gem_lines = gem_report(requires, missing_requires(list(requires), cli, runner) if cli else None)
        z = lib_dir / library_zip_name(pin)
        with zipfile.ZipFile(z, "x", zipfile.ZIP_DEFLATED) as f:
            for m, rel in [*kept, (lic, Path(pin["license"]).name)]:
                info = zipfile.ZipInfo(f"{top}/{rel}", date_time=time.gmtime(max(m.mtime, 315532800))[:6])
                info.compress_type = zipfile.ZIP_DEFLATED
                f.writestr(info, tar.extractfile(m).read())
            f.writestr(f"{top}/PROVENANCE.md", provenance_text(pin, len(kept), gem_lines))
            marker = {k: pin[k] for k in (*PIN_KEYS, "overlay") if k in pin}
            f.writestr(f"{top}/{LIBRARY_MARKER}", json.dumps(marker, indent=2) + "\n")
    return z, gem_lines


def package_listing(docker=False, libraries=True):
    """The names a package holds, for --dry-run. Wheel names are patterns (pip picks the exact files)."""
    names = ["install.bat", "START-HERE.html", f"energy-audit-modeling-{plugin_version()}.zip",
             f"photo-review-{plugin_version(PHOTO_REVIEW)}.zip", SOURCE_ZIP,
             "setup/eam_setup.py", "setup/claude_install.py", "setup/requirements.txt",
             "setup/wheels/openstudio-3.11.0-*.whl",
             "setup/wheels/<server dependencies and build tools>", "installers/python-3.12*-amd64.exe",
             "installers/*OpenStudioApplication-1.11*.exe"]
    if docker:
        names.append("installers/Docker Desktop Installer*.exe")
    if libraries:
        names += [f"{LIBRARY_DIR}/{library_zip_name(p)}" for p in library_pins()]
    return names + ["MANIFEST.txt"]


def crlf_copy(src, dst):
    text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
    dst.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))


def check_installer_name(kind, path):
    import fnmatch
    if not fnmatch.fnmatch(path.name, INSTALLER_NAMES[kind]):
        raise SystemExit(f"--{kind}-installer {path.name} doesn't match {INSTALLER_NAMES[kind]}, "
                         "which install.bat / eam_setup.py look for")


def generated_file_problems(plugin=PLUGIN):
    """The build ships intake's copies and the requirements files only when each matches its one source."""
    sys.path[:0] = [str(plugin / "intake"), str(plugin / "scripts")]
    try:
        import gen_requirements
        import sync_intake
    finally:
        del sys.path[:2]
    out = sync_intake.check()
    out += [f"{p.relative_to(plugin).as_posix()} differs from constraints.toml; run scripts/gen_requirements.py"
            for p, text in gen_requirements.outputs(gen_requirements.load()).items()
            if not p.is_file() or p.read_text(encoding="utf-8") != text]
    return out


def manifest(out_dir):
    lines = []
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.txt":
            lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out_dir).as_posix()}")
    (out_dir / "MANIFEST.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out")
    ap.add_argument("--python-installer")
    ap.add_argument("--app-installer")
    ap.add_argument("--docker-installer", help="optional: only for users who want the container path")
    ap.add_argument("--no-wheels", action="store_true", help="skip pip download (for a quick layout check)")
    ap.add_argument("--no-measure-libraries", action="store_true",
                    help="skip the measure library downloads (for a quick layout check)")
    ap.add_argument("--library-cache", help="folder that keeps the downloaded library archives between builds "
                                            "(default: library-cache next to --out)")
    ap.add_argument("--dry-run", action="store_true", help="list the package contents and write nothing")
    a = ap.parse_args(argv)
    if a.dry_run:
        print("package would hold:")
        for name in package_listing(docker=bool(a.docker_installer), libraries=not a.no_measure_libraries):
            print(f"  {name}")
        print("server wheels to download: " + ", ".join(server_requirements()))
        for pin in ([] if a.no_measure_libraries else library_pins()):
            print(f"measure library: {pin['name']} {pin['tag']} ({pin['commit'][:12]}) from {pin['archive_url']}")
        return 0
    for flag in ("out", "python_installer", "app_installer"):
        if not getattr(a, flag):
            ap.error(f"--{flag.replace('_', '-')} is required")
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists; pick a new folder (nothing is overwritten)")
    if out.resolve().is_relative_to(PLUGIN):
        raise SystemExit(f"{out} is inside the plugin folder {PLUGIN}; the zip would pick up its own output. "
                         "Pick a folder outside it")
    installers = {"python": Path(a.python_installer), "app": Path(a.app_installer)}
    if a.docker_installer:
        installers["docker"] = Path(a.docker_installer)
    for kind, p in installers.items():
        if not p.is_file():
            raise SystemExit(f"--{kind}-installer not found: {p}")
        check_installer_name(kind, p)
    stale = generated_file_problems()
    if stale:
        raise SystemExit("generated files are out of date:\n  " + "\n  ".join(stale))
    cache = Path(a.library_cache) if a.library_cache else out.parent / "library-cache"
    # downloaded and hash-checked before anything is written, so a bad archive leaves no half-built folder
    archives = [] if a.no_measure_libraries else [(pin, fetch_archive(pin, cache)) for pin in library_pins()]
    (out / "setup").mkdir(parents=True)
    (out / "installers").mkdir()
    crlf_copy(HERE / "install.bat", out / "install.bat")
    shutil.copy2(HERE / "START-HERE.html", out / "START-HERE.html")
    for name in SETUP_FILES:
        shutil.copy2(HERE / "setup" / name, out / "setup" / name)
    z = write_plugin_zip(out)
    pr = write_photo_review_zip(out)
    src = write_source_zip(out)
    for p in installers.values():
        shutil.copy2(p, out / "installers" / p.name)
    cli = find_cli() if archives else None
    for pin, archive in archives:
        lib, gem_lines = write_library_zip(out, pin, archive, cli)
        print(f"measure library: {LIBRARY_DIR}/{lib.name}")
        for line in gem_lines:
            print(f"  {line}")
    if not a.no_wheels:
        wheels = out / "setup" / "wheels"
        pip = [sys.executable, "-m", "pip", "download", "--disable-pip-version-check", "--only-binary=:all:",
               "--platform", "win_amd64", "--python-version", "3.12", "--implementation", "cp", "-d", str(wheels)]
        subprocess.run([*pip, "-r", str(HERE / "setup" / "requirements.txt")], check=True)
        subprocess.run([*pip, *server_requirements()], check=True)
    manifest(out)
    print(f"package: {out}\nplugin zip: {z.name}\nphoto review zip: {pr.name}\nsource zip: {src.name}\n"
          "Upload the folder to SharePoint as a zip.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
