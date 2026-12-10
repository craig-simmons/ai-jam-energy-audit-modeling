"""Stand-in for `openstudio.exe run -w workflow.osw` in the batch-runner tests.

Reads workflow.osw from the current folder, writes run/eplusout.end the way
EnergyPlus does, and records start/finish stamps so a test can measure how
many ran at once. Env: FAKE_OS_SLEEP (seconds, default 0.2), FAKE_OS_EXIT
(exit code, default 0; nonzero also leaves eplusout.end out), FAKE_OS_GRANDCHILD
(a folder: start a child process the way openstudio.exe starts energyplus.exe; it
writes <folder>/<pid>.started at once and <folder>/<pid>.survived after 3 s).
"""
import json
import os
import pathlib
import subprocess
import sys
import time

GRANDCHILD = ("import pathlib, sys, time, os\n"
              "d = pathlib.Path(sys.argv[1]); pid = os.getpid()\n"
              "(d / f'{pid}.started').write_text('x')\n"
              "time.sleep(3)\n"
              "(d / f'{pid}.survived').write_text('x')\n")


def main(argv):
    if argv[:2] != ["run", "-w"] or len(argv) != 3:
        print(f"fake openstudio: unexpected argv {argv}", file=sys.stderr)
        return 9
    osw = json.loads(pathlib.Path(argv[2]).read_text(encoding="utf-8"))
    for key in ("seed_file", "weather_file", "steps"):
        if key not in osw:
            print(f"fake openstudio: workflow.osw lacks {key}", file=sys.stderr)
            return 9
    run = pathlib.Path("run")
    run.mkdir(exist_ok=True)
    (run / "started.txt").write_text(repr(time.time()), encoding="utf-8")
    print(f"fake openstudio: seed {osw['seed_file']}, {len(osw['steps'])} step(s)")
    if os.environ.get("FAKE_OS_GRANDCHILD"):
        subprocess.Popen([sys.executable, "-I", "-c", GRANDCHILD, os.environ["FAKE_OS_GRANDCHILD"]])
    time.sleep(float(os.environ.get("FAKE_OS_SLEEP", "0.2")))
    code = int(os.environ.get("FAKE_OS_EXIT", "0"))
    if code == 0:
        (run / "eplusout.end").write_text(
            "EnergyPlus Completed Successfully-- 3 Warning; 0 Severe Errors; "
            "Elapsed Time=00hr 00min  0.10sec\n", encoding="utf-8")
    (run / "finished.txt").write_text(repr(time.time()), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
