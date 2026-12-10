"""Write the synthetic school folder intake's tests run on, and the canonical files it must produce.

Usage: python make_fixture.py

Every value here is invented: no client, school, account or address is real. school/ holds the sources as a client
and utility-bill-analysis would leave them; expected/ holds what intake writes from them. Rerun only when a contract
changes on purpose, then review the diff of expected/ line by line.
"""
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "intake"))

from eam_intake import bills, intake, rulings  # noqa: E402

SCHOOL, EXPECTED = HERE / "school", HERE / "expected"
OUTPUTS = ("audit-folder.json", "inputs/bills/bills.csv", "inputs/bills/bills.meta.json",
           "inputs/inventory/inventory-long.csv", "inputs/inventory/inventory-wide.csv",
           "inputs/inventory/inventory.meta.json")

UBA = "inputs/bills/_analysis/intermediate"
ELECTRIC = [("2023-01-05", "2023-02-04", "41200.00", "152.4", "5120.33"),
            ("2023-02-04", "2023-03-06", "39850.00", "149.0", "4980.10"),
            ("2023-03-06", "2023-04-05", "37100.50", "140.2", "4702.00"),
            ("2023-04-05", "2023-05-05", "35500.00", "151.8", "4610.75"),
            ("2023-05-05", "2023-06-04", "38900.00", "171.0", "5011.40"),
            ("2023-06-04", "2023-07-05", "30250.00", "160.6", "4105.95"),
            ("2023-07-05", "2023-08-04", "28800.00", "158.1", "3988.20"),
            ("2023-08-04", "2023-09-05", "44100.00", "176.9", "5600.00"),
            ("2023-09-05", "2023-10-05", "46300.00", "180.3", "5833.17"),
            ("2023-10-05", "2023-11-03", "40100.00", "155.5", "5065.80"),
            ("2023-11-03", "2023-12-05", "42950.00", "150.0", "5299.99"),
            ("2023-12-05", "2024-01-05", "43800.00", "", "5404.10")]
GAS = [("2023-01-06", "2023-02-06", "2410.5", "2290.48"),
       ("2023-02-06", "2023-03-07", "2105.0", "2015.75"),
       ("2023-03-07", "2023-04-06", "1320.0", "1301.10"),
       ("2023-04-06", "2023-05-05", "610.0", "655.00"),
       ("2023-05-05", "2023-06-06", "0", "48.00"),
       ("2023-06-06", "2023-07-06", "0", ""),
       ("2023-07-06", "2023-08-04", "35.2", "80.12"),
       ("2023-08-04", "2023-09-06", "120.0", "170.40"),
       ("2023-09-06", "2023-10-05", "480.8", "530.00"),
       ("2023-10-05", "2023-11-06", "1210.0", "1199.95"),
       ("2023-11-06", "2023-12-06", "1880.4", "1800.00"),
       ("2023-12-06", "2024-01-08", "2350.0", "2240.30")]


def write(rel, text):
    p = SCHOOL / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))


def csv_text(header, rows):
    return "\n".join([",".join(header)] + [",".join(r) for r in rows]) + "\n"


def sources():
    write(f"{UBA}/Example-School_100001_electric.csv",
          csv_text(("start_date", "end_date", "days", "kwh", "peak_kw", "total_cost"),
                   [(s, e, "30", k, p, c) for s, e, k, p, c in ELECTRIC]))
    write(f"{UBA}/Example-School_200002_gas.csv",
          csv_text(("start_date", "end_date", "days", "therms", "total_cost"),
                   [(s, e, "30", t, c) for s, e, t, c in GAS]))
    meta = {name: {"account_number": acct, "meter_number": meter, "provider": provider, "rate": rate,
                   "address": "100 Example Way, Anytown, ST 00000"}
            for name, acct, meter, provider, rate in (
                ("Example-School_100001_electric.csv", "EX-ACCT-0001", "100001", "Example Electric Co", "GS-2"),
                ("Example-School_200002_gas.csv", "EX-ACCT-0002", "200002", "Example Gas Co", "C-1"))}
    write(f"{UBA}/meter_metadata.json", json.dumps(meta, indent=2) + "\n")
    write(f"{UBA}/validation_report.md",
          "# Data Validation Report\n\n**Files validated:** 2\n**Errors:** 0\n**Warnings:** 0\n\n"
          "## Example-School_100001_electric.csv\n- Type: electric\n- Rows: 12\n\nNo issues found.\n\n"
          "## Example-School_200002_gas.csv\n- Type: gas\n- Rows: 12\n\nNo issues found.\n")
    write("inputs/bills/propane-deliveries.csv",
          csv_text(("Delivery Date", "Gallons", "Amount"),
                   [("1/12/2023", "\"1,250.0\"", "\"$2,875.00\""), ("3/02/2023", "980", "\"$2,205.50\""),
                    ("11/20/2023", "1100.5", "\"$2,420.11\"")]))
    write("inputs/bills/staged/oil-annual.csv",
          csv_text(("record_type", "fuel", "account", "meter", "start_read", "end_read", "quantity", "unit", "cost",
                    "source_file", "source_page", "span_basis"),
                   [("total", "fuel_oil_2", "EX-OIL-1", "", "2022-12-31", "2023-12-31", "800", "gal", "3000.00",
                     "inputs/client/fuel-summary.pdf", "2", "stated")]))
    write("inputs/client/equipment-inventory.csv",
          csv_text(("Tag", "Item Name", "Item Description", "Room Name/Number", "Serial Number", "Manufacturer",
                    "Model Number", "Size or Capacity", "Installation Date"),
                   [("RTU-1", "Rooftop unit", "\"Packaged unit,  gas heat\"", "Roof", "EX1234567", "ExampleAir",
                     "EA-120", "10 ton", "2012"),
                    ("RTU-2", "Rooftop unit", "Packaged unit", "Roof", "EX1234568", "ExampleAir", "EA-120",
                     "10 ton", "2012"),
                    ("", "Exhaust fan", "Restroom exhaust", "Roof", "Unavailable", "Unavailable", "Unavailable",
                     "Unavailable", "Unavailable"),
                    ("WH-1", "Water heater", "Gas storage water heater", "Mechanical 101", "EXW99", "ExampleHeat",
                     "W-75", "75 gal", "2018"),
                    ("RTU-2", "Rooftop unit", "Second unit tagged RTU-2 on the roof plan", "Roof", "EX1234569",
                     "ExampleAir", "EA-090", "7.5 ton", "2015"),
                    (",,,,,,,,",)]))
    write("inputs/intake-sources.json", json.dumps({
        "schema_version": 1,
        "school": {"name": "Example Elementary (synthetic)", "audit_level": 1, "facts": {
            "gross_floor_area_ft2": {"value": 48000, "source": "inputs/client/intake-form.pdf", "page": "1"},
            "year_built": {"value": 1998, "source": "inputs/client/intake-form.pdf", "page": "1"}}},
        "inventory": {"file": "inputs/client/equipment-inventory.csv", "unit_id_column": "Tag"},
        "bills": [
            {"format": "utility_bill_analysis", "dir": UBA},
            {"format": "utility_export", "file": "inputs/bills/propane-deliveries.csv", "record_type": "delivery",
             "fuel": "propane", "unit": "gal", "account": "EX-LP-1",
             "columns": {"delivery_date": "Delivery Date", "quantity": "Gallons", "cost": "Amount"}},
            {"format": "claude_mapped", "file": "inputs/bills/staged/oil-annual.csv", "mapping_ruling": "INT-1"}]},
        indent=2) + "\n")
    rulings.append_ruling(SCHOOL, "intake", kind="mapping", subject=bills.staged_subject(SCHOOL, "inputs/bills/staged/oil-annual.csv"),
                          decision="Package the annual fuel oil figure on page 2 as one total record, 800 gal over "
                                   "calendar 2023.", ruled_by="EX", basis="user", date="2026-01-15",
                          evidence="inputs/client/fuel-summary.pdf, page 2")


def main():
    for d in (SCHOOL, EXPECTED):
        if d.exists():
            shutil.rmtree(d)
    sources()
    work = HERE / "_work"
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(SCHOOL, work)
    try:
        lines, checks = intake.run(work)
        for line in lines + [str(c) for c in checks]:
            print(line)
        for rel in OUTPUTS:
            (EXPECTED / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(work / rel, EXPECTED / rel)
    finally:
        shutil.rmtree(work)


if __name__ == "__main__":
    main()
