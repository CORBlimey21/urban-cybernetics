"""Offline audit of a single-day bulk export and a secondary archive.

Byte identity and equality of common fields establish correspondence, not
independent observations or a complete processing history. Never fills gaps.
"""
from collections import Counter
from datetime import datetime
import math
from pathlib import Path

from .importers import iter_nchrp_rows, iter_pems_station_5min
from .model import file_sha256


def audit_day(path: Path, *, day: str, station_ids: set[str]):
    date = datetime.strptime(day, "%Y-%m-%d").strftime("%m/%d/%Y")
    masks, duplicates, scopes, selected = {}, Counter(), {}, {}
    observed, missing, invalid, widths = Counter(), Counter(), Counter(), Counter()
    selected_quality = {}
    total = 0
    for line, row in iter_pems_station_5min(path):
        stamp, sid = row["timestamp"], row["station_id"]
        if len(stamp) != 19 or stamp[:10] != date:
            raise ValueError(f"Unexpected date or timestamp at {path.name}:{line}")
        hour, minute, second = map(int, stamp[11:].split(":"))
        if not (0 <= hour < 24 and 0 <= minute < 60 and minute % 5 == 0 and second == 0):
            raise ValueError(f"Off-grid timestamp at {path.name}:{line}")
        scope = tuple(row[k] for k in ("district", "freeway", "direction", "lane_type"))
        if sid in scopes and scopes[sid] != scope:
            raise ValueError(f"Changing station scope: {sid}")
        scopes[sid] = scope
        bit = 1 << (hour * 12 + minute // 5)
        duplicates[sid] += bool(masks.get(sid, 0) & bit)
        masks[sid] = masks.get(sid, 0) | bit
        total += 1
        observed[row["obs_percentage"]] += 1
        widths[sum(k.endswith("_observed") for k in row)] += 1
        for metric in ("total_flow", "avg_occupancy", "avg_speed", "obs_percentage"):
            text = row[metric]
            if text == "":
                missing[metric] += 1
                continue
            try:
                value = float(text)
                bad = not math.isfinite(value) or value < 0
                bad |= metric == "total_flow" and not value.is_integer()
                bad |= metric == "avg_occupancy" and value > 1
                bad |= metric == "obs_percentage" and value > 100
            except ValueError:
                bad = True
            invalid[metric] += bad
        if sid in station_ids:
            key = (sid, f"{day} {stamp[11:]}")
            if key in selected:
                raise ValueError(f"Duplicate selected station interval: {key}")
            selected[key] = {**row, "source_row": f"{path.name}:{line}"}
            quality = selected_quality.setdefault(sid, {"observed_percentage_histogram": Counter(), "missing_values": Counter(), "total_reported_vehicles": 0.})
            quality["observed_percentage_histogram"][row["obs_percentage"]] += 1
            for field in ("total_flow", "avg_occupancy", "avg_speed"):
                quality["missing_values"][field] += row[field] == ""
            try:
                value = float(row["total_flow"])
                if math.isfinite(value) and value >= 0:
                    quality["total_reported_vehicles"] += value
            except ValueError:
                pass
    stations = {}
    for sid, mask in masks.items():
        stations[sid] = {"scope": scopes[sid], "intervals": mask.bit_count(),
            "duplicates": duplicates[sid], "absent_intervals": [f"{day} {i // 12:02d}:{i % 12 * 5:02d}:00" for i in range(288) if not mask & (1 << i)]}
    audit = {"filename": path.name, "sha256": file_sha256(path), "bytes": path.stat().st_size,
        "day": day, "rows": total, "station_count": len(masks), "period_seconds": 300,
        "timestamp_zone_assumption": "America/Los_Angeles", "timestamp_position_assumption": "start",
        "expected_intervals_per_present_station": 288, "absent_station_intervals": sum(288 - v.bit_count() for v in masks.values()),
        "duplicate_station_intervals": sum(duplicates.values()), "missing_values": dict(missing), "invalid_values": dict(invalid),
        "observed_percentage_histogram": dict(observed), "lane_block_count_histogram": dict(widths),
        "stations": stations, "selected_station_quality": selected_quality,
        "coverage_limit": "Completeness is relative to present station IDs; no primary station inventory was supplied, so absent stations cannot be ruled out."}
    return audit, selected


def equivalent(left: str, right: str):
    """Formatting differences are not value differences; blanks stay distinct."""
    if left == right:
        return True
    if left == "" or right == "":
        return False
    try:
        return float(left) == float(right)
    except ValueError:
        return False


def compare_secondary(path: Path, selected: dict, *, days: set[str]):
    seen, differences, matches = set(), Counter(), Counter()
    subresolution, material, maximum_difference = Counter(), Counter(), {}
    examples = []
    fields = ("lane_type", "obs_percentage", "total_flow", "avg_occupancy", "avg_speed")
    for row in iter_nchrp_rows(path):
        if row["timestamp"][:10] not in days:
            continue
        key = row["station_id"], row["timestamp"]
        if key not in selected:
            continue
        if key in seen:
            raise ValueError("Duplicate secondary station interval")
        seen.add(key)
        original = selected[key]
        common = fields + tuple(k for k in row if k.startswith("lane_") and k in original)
        for field in common:
            if equivalent(original[field], row[field]):
                matches[field] += 1
            else:
                differences[field] += 1
                try:
                    delta = abs(float(original[field]) - float(row[field]))
                except ValueError:
                    delta = math.inf
                if math.isfinite(delta):
                    maximum_difference[field] = max(maximum_difference.get(field, 0.), delta)
                if delta <= 1e-12:
                    subresolution[field] += 1
                else:
                    material[field] += 1
                if len(examples) < 20:
                    examples.append({"station_id": key[0], "timestamp": key[1], "field": field,
                        "primary": original[field], "secondary": row[field], "primary_row": original["source_row"]})
    absent = sorted(set(selected) - seen)
    return {"secondary_filename": path.name, "secondary_sha256": file_sha256(path),
        "primary_selected_rows": len(selected), "paired_rows": len(seen),
        "absent_secondary_rows": len(absent), "absent_secondary_examples": absent[:20],
        "equal_common_values_by_field": dict(matches), "different_common_values_by_field": dict(differences),
        "numeric_difference_tolerance_raw_units": 1e-12,
        "differences_within_numeric_tolerance_by_field": dict(subresolution),
        "differences_exceeding_numeric_tolerance_by_field": dict(material),
        "maximum_absolute_numeric_difference_by_field": maximum_difference,
        "difference_examples": examples,
        "interpretation": "Paired records are alternative representations of the same station/time observations, never independent validation measurements. Metadata and dropped fields require separate provenance."}
