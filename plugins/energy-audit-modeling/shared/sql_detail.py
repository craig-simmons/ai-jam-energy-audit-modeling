"""Read one finished EnergyPlus run's eplusout.sql for the model-results exporter.

Vendored from the openstudio-modeling plugin's server/openstudio_bridge.py so this
plugin never imports from, or edits, that plugin. `_find_sql` and
`_run_is_complete` are verbatim copies of the bridge's; tests/model_results/
test_sql_detail.py fails if either drifts from the bridge in this repo.
"""
import sqlite3
from pathlib import Path


# ---------------------------------------------------------------------------
# verbatim from openstudio_bridge.py (keep in sync; the drift test checks)
# ---------------------------------------------------------------------------

def _find_sql(run_dir: str) -> str:
    """Find eplusout.sql in run_dir or run_dir/run/."""
    p = Path(run_dir)
    for candidate in [p / "eplusout.sql", p / "run" / "eplusout.sql"]:
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError(
        f"eplusout.sql not found in {run_dir} or {run_dir}/run/"
    )


def _run_is_complete(db_path: str) -> tuple[bool, str]:
    """Return (complete, reason). An interrupted EnergyPlus run can leave a partial
    eplusout.sql (timeseries present, but no annual tabular results). Extracting from
    it silently yields 0.0 energy, which must never be trusted as a real result. This
    checks the annual summary actually exists in the (completed, static) eplusout.sql.
    """
    conn = sqlite3.connect(db_path)
    try:
        try:
            # existence only - LIMIT 1 short-circuits on the first matching row
            # instead of scanning every row to build a count.
            row = conn.execute(
                "SELECT 1 FROM TabularDataWithStrings WHERE ReportName = ? LIMIT 1",
                ("AnnualBuildingUtilityPerformanceSummary",)).fetchone()
        except sqlite3.OperationalError:
            # the TabularDataWithStrings table/view is absent: annual reporting never ran
            return False, ("no annual tabular results (TabularDataWithStrings absent; "
                           "annual reporting never ran)")
        if row is None:
            return False, ("no AnnualBuildingUtilityPerformanceSummary rows "
                           "(annual run did not finish)")
        return True, "complete"
    finally:
        conn.close()


def _incomplete_run_error(reason: str) -> dict:
    return {"error": (
        f"Simulation run incomplete: {reason}. The annual run did not finish writing "
        "tabular results to eplusout.sql, so extracted energy would read as 0.0 and must "
        "not be trusted or reported. Re-run the simulation to completion (confirm "
        "'EnergyPlus Completed Successfully' in eplusout.err)."),
        "run_incomplete": True}


# ---------------------------------------------------------------------------
# the detail read
# ---------------------------------------------------------------------------

# EnvironmentPeriods.EnvironmentType: 1 = design day, 2 = sizing run period
# (SizingPeriod:WeatherFileDays), 3 = weather-file run period.
_WEATHER_RUN_PERIOD = 3


def _query_tabular_all(db_path: str) -> list[dict]:
    """Every TabularDataWithStrings row, in the order EnergyPlus wrote them."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT ReportName, ReportForString, TableName, RowName, ColumnName, "
            "Units, Value FROM TabularDataWithStrings ORDER BY TabularDataIndex"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _simulation_info(db_path: str) -> dict:
    """EnergyPlus version, timesteps per hour and environments from the SQL."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sim = conn.execute(
            "SELECT EnergyPlusVersion, NumTimestepsPerHour, Completed, "
            "CompletedSuccessfully FROM Simulations ORDER BY SimulationIndex LIMIT 1"
        ).fetchone()
        envs = conn.execute(
            "SELECT EnvironmentPeriodIndex, EnvironmentName, EnvironmentType "
            "FROM EnvironmentPeriods ORDER BY EnvironmentPeriodIndex"
        ).fetchall()
        return {
            "energyplus_version": sim["EnergyPlusVersion"] if sim else None,
            "timesteps_per_hour": sim["NumTimestepsPerHour"] if sim else None,
            "completed_successfully": bool(sim["CompletedSuccessfully"]) if sim else False,
            "environments": [dict(e) for e in envs],
        }
    finally:
        conn.close()


def _meter_series(db_path: str) -> list[dict]:
    """Every meter in ReportDataDictionary with its weather-run-period values.

    Design days and sizing periods are dropped by environment type, never by
    name. Each value row is (month, day, hour, minute, interval_minutes, value);
    the timestamp is the end of the interval, as EnergyPlus reports it.
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        meters = conn.execute(
            "SELECT ReportDataDictionaryIndex, KeyValue, Name, ReportingFrequency, "
            "Units FROM ReportDataDictionary WHERE IsMeter = 1 "
            "ORDER BY ReportDataDictionaryIndex"
        ).fetchall()
        out = []
        for m in meters:
            vals = conn.execute(
                "SELECT t.Month, t.Day, t.Hour, t.Minute, t.Interval, rd.Value "
                "FROM ReportData rd "
                "JOIN Time t ON rd.TimeIndex = t.TimeIndex "
                "JOIN EnvironmentPeriods e "
                "  ON t.EnvironmentPeriodIndex = e.EnvironmentPeriodIndex "
                "WHERE rd.ReportDataDictionaryIndex = ? AND e.EnvironmentType = ? "
                "AND (t.WarmupFlag IS NULL OR t.WarmupFlag = 0) "
                "ORDER BY t.TimeIndex",
                (m["ReportDataDictionaryIndex"], _WEATHER_RUN_PERIOD),
            ).fetchall()
            out.append({
                "name": m["Name"],
                "key": m["KeyValue"] or "",
                "frequency": m["ReportingFrequency"],
                "units": m["Units"],
                "values": [tuple(v) for v in vals],
            })
        return out
    finally:
        conn.close()


def extract_results_detail(run_dir: str) -> dict:
    """Raw tabular rows, meter series and simulation info for one finished run.

    Returns {"sql_path", "simulation", "tabular", "meters"} or {"error": ...}.
    Refuses an incomplete run the same way the bridge's extract_results does.
    """
    try:
        db_path = _find_sql(run_dir)
    except FileNotFoundError as e:
        return {"error": str(e)}
    complete, reason = _run_is_complete(db_path)
    if not complete:
        return _incomplete_run_error(reason)
    return {
        "sql_path": db_path,
        "simulation": _simulation_info(db_path),
        "tabular": _query_tabular_all(db_path),
        "meters": _meter_series(db_path),
    }
