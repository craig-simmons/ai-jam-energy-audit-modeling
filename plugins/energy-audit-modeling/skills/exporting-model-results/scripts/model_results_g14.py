"""ASHRAE Guideline 14 monthly statistics against billing periods.

A bill read on date D covers the day after the previous read through D.
On actual-year weather the model's days carry the weather file's real dates,
and a period with any day outside the weather file's dates is left out (with a
note), never matched to another year. On typical-year weather there is no year,
so periods match by month and day whatever year they were billed in. Feb 29
takes the model's Feb 28 when the model has no Feb 29.

NMBE   = sum(bill - model) / ((n - p) * mean(bill)) * 100   (positive = model reads low)
CVRMSE = sqrt(sum((bill - model)^2) / (n - p)) / mean(bill) * 100,  p = 1

A fuel with fewer than MIN_PERIODS usable periods, or undefined statistics, is
not_assessed (meets_g14 null), never a fail.

Intake's canonical bills (per_meter) are used whole: meters that share read
dates are summed; meters read on different dates are calendarized (each bill
spread evenly over its days, summed by calendar month across meters, graded on
the months every meter covers); deliveries give one annual_only comparison by
the fill-up method.
"""
import csv
import datetime as dt
import math

import model_results_sources as src

P = 1
NMBE_LIMIT_PCT = 5.0
CVRMSE_LIMIT_PCT = 15.0
# Exporter rule, not a G14 number: fewer than a year of monthly periods is not assessed as a pass.
MIN_PERIODS = 12
REQUIRED_COLUMNS = ("fuel", "start_read", "end_read", "quantity", "unit")
_YES = {"y", "yes", "true", "1", "x"}


class BillsError(ValueError):
    pass


def read_bills(path, fuel_names, fuel_units):
    """Parse the bills CSV. fuel_names maps src.norm() of reported or E+ names to
    the reported fuel; fuel_units maps reported fuel -> {unit_lower: kbtu_per_unit}."""
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = [c.strip().lower() for c in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in cols]
        if missing:
            raise BillsError(f"bills CSV is missing column(s): {', '.join(missing)}")
        return parse_rows(enumerate(reader, start=2), fuel_names, fuel_units)


def parse_rows(numbered, fuel_names, fuel_units, where="bills CSV line"):
    """[(line or record number, {column: text})] -> bill rows for assess."""
    rows = []
    for i, raw in numbered:
        row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        fuel = fuel_names.get(src.norm(row["fuel"]))
        if fuel is None:
            raise BillsError(f"{where} {i}: fuel '{row['fuel']}' is not in the fuel map")
        delivery = row.get("record_type") == "delivery"
        try:
            if delivery:
                start = end = dt.date.fromisoformat(row["delivery_date"])
            else:
                start = dt.date.fromisoformat(row["start_read"])
                end = dt.date.fromisoformat(row["end_read"])
            qty = float(row["quantity"])
        except ValueError as e:
            raise BillsError(f"{where} {i}: {e}") from None
        if end <= start and not delivery:
            raise BillsError(f"{where} {i}: end_read must be after start_read")
        unit = row["unit"]
        factor = src.energy_factor(unit) or fuel_units.get(fuel, {}).get(unit.lower())
        if factor is None:
            raise BillsError(
                f"{where} {i}: unit '{unit}' is not an energy unit; give the fuel map "
                f"entry for {fuel} a matching 'unit' and 'kbtu_per_unit'")
        rows.append({"fuel": fuel, "start": start, "end": end, "quantity": qty, "unit": unit,
                     "kbtu": qty * factor, "excluded": row.get("exclude", "").lower() in _YES,
                     "note": row.get("note", ""), "meter": row.get("meter", ""), "delivery": delivery})
    return rows


def by_span(frows):
    """One row per read span: rows for different meters or accounts that share a span are summed, since the
    model is the whole building. A span is excluded when any of its rows is. None when spans overlap without
    being equal (meters read on different dates), which cannot be matched to the whole-building model."""
    spans = {}
    for r in frows:
        spans.setdefault((r["start"], r["end"]), []).append(r)
    keys = sorted(spans)
    if any(b[0] < a[1] for a, b in zip(keys, keys[1:])):
        return None
    out = []
    for key in keys:
        rs = spans[key]
        if len(rs) == 1:
            out.append(rs[0])
            continue
        units = {r["unit"] for r in rs}
        one_unit = len(units) == 1
        out.append({"fuel": rs[0]["fuel"], "start": key[0], "end": key[1],
                    "quantity": sum(r["quantity"] for r in rs) if one_unit else sum(r["kbtu"] for r in rs),
                    "unit": units.pop() if one_unit else "kBtu", "kbtu": sum(r["kbtu"] for r in rs),
                    "excluded": any(r["excluded"] for r in rs),
                    "note": _add_note("; ".join(r["note"] for r in rs if r["note"]),
                                      f"{len(rs)} meter or account rows summed")})
    return out


def _month_end(y, m):
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def calendarize(frows):
    """Bills read on different dates by different meters -> one row per calendar month.

    Each bill is spread evenly over its days (start, end] and summed by calendar month across meters. A month
    is kept only when every meter covers each of its days, so no month is part-billed. Returns (rows, note)."""
    meters = sorted({r["meter"] for r in frows})
    by_day, covered = {}, {m: {} for m in meters}
    for r in frows:
        days = (r["end"] - r["start"]).days
        day = r["start"] + dt.timedelta(days=1)
        while day <= r["end"]:
            by_day[day] = by_day.get(day, 0.0) + r["kbtu"] / days
            covered[r["meter"]][day] = covered[r["meter"]].get(day, 0) + 1
            day += dt.timedelta(days=1)
    twice = {d for m in meters for d, k in covered[m].items() if k > 1}
    first, last = min(by_day), max(by_day)
    months, y, m = [], first.year, first.month
    while dt.date(y, m, 1) <= last:
        months.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out, dropped = [], 0
    for y, m in months:
        start, end = dt.date(y, m, 1) - dt.timedelta(days=1), _month_end(y, m)
        days = [start + dt.timedelta(days=k) for k in range(1, (end - start).days + 1)]
        if not all(d in covered[mt] for mt in meters for d in days):
            dropped += 1
            continue
        kbtu = sum(by_day[d] for d in days)
        out.append({"fuel": frows[0]["fuel"], "start": start, "end": end, "quantity": round(kbtu, 3),
                    "unit": "kBtu", "kbtu": kbtu, "excluded": False, "meter": "", "delivery": False,
                    "note": "calendarized"})
    note = (f"calendarized: {len(frows)} bills on {len(meters)} meter(s) read on different dates, each spread "
            f"evenly over its days and summed by calendar month; {len(out)} month(s) every meter covers"
            + (f", {dropped} edge month(s) left out where a meter has no bill" if dropped else "")
            + (f"; {len(twice)} day(s) are billed twice on one meter, so check for a duplicate bill"
               if twice else ""))
    return out, note


def compare_deliveries(dels, daily, span):
    """The fill-up comparison: what was delivered after the first fill is what was used between the first and
    last fill. (period, comparison, reason), or (None, None, reason) with fewer than two delivery dates."""
    dates = sorted({r["start"] for r in dels})
    if len(dates) < 2:
        return None, None, ("one delivery date cannot bound a usage window; add the fill before it, or tank "
                            "readings, to compare it with the model")
    d0, dn = dates[0], dates[-1]
    bill = sum(r["kbtu"] for r in dels if r["start"] > d0)
    note = (f"fill-up method: the {sum(r['start'] > d0 for r in dels)} deliveries after the first fill "
            f"({d0.isoformat()}) are the use through the last ({dn.isoformat()})")
    if span is not None and not (span[0] <= d0 + dt.timedelta(days=1) and dn <= span[1]):
        md = {}
        for day, v in sorted(daily.items()):
            md.setdefault((day.month, day.day), v)
        model = model_window(md, d0, dn)
        note += (f"; the window runs outside the weather file's dates ({_span_text(span)}), so it is matched "
                 f"by month and day")
    else:
        model = model_window(daily, d0, dn, dated=span is not None)
    if model is None:
        return None, None, f"the model run period does not cover the delivery window {_span_text((d0, dn))}"
    diff = (bill - model) / bill * 100 if bill else None
    period = {"start_read": d0.isoformat(), "end_read": dn.isoformat(), "bill_quantity": round(bill, 3),
              "bill_unit": "kBtu", "bill_kbtu": round(bill, 3), "model_kbtu": round(model, 3), "excluded": False,
              "note": note}
    comparison = {"start_read": d0.isoformat(), "end_read": dn.isoformat(), "bill_kbtu": round(bill, 3),
                  "model_kbtu": round(model, 3), "difference_pct": None if diff is None else round(diff, 3)}
    side = "" if diff is None else f"; the model reads {abs(diff):.1f}% {'low' if diff > 0 else 'high'}"
    return period, comparison, ("deliveries give one comparison over the fill-up window, not monthly periods"
                                + side + "; tank readings or meter reads would allow a monthly G14 grade")


NO_DAILY = "the model has no daily or finer meter for this fuel"


def model_window(daily, start_excl, end_incl, dated=False):
    """Model kBtu over (start, end], or None if a day is missing.

    daily is keyed by date when dated (actual-year weather), else by (month, day).
    """
    total, day = 0.0, start_excl + dt.timedelta(days=1)
    while day <= end_incl:
        key = day if dated else (day.month, day.day)
        if key not in daily and (day.month, day.day) == (2, 29):
            key = day - dt.timedelta(days=1) if dated else (2, 28)
        if key not in daily:
            return None
        total += daily[key]
        day += dt.timedelta(days=1)
    return total


def g14(pairs, p=P):
    """pairs: [(bill, model)] -> (n, nmbe_pct, cvrmse_pct); None stats when n <= p."""
    n = len(pairs)
    if n <= p:
        return n, None, None
    ybar = sum(b for b, _ in pairs) / n
    if ybar == 0:
        return n, None, None
    nmbe = sum(b - m for b, m in pairs) / ((n - p) * ybar) * 100
    cv = math.sqrt(sum((b - m) ** 2 for b, m in pairs) / (n - p)) / ybar * 100
    return n, nmbe, cv


def _span_text(span):
    return f"{span[0].isoformat()} to {span[1].isoformat()}"


def _add_note(note, text):
    return (note + "; " if note else "") + text


def _match(r, daily, span):
    """(model kBtu or None, note, outside the weather dates) for one bill row."""
    if span is not None and not (span[0] <= r["start"] + dt.timedelta(days=1) and r["end"] <= span[1]):
        return None, _add_note(r["note"], f"outside the weather file's dates ({_span_text(span)}); "
                                          "not matched to another year"), True
    model = model_window(daily, r["start"], r["end"], dated=span is not None)
    if model is None:
        return None, _add_note(r["note"], "model run period does not cover this period"), False
    return model, r["note"], False


def _not_assessed_reason(n, nmbe, outside, span):
    """Why a fuel gets no G14 verdict, or None when it can be graded."""
    if n == 0 and outside:
        return f"no billing period falls inside the weather file's dates ({_span_text(span)})"
    if n < MIN_PERIODS:
        extra = (f"; {outside} period(s) fall outside the weather file's dates ({_span_text(span)})"
                 if outside else "")
        return f"{n} usable billing period(s); at least {MIN_PERIODS} are needed{extra}"
    if nmbe is None:
        return "billed use averages zero, so NMBE and CV(RMSE) are undefined"
    return None


def _not_assessed(entry, n_rows, reason):
    entry.update({"status": "not_assessed", "n": 0, "excluded": n_rows, "nmbe_pct": None, "cvrmse_pct": None,
                  "meets_g14": None, "reason": reason, "periods": []})
    return entry


def assess(rows, daily_by_fuel, fuel_eplus, span=None, no_daily_reason=NO_DAILY, provisional=None,
           per_meter=False):
    """Per-fuel G14 results.

    daily_by_fuel: reported fuel -> model kBtu by day, or None. With span (first, last)
    = the weather file's dates (actual-year weather) the days are keyed by date; without
    it, by (month, day). per_meter: the rows are intake's canonical bills, one per meter or
    account: shared read dates are summed, different read dates calendarized, deliveries
    compared annually (module docstring); a hand-made bills CSV is graded row by row as given.
    provisional: reported fuel -> the unsigned assumption its grade rests on, recorded on it.
    """
    provisional = provisional or {}
    out = []
    for fuel in sorted({r["fuel"] for r in rows}):
        entry = {"fuel": fuel, "eplus_fuels": fuel_eplus.get(fuel, []), "p": P}
        if fuel in provisional:
            entry["provisional"] = provisional[fuel]
        frows = sorted((r for r in rows if r["fuel"] == fuel and not r.get("delivery")),
                       key=lambda r: (r["start"], r["end"]))
        dels = [r for r in rows if r["fuel"] == fuel and r.get("delivery")]
        daily = daily_by_fuel.get(fuel)
        if not daily:
            out.append(_not_assessed(entry, len(frows) + len(dels), no_daily_reason))
            continue
        if not frows:
            period, comparison, why = compare_deliveries(dels, daily, span)
            if period is None:
                out.append(_not_assessed(entry, len(dels), why))
                continue
            entry.update({"status": "annual_only", "method": "annual_from_deliveries", "n": 0, "excluded": 0,
                          "nmbe_pct": None, "cvrmse_pct": None, "meets_g14": None, "reason": why,
                          "comparison": comparison, "periods": [period]})
            out.append(entry)
            continue
        method, method_note = "billing_periods", ""
        if per_meter:
            summed = by_span(frows)
            if summed is None:
                frows, method_note = calendarize(frows)
                method = "calendarized_months"
            else:
                frows = summed
        if dels:
            method_note = _add_note(method_note, f"{len(dels)} deliveries of this fuel are left out: it is "
                                                 f"graded on its billing periods")
        pairs, periods, excluded, outside = [], [], 0, 0
        for r in frows:
            model, note, out_of_span = _match(r, daily, span)
            outside += out_of_span
            use = not r["excluded"] and model is not None
            if use:
                pairs.append((r["kbtu"], model))
            else:
                excluded += 1
            periods.append({"start_read": r["start"].isoformat(), "end_read": r["end"].isoformat(),
                            "bill_quantity": r["quantity"], "bill_unit": r["unit"],
                            "bill_kbtu": round(r["kbtu"], 3),
                            "model_kbtu": None if model is None else round(model, 3),
                            "excluded": not use, "note": note})
        n, nmbe, cv = g14(pairs)
        reason = _not_assessed_reason(n, nmbe, outside, span)
        meets = None if reason else (abs(nmbe) <= NMBE_LIMIT_PCT and cv <= CVRMSE_LIMIT_PCT)
        entry.update({"status": "not_assessed" if reason else "assessed", "method": method, "n": n,
                      "excluded": excluded, "nmbe_pct": None if nmbe is None else round(nmbe, 3),
                      "cvrmse_pct": None if cv is None else round(cv, 3),
                      "meets_g14": meets, "periods": periods})
        if method_note:
            entry["method_note"] = method_note
        if reason:
            entry["reason"] = reason
        out.append(entry)
    return out
