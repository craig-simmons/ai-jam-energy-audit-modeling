"""Find OpenStudio 3.11+ on this machine, and its bundled EnergyPlus.

This plugin depends on OpenStudio Application 1.11 / SDK 3.11 or newer (Mat,
2026-10-21). 3.10 installs are ignored here, never removed: the separate
openstudio-modeling plugin keeps whatever it was set up with.

Search order for EnergyPlus: an explicit path, then OPENSTUDIO_ENERGYPLUS, then
the newest supported install under the usual roots.
"""
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

MIN_SDK = (3, 11)
APP_TO_SDK_OFFSET = 2          # App 1.11 ships SDK 3.11, App 1.12 ships SDK 3.12, ...
_NAME = re.compile(r"^(openstudio|openstudioapplication)-(\d+)\.(\d+)\.(\d+)", re.I)


@dataclass(frozen=True)
class Install:
    path: Path
    is_app: bool
    version: tuple   # the folder's own version (App or SDK)
    sdk: tuple       # (major, minor) of the bundled SDK

    @property
    def name(self):
        return self.path.name

    @property
    def energyplus(self):
        return self.path / "EnergyPlus" / "energyplus.exe"

    @property
    def cli(self):
        return self.path / "bin" / "openstudio.exe"


def default_roots():
    roots = [Path("C:/")]
    for var in ("ProgramFiles", "LOCALAPPDATA"):
        if os.environ.get(var):
            roots.append(Path(os.environ[var]))
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    return roots


def _parse(path):
    m = _NAME.match(path.name)
    if not m:
        return None
    is_app = m.group(1).lower() == "openstudioapplication"
    version = (int(m.group(2)), int(m.group(3)), int(m.group(4)))
    sdk = (version[0] + APP_TO_SDK_OFFSET, version[1]) if is_app else version[:2]
    return Install(path, is_app, version, sdk)


def find_installs(roots=None):
    """Supported installs (SDK >= 3.11) with EnergyPlus, newest SDK first, App before SDK."""
    found = []
    for root in (default_roots() if roots is None else roots):
        try:
            entries = list(Path(root).iterdir())
        except OSError:
            continue
        for p in entries:
            inst = _parse(p) if p.is_dir() else None
            if inst and inst.sdk >= MIN_SDK and inst.energyplus.is_file():
                found.append(inst)
    return sorted(found, key=lambda i: (i.sdk, i.is_app, i.version), reverse=True)


def find_app(roots=None):
    """The newest OpenStudio Application 1.11+, or None."""
    return next((i for i in find_installs(roots) if i.is_app), None)


def find_energyplus(explicit=None, roots=None):
    """Path to energyplus.exe, or None. An explicit path that doesn't exist is None,
    never a silent fallback to another install."""
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    env = os.environ.get("OPENSTUDIO_ENERGYPLUS")
    if env:
        p = Path(env)
        return p if p.is_file() else None
    installs = find_installs(roots)
    return installs[0].energyplus if installs else None


def idf_version(banner):
    """'25.2' from 'EnergyPlus, Version 25.2.0-...', for an IDF Version object."""
    m = re.search(r"Version\s+(\d+)\.(\d+)", banner or "")
    return f"{m.group(1)}.{m.group(2)}" if m else None


def energyplus_idf_version(exe):
    out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60)
    return idf_version(out.stdout + out.stderr)
