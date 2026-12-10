"""Readers for the files intake normalizes: CSV and XLSX tables, dates and numbers, without guessing.

Every value keeps the text the source gave, cleaned to one form: ISO dates, plain decimal numbers. A blank stays
blank and a zero stays zero (utility-bill-analysis draws the same line).
"""
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import IntakeError

DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%m-%d-%Y")


def read_table(path, sheet=None, header_row=1):
    """(header, [(source_row, values)]) from a CSV or the named XLSX sheet. Rows are 1-based as the file shows them;
    rows with every cell blank are dropped."""
    path = Path(path)
    if not path.is_file():
        raise IntakeError(f"{path} not found")
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            raw = list(csv.reader(fh, delimiter="\t" if suffix == ".tsv" else ","))
    elif suffix in (".xlsx", ".xlsm"):
        raw = _xlsx_rows(path, sheet)
    else:
        raise IntakeError(f"{path.name}: intake reads .csv, .tsv and .xlsx tables, not {suffix!r}")
    if len(raw) < header_row:
        raise IntakeError(f"{path.name}: no header at row {header_row}")
    header = [text(h) for h in raw[header_row - 1]]
    while header and not header[-1]:
        header.pop()
    rows = []
    for n, values in enumerate(raw[header_row:], start=header_row + 1):
        if any(text(v) for v in values[len(header):]):
            raise IntakeError(f"{path.name} row {n}: more cells than the header has columns; an unquoted comma "
                              f"in a number or text splits a cell. Fix the source.")
        values = list(values[:len(header)]) + [None] * (len(header) - len(values))
        if any(text(v) for v in values):
            rows.append((n, values))
    return header, rows


def _xlsx_rows(path, sheet):
    try:
        import openpyxl
    except ImportError as e:  # pragma: no cover - environment dependent
        raise IntakeError(f"reading {path.name} needs openpyxl; install it or save the sheet as CSV") from e
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        if sheet is None:
            ws = wb.worksheets[0]
        elif sheet in wb.sheetnames:
            ws = wb[sheet]
        else:
            raise IntakeError(f"{path.name}: no sheet named {sheet!r}; found {wb.sheetnames}")
        return [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def workbook_sheets(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}
    finally:
        wb.close()


def text(v):
    """A cell as clean text: None is blank, whole floats lose their .0, whitespace is collapsed."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return " ".join(str(v).split())


def iso_date(v, where):
    """A date cell or text as YYYY-MM-DD; blank stays blank; anything unreadable is refused."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise IntakeError(f"{where}: {s!r} is not a date intake reads ({', '.join(DATE_FORMATS)})")


def number(v, where):
    """A number as plain decimal text: '1,234.50' and '$1234.5' become '1234.5'; blank stays blank."""
    if v is None:
        return ""
    if isinstance(v, bool):
        raise IntakeError(f"{where}: {v!r} is not a number")
    if isinstance(v, (int, float)):
        d = Decimal(str(v))
    else:
        s = str(v).strip().replace(",", "").replace("$", "").replace(" ", "")
        if not s:
            return ""
        if s.startswith("(") and s.endswith(")"):
            s = "-" + s[1:-1]
        try:
            d = Decimal(s)
        except InvalidOperation:
            raise IntakeError(f"{where}: {str(v)!r} is not a number") from None
    if not d.is_finite():
        raise IntakeError(f"{where}: {str(v)!r} is not a finite number")
    out = format(d.normalize(), "f")
    return "0" if out in ("-0", "") else out
