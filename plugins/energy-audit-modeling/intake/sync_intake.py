"""The build-time copy of the intake package into each tool that ships it.

    python intake/sync_intake.py           copy intake/eam_intake into every target
    python intake/sync_intake.py --check   exit 1 when any copy differs from the source (tests and the build run this)

Intake is written once, in intake/eam_intake. The modeling bundle ships the plugin folder, intake/ included. The
reporting plugin, the weather bundle and the photo-review plugin install on their own, so each carries a copy,
and every copy must match the source byte for byte. Edit the source, never a copy.
"""
import argparse
import shutil
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SOURCE = PLUGIN / "intake" / "eam_intake"
PLUGINS = PLUGIN.parent
TARGETS = (PLUGINS / "energy-audit-report" / "skills" / "ea1-report" / "eam_intake",
           PLUGINS / "energy-audit-weather" / "eam_intake",
           PLUGINS / "photo-review" / "eam_intake")
NOTICE = "COPY-NOTICE.txt"
NOTICE_TEXT = ("This folder is a generated copy of plugins/energy-audit-modeling/intake/eam_intake.\n"
               "Edit the source and run intake/sync_intake.py; a test fails while this copy differs from it.\n")
SKIP = {"__pycache__"}


def files(root):
    """{relative POSIX path: bytes} for every file under root, skipping caches and the notice."""
    out = {}
    for p in sorted(root.rglob("*")):
        r = p.relative_to(root)
        if p.is_file() and not set(r.parts) & SKIP and p.suffix != ".pyc" and r.as_posix() != NOTICE:
            out[r.as_posix()] = p.read_bytes()
    return out


def differences(target, source=SOURCE):
    if not target.is_dir():
        return [f"{target} is missing"]
    src, dst = files(source), files(target)
    out = [f"{target.name}/{n} is missing" for n in sorted(src.keys() - dst.keys())]
    out += [f"{target.name}/{n} is not in the source" for n in sorted(dst.keys() - src.keys())]
    out += [f"{target.name}/{n} differs from the source" for n in sorted(src.keys() & dst.keys()) if src[n] != dst[n]]
    notice = target / NOTICE
    if not notice.is_file() or notice.read_text(encoding="utf-8") != NOTICE_TEXT:
        out.append(f"{target.name}/{NOTICE} is missing or changed")
    return out


def check(targets=TARGETS, source=SOURCE):
    return [f"{_shown(t)}: {d}" for t in targets for d in differences(t, source)]


def _shown(target):
    """A target as the repo names it (<plugin>/...), or as given when it lies outside the repo's plugins folder."""
    try:
        return target.relative_to(PLUGINS).as_posix()
    except ValueError:
        return str(target)


def sync(targets=TARGETS, source=SOURCE):
    for t in targets:
        if t.exists():
            shutil.rmtree(t)
        t.mkdir(parents=True)
        for name, data in files(source).items():
            (t / name).parent.mkdir(parents=True, exist_ok=True)
            (t / name).write_bytes(data)
        (t / NOTICE).write_bytes(NOTICE_TEXT.encode("utf-8"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        problems = check()
        for p in problems:
            print(p)
        return 1 if problems else 0
    sync()
    print("\n".join(f"copied intake to {_shown(t)}" for t in TARGETS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
