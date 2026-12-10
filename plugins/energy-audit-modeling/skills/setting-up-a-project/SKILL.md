---
name: setting-up-a-project
description: Use this skill when the user wants the model server pointed at one project's working folder - "set up this project", "set up this school", "set up this building", "set up this folder", "switch to another project", "point the model server at this folder", "start a new project". It runs set_school.py for that folder (dry run first, dated backup of the old setting), then checks the server with launch_openstudio_mcp.py --check, and tells the user to start a new session. It does NOT create the project folder (for a K-12 audit, ea1-report runbook step 1, new_school.py) or build a model.
---

# Setting Up a Project

The openstudio-mcp model server works inside one project folder at a time. This skill points it at the user's
project folder. Once per project, and again whenever the user switches projects.

A project can be a school or any other building. The script is still named `set_school.py` and its file is still
`school.json` (other tools and earlier installs rely on those names); both work for any project, not only schools.

`<plugin_root>` is two folders up from this skill's folder (the folder holding `.claude-plugin/`).

## Which Python

Use the `command` of the `openstudio-mcp` server in `<plugin_root>/.mcp.json`: the installer writes the absolute
path of the user's Python 3.12 there. If it is a bare `python`, use `python`. Call it `<python>` below.

**Running a command (any shell).** Claude Code on Windows may run commands in PowerShell or in Git Bash, and the two
read variables differently. So write every command with literal paths, forward slashes (`C:/...`). Never put
`%LOCALAPPDATA%`, `$env:LOCALAPPDATA`, `$VAR`, `~` or `cygpath` in a command, and never `cd` first: every tool runs by
its full path, with `-I`. Quote a path that holds a space; in PowerShell a command that starts with a quoted path
needs `& ` in front. Keep each command on one line: a trailing `\` continues a line only in Git Bash.

## Steps

1. **Get the project folder.** Use the folder the user named. If they said "this project" (or "this school") and
   named none, ask for the full path; do not guess one. It must already hold `inputs`, `runs` and `measures`
   subfolders. If it doesn't, stop and say so: the folder is made first (for a K-12 audit, with `new_school.py`,
   step 1 of the K-12 runbook in the energy-audit-report plugin). Don't create the folders yourself.

2. **Dry run, and show the user the change.**

   ```
   <python> -I <plugin_root>/scripts/set_school.py "<project folder>" --dry-run
   ```

   It prints each setting before and after, and writes nothing.

3. **Write it.**

   ```
   <python> -I <plugin_root>/scripts/set_school.py "<project folder>"
   ```

   It writes `~/.config/ceg/eam/school.json` and keeps the earlier file as a dated backup (`school.json.bak-<stamp>`).
   Report the `wrote:` and `backup:` lines. Exit 2 means nothing was written; show the `ERROR:` line.

   If it prints `WARNING: the old Docker openstudio-mcp entry is still in ...`, pass that on: the user runs
   install.bat again and answers Y (it backs up Claude's config first). A colleague who uses only Claude Desktop
   has no `claude` command in a command window, so lead with install.bat. Don't remove the entry yourself unless
   the user asks.

4. **Check the server.**

   ```
   <python> -I <plugin_root>/server/launch_openstudio_mcp.py --check
   ```

   It prints JSON. Good: `"ok": true`, `venv.valid` true, `cli.found` true, and `school` showing this project's
   folders. Otherwise read the `problems` list to the user: a missing venv or OpenStudio CLI means install.bat (or
   IT, for OpenStudio Application 1.11) still has work to do. Also pass on the `warnings` list, which never fails
   the check: a measure library (common measures, ComStock) that is missing means rerunning install.bat, and one
   line always says gbXML import (`import_gbxml`) is not supported yet.

5. **Tell the user to start a new session.** The model server in this session started with the old project (or
   with none), so it keeps those folders until a new session starts. In the new session they can ask
   "Call get_server_status on openstudio-mcp" to confirm the server answers.

## Don't

- Don't edit `school.json` or Claude's config files by hand.
- Don't use `--docker` unless the user says they run the container version.
