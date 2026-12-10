# energy-audit-modeling: local copy for the AI Jam

This is an experimental copy of the company `energy-audit-modeling` plugin, version `0.6.1-jam`, for the Energy
Modeling team to change during the AI Jam in the Claude Code app (the desktop app's **Code** tab). Everyone gets their
own copy and changes it however they like. It's fine to end the day with several different versions.

The zip is a ready-made local plugin marketplace, so there are no folders to create and no files to write. You
extract it, ask Claude to install it, and start working.

## Before you start

- **OpenStudio 1.11 and the model server.** If the company energy-audit-modeling plugin already works for you, you're
  set. If not, ask your lead. The installer (`plugins\energy-audit-modeling\installer\install.bat`) needs IT for the
  OpenStudio part.
- **Python 3.12.** The model server starts with the `python` on your PATH, which needs to be 3.12. Setup step 2
  checks this.

## Setup (about 5 minutes)

**1. Extract the zip to `C:\AI-Jam\`.** Don't use OneDrive or Downloads: OneDrive syncing gets in the way of edits, and
model runs fail when paths get long. In Windows, right-click the zip, choose **Extract All**, and change the
destination to `C:\AI-Jam` (the default adds an extra folder level). You should end up with:

```
C:\AI-Jam\energy-audit-modeling-jam\
  .claude-plugin\marketplace.json      the local marketplace ("ai-jam-local")
  plugins\energy-audit-modeling\       the plugin: this is what you edit
  JAM-SETUP.md                         this guide
```

**Or get it from GitHub.** The same files are in the public repository
[craig-simmons/ai-jam-energy-audit-modeling](https://github.com/craig-simmons/ai-jam-energy-audit-modeling). You can
clone it to the same place instead of using the zip:

```powershell
git clone https://github.com/craig-simmons/ai-jam-energy-audit-modeling.git C:\AI-Jam\energy-audit-modeling-jam
```

Everything else in this guide is the same. With a clone you can also commit your changes and pull other people's
changes, but you don't have to.

**2. Ask Claude to install it.** Open a new session in the Code tab and paste:

> Install my AI Jam copy of the energy-audit-modeling plugin. Use the Claude Code command line: `claude` on PATH, or
> else the newest `claude.exe` under `%APPDATA%\Claude\claude-code\`. Run, in order:
> 1. `plugin disable energy-audit-modeling@ceg-plugins` (fine if it says it isn't installed)
> 2. `plugin marketplace add C:\AI-Jam\energy-audit-modeling-jam`
> 3. `plugin install energy-audit-modeling@ai-jam-local`
>
> Then check that `python --version` is 3.12 and run
> `python C:\AI-Jam\energy-audit-modeling-jam\plugins\energy-audit-modeling\server\launch_openstudio_mcp.py --check`,
> and tell me what it reports.

Claude will ask permission before it runs the commands. Step 1 turns off the company copy. Both copies have the same
name and the same tools, so only one can be on at a time.

**3. Open a new Code session.** A plugin loads when a session starts. To confirm it's yours, ask:
"Which version of energy-audit-modeling is loaded, and is openstudio-mcp connected?" It should say `0.6.1-jam`.

**4. Point it at your project.** Say:

> Set up this project: C:\path\to\your\project

Keep the project folder path under about 100 characters. Then open another new session.

## Making changes

Edit the files under `C:\AI-Jam\energy-audit-modeling-jam\plugins\energy-audit-modeling\`, or ask Claude to. That
includes skills (`skills\<name>\SKILL.md` and their scripts), the model server launcher (`server\`), the intake code
(`intake\`) and so on. To add a skill, copy an existing skill folder under `skills\` and rename it.

**The app runs an installed copy, not your folder.** Your edits take effect only after a reinstall. When you're
ready to try a change, paste this into a session:

> Reinstall my AI Jam plugin: raise the version in
> `C:\AI-Jam\energy-audit-modeling-jam\plugins\energy-audit-modeling\.claude-plugin\plugin.json` by one step
> (0.6.1-jam → 0.6.1-jam.2 → 0.6.1-jam.3 …), then run `claude plugin marketplace update ai-jam-local` and
> `claude plugin update energy-audit-modeling@ai-jam-local` (`claude` on PATH, or else the newest `claude.exe`
> under `%APPDATA%\Claude\claude-code\`).

Then open a new Code session. Raising the version is what tells the app there's something new to install.

**Trying something risky?** Copy the whole `energy-audit-modeling-jam` folder (for example to
`C:\AI-Jam\energy-audit-modeling-jam-v2`) and change `"name"` at the top of its `.claude-plugin\marketplace.json`
(for example to `ai-jam-local-v2`). Install it the same way as setup step 2, using the new folder and name, and
disable the other copy first, because only one can be on at a time.

**Sharing your version:** zip your `energy-audit-modeling-jam` folder and post it wherever the team shares files.

## When you're done

Paste into a session:

> Switch me back to the company energy-audit-modeling plugin: run `claude plugin uninstall energy-audit-modeling@ai-jam-local`
> and `claude plugin enable energy-audit-modeling@ceg-plugins`.

Then open a new session. Your folder stays in `C:\AI-Jam\`, so you can delete it or keep it for later.

## Doing it by hand

The same steps from PowerShell, if `claude` is on your PATH:

```powershell
claude plugin disable energy-audit-modeling@ceg-plugins
```

```powershell
claude plugin marketplace add C:\AI-Jam\energy-audit-modeling-jam
```

```powershell
claude plugin install energy-audit-modeling@ai-jam-local
```

After edits (once you've raised the version in `plugin.json`):

```powershell
claude plugin marketplace update ai-jam-local
```

```powershell
claude plugin update energy-audit-modeling@ai-jam-local
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| The model tools are missing | Open a new session. If they're still missing, ask Claude to run the `--check` command from setup step 2. A Python other than 3.12 is the usual cause: set a user environment variable `EAM_PYTHON` to your Python 3.12 path and restart the app. |
| Tools show up twice, or it behaves like the company version | The company copy is still on. Ask Claude to run `claude plugin disable energy-audit-modeling@ceg-plugins`, then open a new session. |
| Your edit didn't take effect | Run the reinstall prompt (including the version bump), then open a new session. |
| Update says "already up to date" | The version in `plugin.json` wasn't raised. Raise it and run the update again. |
| A model run fails with "No such file or directory" | The project path is too long. Move the project to a shorter path. |

## What's different from the company copy

- Version `0.6.1-jam`, so you can tell which copy is running.
- The `building-geometry` skill is removed. The company copy has only compiled files for it, with no `SKILL.md` and
  no source code, so it couldn't load or be edited.
- Compiled Python cache files (`__pycache__`) are removed.
- The README's test command is fixed for the plugin folder: `python -m pytest tests -q`.
