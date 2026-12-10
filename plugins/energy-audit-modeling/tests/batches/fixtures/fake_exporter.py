"""Stand-in for export_model_results.py in the batch-runner tests.

Same command line as the real exporter. Writes fixture model-results-a.json
to --out with a "stub" record of what it was called with. Exit 2 and nothing
written when the run has no eplusout.end, when --out exists, or when the run
folder name contains FAKE_EXPORT_FAIL.
"""
import argparse
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--fuel-map", required=True)
    ap.add_argument("--report-floor-area-sf", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--bills")
    args = ap.parse_args(argv)
    run_dir, out = pathlib.Path(args.run_dir), pathlib.Path(args.out)
    fail = os.environ.get("FAKE_EXPORT_FAIL")
    if fail and fail in run_dir.name:
        print(f"error: told to fail on {run_dir.name}", file=sys.stderr)
        return 2
    if not (run_dir / "run" / "eplusout.end").is_file():
        print(f"error: no eplusout.end under {run_dir}", file=sys.stderr)
        return 2
    if out.exists():
        print(f"error: refusing to overwrite {out}", file=sys.stderr)
        return 2
    doc = json.loads((HERE / "model-results-a.json").read_text(encoding="utf-8"))
    doc["stub"] = {"run_dir": str(run_dir), "bills": args.bills, "fuel_map": args.fuel_map,
                   "report_floor_area_sf": args.report_floor_area_sf}
    out.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    print(f"wrote {out}")
    print("gates FAILED: topology_zone_count")
    return 1


if __name__ == "__main__":
    sys.exit(main())
