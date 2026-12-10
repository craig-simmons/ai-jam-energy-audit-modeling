# Vendored third-party code

## openstudio-mcp-src/

NLR's OpenStudio MCP server, the model server this plugin runs natively (no Docker).

- Upstream: the `openstudio-mcp` repository of NLR (formerly NREL), https://github.com/NatLabRockies/openstudio-mcp,
  the `nrel/openstudio-mcp` project
- Version: tag `v1.3.1`, commit `c6c2e6213a3e25bb0715fb0ea8eea4ee8759fe60` (2026-11-08). Still pins
  `openstudio==3.11.0`; adds one dependency over v1.2.1, `httpx>=0.27` (the package build reads the dependency list
  from `pyproject.toml`, so its wheel is bundled without a change here).
- License: `openstudio-mcp-src/LICENSE.txt` (OpenStudio(R), Copyright (c) 2008-2026, Alliance for Energy
  Innovation, LLC; BSD-style). It permits redistribution in source and binary form, with or without
  modification, provided the copyright notice, conditions and disclaimer are kept (that file is kept
  verbatim) and the names of the holder, contributors and the US Government are not used to endorse
  derived products. It also requires an unmodified copy to keep the same designation. Every file here is
  byte-for-byte upstream (checked by SHA-256 against a clone of the tag, 240 files); only the set of files is
  reduced.
- Included: `LICENSE.txt`, `README.md`, `pyproject.toml`, `mcp_server/`, and `skills/` (the server's 18
  workflow guides, which upstream keeps under `.claude/skills/`; moved so the plugin holds no `.claude` folder).
  v1.3.1 adds the `file-transfer` and `foundation-modeling` guides. The developer notes in
  `mcp_server/skills/*/` are now named `README.md` upstream (they were `SKILL.md` in v1.2.1); the server does
  not read them.
- `mcp_server/skills/comstock/measures/create_typical_building_from_model/` is upstream's own fork of the ComStock
  measure (its `VENDORED.md` says why: with `hvac_only=True` the upstream measure also replaces infiltration,
  ground constructions and more). It ships as package data. Upstream's Docker image copies it over the ComStock
  library's measure; the installer does the same when it unpacks ComStock (see `server/measure_libraries.json`).
- Dropped: `.git`, `tests/`, `docs/`, `docker/`, `scripts/`, CI and editor config, `uv.lock`, and the
  upstream `CLAUDE.md`, `AGENTS.md`, `DISCLAIMER.md`, `CHANGELOG.md`, `CITATION.cff` and `.mcp.json.example`.
- Use: `server/launch_openstudio_mcp.py --install` (and the installer) pip-install this folder into the
  server venv; the launcher points `SKILLS_DIR` at `skills/`.
- Windows: `server/osmcp_run.py` replaces `mcp_server.sandbox.wrap_cmd` at startup to drop the `--bundle` flags.
  `tests/server/test_vendored_wrap_cmd.py` fails if an upstream file starts importing `wrap_cmd` by name, which
  that patch would not reach. It also gives child processes NUL as stdin (`detach_stdin`): upstream starts the
  CLI without a stdin argument, and on Windows a CLI that inherits the MCP stdio pipe hangs.

Do not edit these files. A change to upstream code goes in the launcher (`server/`), or in a patch file
with its own explanation.

## Measure libraries (not vendored here)

The common-measures and ComStock tools need two OpenStudio measure libraries. They are too large for the repo
(about 38 MB and 48 MB), so `server/measure_libraries.json` pins them by tag, commit and archive SHA-256, and the
package build downloads them: openstudio-common-measures-gem `v0.13.0` (BSD-style `LICENSE.md`; 0.13.0 is the
release for OpenStudio 3.11) and ComStock `2025-3` (BSD-3 `LICENSE.txt`). gbxml-to-openstudio is left out: its
repository has no license file, so `import_gbxml` is not supported.
