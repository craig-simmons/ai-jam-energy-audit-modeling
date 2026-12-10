"""Point the openstudio-mcp model server at one project's folders.

Any project works, not only a school; the script, school.json and EAM_SCHOOL_DIR keep their names.

Usage:
  python -I set_school.py <project folder> [--dry-run] [--school-config <path to school.json>]
  python -I set_school.py <project folder> --docker [--dry-run] [--config <path to .claude.json>]

Default (native, no Docker): writes ~/.config/ceg/eam/school.json with the project folder and its
inputs, runs and measures subfolders. server/launch_openstudio_mcp.py reads it at start. An existing
file is kept as a dated backup (school.json.bak-<stamp>) and the before/after are printed. It also reads
Claude's user config and warns when the 0.3.x Docker openstudio-mcp entry is still there (remove it by running
install.bat again and answering Y); it never changes that file.

--docker: the earlier behaviour. Rewrites only the Docker server's /inputs, /runs and /measures
mounts in Claude's user config (default %USERPROFILE%\\.claude.json), keeps a dated backup, and
registers the server if it isn't there yet.

Start a new Claude session afterwards: the running one keeps the old folders.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "shared"))
import mcp_config  # noqa: E402


def _native(a):
    r = mcp_config.set_school_native(a.school, config_path=a.school_config, dry_run=a.dry_run)
    for key in ("school_dir", "inputs", "runs", "measures"):
        print(f"{key:<10} {r['before'].get(key, '(not set)')}\n{'':<10} -> {r['after'][key]}")
    if a.dry_run:
        print("dry run: nothing written")
    else:
        print(f"wrote:  {r['path']}\nbackup: {r['backup'] or '(no earlier file)'}")
        print("Start a new Claude session so the model server picks up the new folders.")
    warning = mcp_config.docker_entry_warning(a.config)
    if warning:
        print(f"WARNING: {warning}")


def _docker(a):
    r = mcp_config.set_school(a.config, a.school, dry_run=a.dry_run)
    for target in ("/inputs", "/runs", "/measures"):
        print(f"{target:<10} {r['before'].get(target, '(not set)')}\n{'':<10} -> {r['after'][target]}")
    if a.dry_run:
        print("dry run: nothing written")
    else:
        print(f"backup: {r['backup'] or '(no earlier config)'}")
        print("Start a new Claude session so the model server picks up the new folders.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("school", metavar="project_folder", help="the project folder (a school or any other building)")
    p.add_argument("--dry-run", action="store_true", help="show the change, write nothing")
    p.add_argument("--docker", action="store_true", help="rewrite the Docker mounts in ~/.claude.json instead")
    p.add_argument("--config", default=str(mcp_config.default_config_path()),
                   help="with --docker: .claude.json path to rewrite; native mode only reads it for an old Docker entry")
    p.add_argument("--school-config", default=None, help="native mode: school.json path")
    a = p.parse_args(argv)
    try:
        (_docker if a.docker else _native)(a)
    except mcp_config.ConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
