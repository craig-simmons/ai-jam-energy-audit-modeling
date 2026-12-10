"""Run a batch of OpenStudio simulations in parallel, export each, write a summary.

Usage:
  python run_batch.py <manifest.json> [--dry-run] [--parallel N] [--exporter <path>] [--python <exe>]

Manifest (school_dir is the project folder, written <project> below; paths relative
to it or absolute; school_dir relative to the manifest's own folder):

  {"school_dir": "...", "openstudio_exe": "C:/openstudio-3.11.0/bin/openstudio.exe",
   "parallel": 24, "notes": "...",
   "export": {"fuel_map": "analysis/fuel-map.json", "bills": "analysis/bills-g14.csv",
              "report_floor_area_sf": 100000},
   "runs": [{"name": "v30-E4-led", "seed_osm": "runs/models/base.osm",
             "epw": "inputs/weather/AMY_2024....epw", "bills": true, "notes": "...",
             "steps": [{"measure_dir": "measures/local/custom/scale_internal_loads",
                        "arguments": {"lighting_multiplier": 0.8}}]}]}

Per run it writes <project>/runs/cli/<name>/workflow.osw, launches
`openstudio run -w workflow.osw` there (cli.log, exit_code.txt, run/...), then exports
to <project>/analysis/exports/<name>/model-results.json (export.log beside it).
The batch writes <project>/runs/cli/<manifest stem>_summary.csv and
<manifest stem>.log. `--bills` goes to the exporter only when the run says
bills: true and its weather is actual-year (Guideline 14 is graded on actual
weather only): the basis signed in the EPW's provenance record, or, when it has
no record, an EPW name starting with AMY.

Exit 0: every run exported (gate failures show in the summary's gates_failed).
1: a run did not export. 2: bad manifest (including an openstudio_exe that is not there),
or a run folder, export, summary or batch log already exists (nothing is launched). It
never overwrites anything. If launching fails or is interrupted, every running child's
process tree is killed (openstudio.exe and the energyplus.exe it started) before the error goes on.

`openstudio_exe` may be a list of command tokens so a wrapper can stand in for
the CLI; the tests use a Python stub that way.
"""
import argparse
import csv
import datetime
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

_HERE = pathlib.Path(__file__).resolve().parent
_PLUGIN = _HERE.parents[2]
DEFAULT_EXPORTER = _PLUGIN / "skills" / "exporting-model-results" / "scripts" / "export_model_results.py"

KBTU_PER_KWH = 3.412
SPARE_PROCESSORS = 4
POLL_S = 0.25
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Windows device names: a folder called CON, or con.txt, cannot be made or opened as a folder.
RESERVED_NAMES = ({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)}
                  | {f"LPT{i}" for i in range(1, 10)})
SUMMARY_COLUMNS = ["run", "gates_failed", "idle_zones", "elec_kwh", "fuels_native", "elec_nmbe_pct",
                   "elec_cvrmse_pct", "g14_status", "occ_unmet_heat_h", "occ_unmet_cool_h",
                   "pumps_kwh", "fans_kwh"]


class BatchError(ValueError):
    """Bad input or a conflict: exit 2, nothing launched."""


class BatchLog:
    """Timestamped lines to stdout and, when given a path, appended to that file."""

    def __init__(self, path=None):
        self.path = pathlib.Path(path) if path else None

    def say(self, msg):
        line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
        print(line, flush=True)
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------

def _resolve(value, base, label):
    if not isinstance(value, str) or not value.strip():
        raise BatchError(f"{label} is required and must be a path")
    p = pathlib.Path(value)
    return (p if p.is_absolute() else base / p).resolve()


def _existing(value, base, label, kind):
    p = _resolve(value, base, label)
    ok = p.is_dir() if kind == "folder" else p.is_file()
    if not ok:
        raise BatchError(f"{label} does not exist ({kind}): {p}")
    return p


def _parse_run(r, i, school):
    if not isinstance(r, dict):
        raise BatchError(f"runs[{i}] must be an object")
    name = r.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise BatchError(f"runs[{i}].name must be letters, digits, dot, dash or underscore: {name!r}")
    if name.endswith((".", " ")):
        raise BatchError(f"runs[{i}].name must not end in a dot or a space (Windows drops it): {name!r}")
    if name.split(".")[0].upper() in RESERVED_NAMES:
        raise BatchError(f"runs[{i}].name is a reserved Windows device name: {name!r}")
    steps = r.get("steps") or []
    if not isinstance(steps, list):
        raise BatchError(f"runs[{i}].steps must be a list")
    out_steps = []
    for j, s in enumerate(steps):
        if not isinstance(s, dict):
            raise BatchError(f"runs[{i}].steps[{j}] must be an object")
        md = _existing(s.get("measure_dir"), school, f"runs[{i}].steps[{j}].measure_dir", "folder")
        args = s.get("arguments") or {}
        if not isinstance(args, dict):
            raise BatchError(f"runs[{i}].steps[{j}].arguments must be an object")
        out_steps.append({"measure_dir": md, "arguments": args})
    return {
        "name": name,
        "seed_osm": _existing(r.get("seed_osm"), school, f"runs[{i}].seed_osm", "file"),
        "epw": _existing(r.get("epw"), school, f"runs[{i}].epw", "file"),
        "steps": out_steps,
        "bills": bool(r.get("bills", False)),
        "notes": str(r.get("notes") or ""),
    }


def load_manifest(path):
    """Read and validate the manifest; every path comes back absolute."""
    mp = pathlib.Path(path).resolve()
    try:
        doc = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BatchError(f"cannot read manifest {mp}: {e}") from None
    if not isinstance(doc, dict):
        raise BatchError("manifest must be a JSON object")
    school = _existing(doc.get("school_dir"), mp.parent, "school_dir", "folder")

    exe = doc.get("openstudio_exe")
    exe = [exe] if isinstance(exe, str) else exe
    if not isinstance(exe, list) or not exe or not all(isinstance(t, str) and t for t in exe):
        raise BatchError("openstudio_exe must be a path or a list of command tokens")
    if not pathlib.Path(exe[0]).is_file() and not shutil.which(exe[0]):
        raise BatchError(f"openstudio_exe not found (no such file, not on PATH): {exe[0]}")

    export = doc.get("export")
    if not isinstance(export, dict):
        raise BatchError("export must be an object with fuel_map and report_floor_area_sf")
    for key in ("fuel_map", "report_floor_area_sf"):
        if key not in export:
            raise BatchError(f"export.{key} is required")
    sf = export["report_floor_area_sf"]
    if isinstance(sf, bool) or not isinstance(sf, (int, float)) or not sf > 0:
        raise BatchError("export.report_floor_area_sf must be a positive number")
    export_out = {
        "fuel_map": _existing(export["fuel_map"], school, "export.fuel_map", "file"),
        "bills": _existing(export["bills"], school, "export.bills", "file") if export.get("bills") else None,
        "report_floor_area_sf": sf,
    }

    runs = doc.get("runs")
    if not isinstance(runs, list) or not runs:
        raise BatchError("runs must be a non-empty list")
    out_runs, seen = [], set()
    for i, r in enumerate(runs):
        run = _parse_run(r, i, school)
        # Windows folders ignore case, so r0 and R0 would share one run folder.
        if run["name"].lower() in seen:
            raise BatchError(f"duplicate run name (case ignored): {run['name']}")
        seen.add(run["name"].lower())
        if run["bills"] and export_out["bills"] is None:
            raise BatchError(f"runs[{i}] asks for bills but export.bills is not set")
        out_runs.append(run)

    parallel = doc.get("parallel")
    if parallel is None:
        parallel = max(1, (os.cpu_count() or 1) - SPARE_PROCESSORS)
    elif isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1:
        raise BatchError("parallel must be a positive integer")

    exporter = _existing(doc["exporter"], school, "exporter", "file") if doc.get("exporter") else None
    return {"manifest_path": mp, "school_dir": school, "openstudio_exe": exe, "export": export_out,
            "runs": out_runs, "parallel": parallel, "notes": str(doc.get("notes") or ""),
            "exporter": exporter}


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def graded_weather(epw):
    """(graded on actual-year weather, why). The signed provenance record decides (a spliced file is
    typical); with no record, or one not signed yet, the AMY file-name prefix does, and the exporter
    marks that grade provisional until the pick is signed."""
    intake = str(_PLUGIN / "intake")
    if intake not in sys.path:
        sys.path.insert(0, intake)
    from eam_intake import weather as wx
    basis, _signed, note = wx.signed_basis(epw)
    if basis in (None, "unknown"):
        amy = epw.name.upper().startswith("AMY")
        return amy, (f"{note}; the file name {'starts' if amy else 'does not start'} with AMY"
                     + ("; provisional until the pick is signed" if basis else ""))
    return basis == "actual", f"graded as {basis}: {note}"


def plan_runs(m):
    """One plan per run: folders, OSW path, export path, and whether bills apply."""
    cli = m["school_dir"] / "runs" / "cli"
    exports = m["school_dir"] / "analysis" / "exports"
    plans = []
    for r in m["runs"]:
        run_dir = cli / r["name"]
        graded, why = graded_weather(r["epw"]) if r["bills"] else (False, "")
        plans.append({**r, "run_dir": run_dir, "osw_path": run_dir / "workflow.osw",
                      "export_dir": exports / r["name"],
                      "out_path": exports / r["name"] / "model-results.json",
                      "bills": r["bills"] and graded, "bills_why": why})
    return plans


def build_osw(plan):
    osw = {"seed_file": plan["seed_osm"].as_posix(), "weather_file": plan["epw"].as_posix()}
    measure_paths = []
    for s in plan["steps"]:
        parent = s["measure_dir"].parent.as_posix()
        if parent not in measure_paths:
            measure_paths.append(parent)
    if measure_paths:
        osw["measure_paths"] = measure_paths
    osw["steps"] = [{"measure_dir_name": s["measure_dir"].name, "arguments": s["arguments"]}
                    for s in plan["steps"]]
    return osw


def batch_paths(m):
    stem = m["manifest_path"].stem
    cli = m["school_dir"] / "runs" / "cli"
    return cli / f"{stem}_summary.csv", cli / f"{stem}.log"


def conflicts(plans, summary_path, log_path):
    """Everything that already exists and would be written. Non-empty means refuse."""
    found = []
    for p in plans:
        for path in (p["run_dir"], p["out_path"]):
            if path.exists():
                found.append(path)
    for path in (summary_path, log_path):
        if path.exists():
            found.append(path)
    return found


def describe(m, plans):
    summary_path, log_path = batch_paths(m)
    lines = [f"{len(plans)} runs, parallel {m['parallel']}, openstudio: {' '.join(m['openstudio_exe'])}",
             f"school_dir: {m['school_dir']}",
             f"summary: {summary_path}",
             f"log: {log_path}"]
    if m["notes"]:
        lines.append(f"notes: {m['notes']}")
    for p in plans:
        lines.append(f"- {p['name']}: seed {p['seed_osm']}")
        lines.append(f"    epw {p['epw'].name}, bills: {'yes' if p['bills'] else 'no'}"
                     + (f" ({p['bills_why']})" if p["bills_why"] else ""))
        lines.append(f"    run_dir {p['run_dir']}")
        lines.append(f"    export {p['out_path']}")
        for s in p["steps"]:
            lines.append(f"    step {s['measure_dir'].name} {json.dumps(s['arguments'])}")
        if p["notes"]:
            lines.append(f"    notes: {p['notes']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# launch
# ---------------------------------------------------------------------------

def _start(plan, cmd, log):
    plan["run_dir"].mkdir(parents=True, exist_ok=False)
    plan["osw_path"].write_text(json.dumps(build_osw(plan), indent=2) + "\n", encoding="utf-8")
    fh = (plan["run_dir"] / "cli.log").open("w", encoding="utf-8")
    try:
        proc = subprocess.Popen(cmd + ["run", "-w", "workflow.osw"], cwd=str(plan["run_dir"]),
                                stdout=fh, stderr=subprocess.STDOUT)
    except BaseException:
        fh.close()
        raise
    proc.job = _job_for(proc)
    log.say(f"launched {plan['name']} ({plan['seed_osm'].name}, {plan['epw'].name}, "
            f"{len(plan['steps'])} step(s))")
    return proc, fh


def _finish(plan, proc, code, fh, log):
    _close_job(proc)
    fh.close()
    (plan["run_dir"] / "exit_code.txt").write_text(f"{code}\n", encoding="utf-8")
    end = plan["run_dir"] / "run" / "eplusout.end"
    end_text = (end.read_text(encoding="utf-8", errors="replace").strip() if end.is_file()
                else "NO eplusout.end")
    log.say(f"{plan['name']} exit={code} {end_text}")


def launch_runs(plans, exe, parallel, log):
    """Run every plan, at most `parallel` at once. Returns {name: exit code}."""
    cmd = [exe] if isinstance(exe, str) else list(exe)
    pending, running, exits = list(plans), [], {}
    try:
        while pending or running:
            while pending and len(running) < parallel:
                plan = pending.pop(0)
                running.append((plan, *_start(plan, cmd, log)))
            still = []
            for plan, proc, fh in running:
                code = proc.poll()
                if code is None:
                    still.append((plan, proc, fh))
                    continue
                _finish(plan, proc, code, fh, log)
                exits[plan["name"]] = code
            running = still
            if running:
                time.sleep(POLL_S)
    except BaseException:
        # A failed launch or Ctrl+C: no child outlives the batch, no log handle stays open.
        _stop_all(running, log)
        raise
    return exits


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


PROCESS_SET_QUOTA, PROCESS_TERMINATE = 0x0100, 0x0001


def _job_for(proc):
    """Windows: put a just-launched run in its own job object, so every process it starts (energyplus.exe)
    joins the job and one call stops them all. None elsewhere, or if the job cannot be made; then the
    stop falls back to taskkill."""
    if sys.platform != "win32":
        return None
    k = _kernel32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    h = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, proc.pid)
    ok = bool(h) and k.AssignProcessToJobObject(job, h)
    if h:
        k.CloseHandle(h)
    if not ok:
        k.CloseHandle(job)
        return None
    return job


def _close_job(proc):
    job = getattr(proc, "job", None)
    if job:
        _kernel32().CloseHandle(job)
        proc.job = None


def _kill_tree(proc):
    """Stop a CLI run and everything it started. On Windows openstudio.exe runs energyplus.exe as its own
    process, and terminate() stops only the parent, so the whole tree goes: the run's job object at once,
    or taskkill /T /F when there is no job (it takes a second or two per tree, and misses a process the
    tree starts while it walks it)."""
    if getattr(proc, "job", None):
        _kernel32().TerminateJobObject(proc.job, 1)
    elif sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.terminate()


def _stop_all(running, log):
    for _, proc, _ in running:
        if proc.poll() is None:
            _kill_tree(proc)
    for plan, proc, fh in running:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        _close_job(proc)
        fh.close()
    if running:
        log.say(f"stopped: terminated {len(running)} running: {', '.join(r[0]['name'] for r in running)}")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def export_runs(plans, m, log, exporter=None, python_exe=None):
    """Export every run with the plugin's exporter. Returns {name: exit code}."""
    exporter = pathlib.Path(exporter or m.get("exporter") or DEFAULT_EXPORTER)
    py = python_exe or sys.executable
    exits = {}
    for p in plans:
        p["export_dir"].mkdir(parents=True, exist_ok=True)
        args = [py, "-I", str(exporter), str(p["run_dir"]),
                "--fuel-map", str(m["export"]["fuel_map"]),
                "--report-floor-area-sf", str(m["export"]["report_floor_area_sf"]),
                "--out", str(p["out_path"])]
        if p["bills"]:
            args += ["--bills", str(m["export"]["bills"])]
        with (p["export_dir"] / "export.log").open("a", encoding="utf-8") as fh:
            code = subprocess.run(args, stdout=fh, stderr=subprocess.STDOUT).returncode
        exits[p["name"]] = code
        log.say(f"{p['name']} export exit={code}")
    return exits


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

def _end_use_kwh(doc, end_use):
    kbtu = sum(r.get("kbtu") or 0 for r in doc.get("annual_end_uses", [])
               if r.get("end_use") == end_use and r.get("eplus_fuel") == "Electricity")
    return round(kbtu / KBTU_PER_KWH)


def _fuels_native(fuels):
    """Every fuel but electricity as "<fuel> <rounded native quantity> <unit>", joined with ";", in export order.
    The name and unit come from the fuel map (a propane proxy reads "Propane ... gal", real gas "Natural Gas ...
    therms"). A fuel with no native quantity is left out; "" when none has one (not a measured zero)."""
    parts = [f"{f.get('fuel') or f.get('eplus_fuel')} {round(f['annual_native'])} {f.get('native_unit', '')}".strip()
             for f in fuels if f.get("eplus_fuel") != "Electricity" and f.get("annual_native") is not None]
    return ";".join(parts)


def summary_row(name, out_path):
    if not pathlib.Path(out_path).is_file():
        return {"run": name, "gates_failed": "NO EXPORT", **{c: "" for c in SUMMARY_COLUMNS[2:]}}
    doc = json.loads(pathlib.Path(out_path).read_text(encoding="utf-8"))
    failed = ";".join(g["name"] for g in doc.get("gates", []) if g.get("status") == "fail") or "none"
    idle = doc.get("topology_idle_zones")      # absent from exports made before the field
    idle_zones = (";".join(z["zone"] for z in idle.get("zones", [])) or "none") if idle else ""
    fuel_list = doc.get("fuels", [])
    fuels = {f["eplus_fuel"]: f for f in fuel_list}
    cal = doc.get("calibration") or {}
    elec = next((f for f in cal.get("fuels", []) if f.get("fuel") == "Electricity"), {})
    facility = (doc.get("unmet_hours") or {}).get("facility", {})
    return {
        "run": name,
        "gates_failed": failed,
        "idle_zones": idle_zones,
        "elec_kwh": round(fuels.get("Electricity", {}).get("annual_native", 0)),
        "fuels_native": _fuels_native(fuel_list),
        "elec_nmbe_pct": elec.get("nmbe_pct", ""),
        "elec_cvrmse_pct": elec.get("cvrmse_pct", ""),
        "g14_status": cal.get("status", ""),
        "occ_unmet_heat_h": facility.get("occupied_heating_h", ""),
        "occ_unmet_cool_h": facility.get("occupied_cooling_h", ""),
        "pumps_kwh": _end_use_kwh(doc, "Pumps"),
        "fans_kwh": _end_use_kwh(doc, "Fans"),
    }


def summary_rows(plans):
    return [summary_row(p["name"], p["out_path"]) for p in plans]


def format_summary(rows):
    return "\n".join([",".join(SUMMARY_COLUMNS)]
                     + [",".join(str(r[c]) for c in SUMMARY_COLUMNS) for r in rows])


def write_summary(path, rows):
    path = pathlib.Path(path)
    if path.exists():
        raise BatchError(f"summary exists, refusing to overwrite: {path}")
    with path.open("x", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Run, export and summarize a batch of OpenStudio runs.")
    ap.add_argument("manifest")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    ap.add_argument("--parallel", type=int, help="override the manifest's parallel count")
    ap.add_argument("--exporter", help="exporter script to use instead of the plugin's")
    ap.add_argument("--python", help="Python used for the exporter (default: this one)")
    args = ap.parse_args(argv)
    try:
        m = load_manifest(args.manifest)
    except BatchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.parallel is not None:
        if args.parallel < 1:
            print(f"error: --parallel must be a positive integer: {args.parallel}", file=sys.stderr)
            return 2
        m["parallel"] = args.parallel
    plans = plan_runs(m)
    summary_path, log_path = batch_paths(m)

    found = conflicts(plans, summary_path, log_path)
    for path in found:
        print(f"error: already exists, refusing to run: {path}", file=sys.stderr)
    if found:
        return 2
    if args.dry_run:
        print("DRY RUN, nothing written")
        print(describe(m, plans))
        return 0

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = BatchLog(log_path)
    log.say(f"batch start, {len(plans)} runs, parallel {m['parallel']}, manifest {m['manifest_path']}")
    if m["notes"]:
        log.say(f"notes: {m['notes']}")
    for p in plans:
        if p["notes"]:
            log.say(f"{p['name']}: {p['notes']}")
    launch_runs(plans, m["openstudio_exe"], m["parallel"], log)
    log.say("simulations done")
    export_runs(plans, m, log, exporter=args.exporter, python_exe=args.python)
    rows = summary_rows(plans)
    write_summary(summary_path, rows)
    print(format_summary(rows))
    log.say(f"summary written {summary_path}")
    missing = [p["name"] for p in plans if not p["out_path"].is_file()]
    log.say("batch end, " + (f"NOT exported: {', '.join(missing)}" if missing else "every run exported"))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
