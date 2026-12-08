"""Explicit adapters. Raw bytes stay outside normalized scientific artifacts."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timedelta, timezone
import gzip
import io
import math
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import zipfile
from zoneinfo import ZoneInfo

from .model import Measurement, Station, aware, file_sha256


def local_time(text: str, timezone_name: str, *, fold: int | None = None) -> datetime:
    """Reject ambiguous/nonexistent wall times instead of silently shifting DST."""
    parsed = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt); break
        except ValueError:
            pass
    if parsed is None:
        raise ValueError(f"Unsupported source timestamp: {text}")
    zone = ZoneInfo(timezone_name)
    candidates = [parsed.replace(tzinfo=zone, fold=f) for f in (0, 1)]
    valid = [d for d in candidates if d.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == parsed]
    if not valid:
        raise ValueError(f"Nonexistent local timestamp: {text}")
    if candidates[0].utcoffset() != candidates[1].utcoffset() and fold is None:
        raise ValueError(f"Ambiguous local timestamp requires fold: {text}")
    return candidates[fold or 0]


def iter_nchrp_rows(path: Path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".csv")]
        if names != ["5minData_201905.csv"]:
            raise ValueError("Unexpected NCHRP archive members")
        with z.open(names[0]) as stream:
            reader = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig"))
            required = {"timestamp", "station_id", "obs_percentage", "total_flow", "avg_occupancy", "avg_speed", "lane_type", "latitude", "longitude", "lanes", "name", "abs_pm"}
            if not required.issubset(reader.fieldnames or []):
                raise ValueError("Unsupported NCHRP field-export schema")
            yield from reader


def station_from_nchrp(row: dict, inventory: dict | None = None) -> Station:
    # The source itself has no route/direction columns. These are declared by the
    # pinned station inventory, checked separately; do not invent them here.
    sid = row["station_id"]
    metadata = (inventory or {}).get(sid)
    if metadata is not None:
        for field in ("latitude", "longitude"):
            if abs(float(metadata[field]) - float(row[field])) > 1e-6:
                raise ValueError(f"Station inventory coordinate mismatch: {sid}")
        if metadata["type"] != row["lane_type"] or int(metadata["lanes"]) != int(row["lanes"]):
            raise ValueError(f"Station inventory lane scope mismatch: {sid}")
    return Station(f"pems:{sid}", sid, "pems", float(row["latitude"]), float(row["longitude"]),
                   metadata["fwy"] if metadata else "unresolved", metadata["dir"] if metadata else "unresolved",
                   row["lane_type"], int(row["lanes"]), row["name"], "nchrp-may2019",
                   (("absolute_postmile", row["abs_pm"]), ("route_direction_basis", "nchrp-stations" if metadata else "unresolved; absent from supplied station inventory")))


def measurements_from_row(row: dict, *, source_id: str, namespace: str = "pems",
                          timezone_name: str = "America/Los_Angeles", timestamp_position: str,
                          row_id: str, period_seconds: int = 300, fold: int | None = None):
    """Normalize a named PeMS-style row; interval semantics are mandatory input."""
    if timestamp_position not in {"start", "end"} or type(period_seconds) is not int or period_seconds <= 0:
        raise ValueError("Explicit interval position and positive period required")
    timestamp = local_time(row["timestamp"], timezone_name, fold=fold)
    # Durations are elapsed time, even across a local DST transition.
    point = timestamp.astimezone(timezone.utc)
    start = point if timestamp_position == "start" else point - timedelta(seconds=period_seconds)
    end = start + timedelta(seconds=period_seconds)
    try:
        observed = float(row["obs_percentage"]) if row.get("obs_percentage", "") != "" else None
        if observed is not None and (not math.isfinite(observed) or not 0 <= observed <= 100): observed = None
    except ValueError:
        observed = None
    indicators = tuple(sorted((k, v) for k, v in row.items() if k.endswith("_observed") or k in {"obs_percentage", "samples"}))
    for column, metric, unit, original_unit, factor in (
        ("total_flow", "vehicle_count", "vehicles", "vehicles/interval", 1.),
        ("avg_occupancy", "occupancy", "fraction", "fraction", 1.),
        ("avg_speed", "speed", "m/s", "mph", .44704),
    ):
        original = row.get(column, "")
        quality = []
        try:
            value = None if original == "" else float(original) * factor
            if value is not None and (not math.isfinite(value) or value < 0 or (metric == "occupancy" and value > 1)):
                value = None; quality.append("invalid_numeric_value")
        except ValueError:
            value = None; quality.append("invalid_numeric_value")
        if original == "": quality.append("missing_value")
        if observed is None: quality.append("observation_quality_unknown")
        elif observed < 100: quality.append("contains_imputed_or_unobserved_lanes")
        if observed == 100 and any(k.endswith("_observed") for k in row):
            active = int(row["lanes"]) if row.get("lanes") else None
            if active and any(row.get(f"lane_{i}_observed") != "1" for i in range(active)):
                quality.append("station_and_lane_quality_disagree")
        yield Measurement(f"{namespace}:{row['station_id']}", start.isoformat(), end.isoformat(), metric,
                          value, unit, source_id, row_id, original, original_unit, observed, tuple(quality),
                          quality_indicators=indicators)


def iter_pems_station_5min(path: Path):
    """Official headerless Station 5-Minute bulk format, not dashboard CSV guesses.

    Twelve station fields followed by five fields per lane: samples, flow,
    occupancy, speed, observed. No metadata or direction inference occurs here.
    The caller must bind the export's file identity, timezone and period meaning.
    """
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as f:
        for line, r in enumerate(csv.reader(f), 1):
            if len(r) < 12 or (len(r) - 12) % 5:
                raise ValueError(f"Invalid Station 5-Minute field count at line {line}")
            row = dict(zip(("timestamp", "station_id", "district", "freeway", "direction", "lane_type", "length", "samples", "obs_percentage", "total_flow", "avg_occupancy", "avg_speed"), r[:12]))
            for i in range((len(r) - 12) // 5):
                for j, suffix in enumerate(("samples", "flow", "avg_occ", "avg_speed", "observed")):
                    row[f"lane_{i}_{suffix}"] = r[12 + i * 5 + j]
            yield line, row


def audit_nchrp(path: Path, *, select_start: str, select_end: str, inventory: dict | None = None):
    """Full-file grain/quality audit plus a bounded selection, with no filling."""
    stats, stations, selected = {}, {}, []
    for line, row in enumerate(iter_nchrp_rows(path), 2):
        sid, timestamp = row["station_id"], row["timestamp"]
        station = station_from_nchrp(row, inventory)
        if sid in stations and stations[sid] != station:
            raise ValueError(f"Station metadata changed within source: {sid}")
        stations[sid] = station
        stat = stats.setdefault(sid, {"rows": 0, "timestamps": set(), "duplicates": 0, "missing": Counter(), "invalid": Counter(), "observation_percent_histogram": Counter(), "start": timestamp, "end": timestamp})
        stat["rows"] += 1
        stat["duplicates"] += timestamp in stat["timestamps"]
        stat["timestamps"].add(timestamp)
        stat["start"], stat["end"] = min(stat["start"], timestamp), max(stat["end"], timestamp)
        stat["observation_percent_histogram"][row["obs_percentage"]] += 1
        for metric in ("total_flow", "avg_occupancy", "avg_speed"):
            stat["missing"][metric] += row[metric] == ""
            if row[metric] != "":
                try:
                    value = float(row[metric])
                    invalid = not math.isfinite(value) or value < 0 or (metric == "avg_occupancy" and value > 1) or (metric == "total_flow" and not value.is_integer())
                except ValueError:
                    invalid = True
                stat["invalid"][metric] += invalid
        if select_start <= timestamp < select_end:
            selected.extend(measurements_from_row(row, source_id="nchrp-may2019", timestamp_position="start", row_id=f"5minData_201905.csv:{line}"))
    # All May days are 24 h in America/Los_Angeles. Report absent rows separately
    # from retained rows whose values/observation flags are missing.
    expected = {f"2019-05-{day:02d} {h:02d}:{m:02d}:00" for day in range(1, 32) for h in range(24) for m in range(0, 60, 5)}
    for stat in stats.values():
        keys = stat.pop("timestamps")
        stat["expected_rows"] = len(expected)
        stat["absent_intervals"] = sorted(expected - keys)
        stat["unexpected_intervals"] = sorted(keys - expected)
    keys = [(m.station_key, m.start, m.end, m.metric) for m in selected]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate normalized station/interval/metric")
    return {"row_count": sum(s["rows"] for s in stats.values()), "station_count": len(stats), "stations": stats}, tuple(stations.values()), tuple(selected)


def audit_zenodo_speed(path: Path, metadata_path: Path):
    """Audit the complete speed file without claiming absent quality flags exist.

    Raw local timestamps remain raw here, including DST ambiguity. Only a bounded
    non-DST slice is normalized; units are explicitly an inherited assumption.
    """
    metadata = {r["ID"]: r for r in csv.DictReader(metadata_path.open()) if r["Fwy"] == "210" and r["Dir"] == "E"}
    counts, missing, invalid, zeros = Counter(), Counter(), Counter(), Counter()
    seen, duplicates, start, end, last, index = {}, 0, None, None, None, None
    duplicate_dates, invalid_examples = Counter(), []
    selected = []
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["Station_ID", "Timestamp", "Speed"]:
            raise ValueError("Unsupported Zenodo speed schema")
        for line, r in enumerate(reader, 2):
            sid, stamp, raw = r["Station_ID"], r["Timestamp"], r["Speed"]
            if sid not in metadata: raise ValueError("Zenodo speed station lacks metadata")
            if stamp != last:
                naive = datetime.strptime(stamp, "%m/%d/%Y %H:%M:%S")
                if naive.year != 2017 or naive.second or naive.minute % 5: raise ValueError("Unexpected Zenodo time grid")
                index = int((naive - datetime(2017, 1, 1)).total_seconds()) // 300
                last = stamp
            bitmap = seen.setdefault(sid, bytearray(365 * 288))
            duplicate = bool(bitmap[index]); duplicates += duplicate; bitmap[index] = 1
            if duplicate: duplicate_dates[stamp[:10]] += 1
            counts[sid] += 1
            start = naive if start is None else min(start, naive)
            end = naive if end is None else max(end, naive)
            if raw == "": missing[sid] += 1
            else:
                try: v = float(raw); bad = not math.isfinite(v) or v < 0
                except ValueError: bad = True
                invalid[sid] += bad
                if bad and len(invalid_examples) < 8:
                    invalid_examples.append({"source_row": line, "station_id": sid, "timestamp": stamp, "raw_speed": raw})
                if not bad: zeros[sid] += v == 0
            if stamp.startswith("05/01/2017 13:"):
                point = local_time(stamp, "America/Los_Angeles").astimezone(timezone.utc)
                selected.append(Measurement(f"zenodo3478594:{sid}", point.isoformat(), (point + timedelta(minutes=5)).isoformat(),
                    "speed", None if raw == "" else float(raw) * .44704, "m/s", "zenodo-2017", f"2017_210E.csv:{line}",
                    raw, "mph_assumed_from_PeMS_convention", None, ("observation_quality_unknown", "units_and_interval_position_not_explicit_in_release")))
    stations = tuple(Station(f"zenodo3478594:{sid}", sid, "zenodo3478594", float(r["Latitude"]), float(r["Longitude"]), "210", "E", "unresolved", None,
                             f"Archive detector {sid}", "zenodo-meta", (("absolute_postmile", r["Abs_mp"]),)) for sid, r in metadata.items())
    audit = {"row_count": sum(counts.values()), "station_count": len(counts), "start_local": str(start), "end_local": str(end),
        "resolution_seconds": 300, "duplicate_station_wall_time_rows": duplicates,
        "duplicate_dates": dict(duplicate_dates), "invalid_examples": invalid_examples,
        "missing_values": sum(missing.values()), "invalid_values": sum(invalid.values()), "zero_values": sum(zeros.values()),
        "rows_by_station": dict(counts), "absent_wall_time_slots_by_station": {s: len(b) - sum(b) for s, b in seen.items()},
        "absent_slots_by_date_example_station": {"station_id": next(iter(seen)), "dates": dict(Counter((datetime(2017, 1, 1) + timedelta(seconds=i * 300)).date().isoformat() for i, present in enumerate(next(iter(seen.values()))) if not present))},
        "limitations": ["Speed-only PeMS derivative, not a flow or demand archive.", "No original PeMS VDS identifier crosswalk or observation/imputation flags supplied.",
                        "mph and interval-start convention inherited as assumptions; zero speeds are retained and never silently treated as missing.",
                        "Source wall times do not distinguish repeated DST hours. Duplicates are reported by date and never silently deduplicated."]}
    return audit, stations, tuple(selected)


def read_measurement(payload: dict):
    data = {k: v for k, v in payload.items() if k != "measurement_id"}
    data["quality"] = tuple(data["quality"])
    data["quality_indicators"] = tuple(tuple(p) for p in data.get("quality_indicators", ()))
    measurement = Measurement(**data)
    if payload.get("measurement_id") != measurement.measurement_id:
        raise ValueError("Normalized measurement identity mismatch")
    return measurement


def import_pems(*, observations: Path, station_metadata: Path, station_ids: tuple[str, ...],
                start: str, end: str, timezone_name: str, timestamp_position: str,
                source_uri: str, output: Path):
    """Bounded user-export ingestion, executable offline without a PeMS account."""
    lower, upper = aware(start), aware(end)
    duration = (upper - lower).total_seconds()
    if upper <= lower or duration > 7 * 86400 or duration % 300 or lower.timestamp() % 300:
        raise ValueError("Select aligned five-minute intervals within a positive window of at most seven days")
    source_id = "pems-export:" + file_sha256(observations)
    with station_metadata.open(encoding="utf-8-sig", newline="") as f:
        sample = f.read(8192); f.seek(0)
        delimiter = "\t" if "\t" in sample.partition("\n")[0] else ","
        records = list(csv.DictReader(f, delimiter=delimiter))
    stations, known = [], set()
    for original in records:
        r = {k.lower(): v for k, v in original.items()}
        sid = r.get("id", r.get("station_id"))
        if sid not in station_ids: continue
        if sid in known: raise ValueError("Duplicate metadata station identifier")
        known.add(sid)
        stations.append(Station(f"pems:{sid}", sid, "pems", float(r["latitude"]), float(r["longitude"]),
            r.get("fwy", r.get("freeway", "unresolved")), r.get("dir", r.get("direction", "unresolved")),
            r.get("type", r.get("lane_type", "unresolved")), int(r["lanes"]), r.get("name", sid), "pems-metadata:" + file_sha256(station_metadata),
            tuple(sorted((k, v) for k, v in original.items()))))
    if known != set(station_ids): raise ValueError("Requested stations lack station metadata")
    selected, seen, rows = [], set(), 0
    station_lookup = {s.original_id: s for s in stations}
    for line, row in iter_pems_station_5min(observations):
        rows += 1
        if row["station_id"] not in known: continue
        timestamp = local_time(row["timestamp"], timezone_name)
        offset = timedelta(seconds=300) if timestamp_position == "end" else timedelta(0)
        period_start = timestamp.astimezone(timezone.utc) - offset
        if not lower <= period_start < upper: continue
        meta = station_lookup[row["station_id"]]
        if (meta.road, meta.direction, meta.lane_type) != (row["freeway"], row["direction"], row["lane_type"]):
            raise ValueError("Observation and station metadata scope differ")
        row["lanes"] = str(meta.lanes)
        for m in measurements_from_row(row, source_id=source_id, timezone_name=timezone_name,
            timestamp_position=timestamp_position, row_id=f"{observations.name}:{line}"):
            key = (m.station_key, m.start, m.end, m.metric)
            if key in seen: raise ValueError("Duplicate station/interval/metric in user export")
            seen.add(key); selected.append(m)
    if not selected: raise ValueError("No measurements in selected station/time window")
    output.mkdir(parents=True, exist_ok=True)
    files = {"stations.json": [asdict(s) for s in stations], "measurements.json": [m.payload() for m in selected]}
    for name, data in files.items(): (output / name).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    expected = int((upper - lower).total_seconds() / 300)
    manifest = {"schema_version": "uc.empirical.observations.v1", "source_id": source_id, "source_uri": source_uri,
        "source_identity": {"filename": observations.name, "sha256": file_sha256(observations)},
        "metadata_identity": {"filename": station_metadata.name, "sha256": file_sha256(station_metadata)},
        "classification": "user_supplied_field_export_pending_provenance_review", "timezone": timezone_name,
        "timestamp_position": timestamp_position, "interval_semantics": "[start,end)", "period_seconds": 300,
        "units": "Station 5-Minute contract: vehicles/5min, occupancy fraction, speed mph; normalized SI preserves originals",
        "start": start, "end": end, "scanned_rows": rows, "measurement_count": len(selected),
        "expected_intervals_per_station": expected,
        "missing_count_intervals_by_station": {s.station_key: expected - sum(m.station_key == s.station_key and m.metric == "vehicle_count" for m in selected) for s in stations},
        "quality_excluded_count_intervals": sum(m.metric == "vehicle_count" and not m.usable_count for m in selected),
        "redistribution": "User must preserve source access/usage terms; importer does not grant redistribution rights.",
        "files": {n: file_sha256(output / n) for n in files}}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Normalize a bounded official PeMS Station 5-Minute bulk export; no online login.")
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--station-metadata", type=Path, required=True)
    parser.add_argument("--station-ids", nargs="+", required=True)
    parser.add_argument("--start", required=True, help="Offset-aware interval start, inclusive")
    parser.add_argument("--end", required=True, help="Offset-aware interval end, exclusive")
    parser.add_argument("--timezone", default="America/Los_Angeles")
    parser.add_argument("--timestamp-position", choices=("start", "end"), required=True)
    parser.add_argument("--source-uri", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = import_pems(observations=args.observations, station_metadata=args.station_metadata, station_ids=tuple(args.station_ids),
        start=args.start, end=args.end, timezone_name=args.timezone, timestamp_position=args.timestamp_position,
        source_uri=args.source_uri, output=args.output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__": main()
