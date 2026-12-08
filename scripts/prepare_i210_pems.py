#!/usr/bin/env python3
"""Verify, audit and import the two user-supplied PeMS days, then run May 1.

May 8 is audited for integrity only and reserved from model fitting/execution.
All raw files are read-only. Run from the checkout using .venv/bin/python.
"""
import argparse
import csv
import json
from pathlib import Path

from urban_cybernetics.empirical.i210 import ROOT, prepare, write
from urban_cybernetics.empirical.importers import import_pems
from urban_cybernetics.empirical.model import file_sha256
from urban_cybernetics.empirical.pems_audit import audit_day, compare_secondary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=ROOT / "external/empirical/CalTrans")
    parser.add_argument("--cache", type=Path, default=ROOT / "external/empirical/i210")
    parser.add_argument("--output", type=Path, default=ROOT / "outputs/empirical/i210-pems-2019-05-01")
    args = parser.parse_args()
    receipt = json.loads((ROOT / "data/empirical/i210/pems_user_exports_2026-11-04.json").read_text())
    metadata = args.cache / "stationData.csv"
    secondary_lock = json.loads((ROOT / "data/empirical/i210/sources.lock.json").read_text())
    for sid in ("nchrp-stations", "nchrp-may2019"):
        record = next(r for r in secondary_lock["sources"] if r["source_id"] == sid)
        if file_sha256(args.cache / record["filename"]) != record["identity"]["sha256"]:
            raise ValueError(f"Changed reference source: {sid}")
    inventory = {r["id"]: r for r in csv.DictReader(metadata.open())}
    days, selected = [], {}
    for source in receipt["files"]:
        path = args.raw / source["filename"]
        if file_sha256(path) != source["sha256"] or path.stat().st_size != source["bytes"]:
            raise ValueError(f"Changed original source: {path.name}")
        audit, rows = audit_day(path, day=source["day"], station_ids=set(inventory))
        days.append(audit)
        selected.update(rows)
    comparison = compare_secondary(args.cache / "5minData_201905.zip", selected,
        days={s["day"] for s in receipt["files"]})
    normalized = args.output.parent / (args.output.name + "-observations")
    import_pems(observations=args.raw / "d07_text_station_5min_2019_05_01.txt",
        station_metadata=metadata, station_ids=tuple(inventory),
        start="2019-05-01T13:00:00-07:00", end="2019-05-01T14:00:00-07:00",
        timezone_name="America/Los_Angeles", timestamp_position="start",
        source_uri="https://pems.dot.ca.gov/ (user-supplied Clearinghouse download; exact download URL/receipt unavailable)", output=normalized)
    # Attach the receipt and metadata limitation BEFORE case identity is computed.
    manifest_path = normalized / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    # This is a conservation screen on May 1, not an inferred ramp/OD solution.
    # May 8 is deliberately not used to select or fit the physical case.
    may1 = next(d for d in days if d["day"] == "2019-05-01")
    quality = may1["selected_station_quality"]
    totals = {}
    for sid in ("717659", "773154", "717641", "773155", "716600", "717658"):
        s = may1["stations"][sid]
        q = quality[sid]
        if s["intervals"] == 288 and q["observed_percentage_histogram"] == {"100": 288} and q["missing_values"]["total_flow"] == 0:
            totals[sid] = q["total_reported_vehicles"]
    screen = {"day": "2019-05-01", "reported_vehicle_counts_by_station": totals,
        "mainline_downstream_minus_upstream_vehicles": totals["773154"] - totals["717659"] if {"773154", "717659"} <= totals.keys() else None,
        "interpretation": "A positive daily outflow-minus-inflow requires net initial-stock loss, unmeasured inflow/exchange, detector scope differences or measurement error. HOV/ramp counts are context only: no verified disjoint cordon union or unique correction is inferred."}
    manifest.update({"receipt": receipt, "metadata_provenance": "Pinned secondary NCHRP station inventory, not a new contemporaneous Caltrans metadata export.",
        "boundary_count_screen": screen,
        "timestamp_convention_status": "Interval-start interpretation retained from the provisional case; not independently confirmed by supplied files.",
        "reserved_day": "2019-05-08: source-integrity audit and archive correspondence only; not used to fit parameters or execute this case."})
    write(manifest_path, manifest)
    report = prepare(args.cache, args.output, normalized=normalized)
    evidence = {"schema_version": "uc.empirical.pems_receipt_audit.v1", "receipt": receipt,
        "days": days, "secondary_comparison": comparison,
        "case_run_id": report["run_id"], "case_configuration_hash": report["configuration_hash"],
        "method": {"implementation_sha256": file_sha256(Path(__file__)),
            "audit_module_sha256": file_sha256(ROOT / "src/urban_cybernetics/empirical/pems_audit.py")},
        "limits": ["PeMS observed and imputed records remain distinct; these are field-derived estimates, not raw loop pulses.",
            "No claim of independent observations between the primary and secondary representations.",
            "May 8 remains reserved. Completeness cannot establish correct instrument locations or a closed boundary.",
            "Original metadata, download receipt, timestamp documentation and redistribution terms remain outstanding."]}
    write(args.output / "pems_receipt_audit.json", evidence)
    hashes = json.loads((args.output / "artifact_hashes.json").read_text())
    hashes["pems_receipt_audit.json"] = file_sha256(args.output / "pems_receipt_audit.json")
    write(args.output / "artifact_hashes.json", hashes)
    print(json.dumps({"run_id": report["run_id"], "counts": report["counts"],
        "days": [{k: d[k] for k in ("day", "rows", "station_count", "absent_station_intervals", "duplicate_station_intervals")} for d in days],
        "secondary_comparison": comparison}, indent=2))


if __name__ == "__main__":
    main()
