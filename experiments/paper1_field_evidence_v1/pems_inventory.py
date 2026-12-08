"""Audit the May archive, retaining traffic values only for the requested partition."""
import argparse
from collections import Counter, defaultdict
import csv
import io
import json
import math
import os
from pathlib import Path
from zipfile import ZipFile

from urban_cybernetics.empirical.importers import iter_pems_station_5min
from urban_cybernetics.empirical.model import file_sha256

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("UC_PEMS_INPUT_ROOT", ROOT / "external/empirical"))
HERE = Path(__file__).resolve().parent


def number(value):
    try:
        x = float(value)
        return x if math.isfinite(x) and x >= 0 else None
    except (ValueError,TypeError):
        return None


def audit(days):
    source = DATA/"i210/5minData_201905.zip"
    meta = {r["id"]:r for r in csv.DictReader((DATA/"i210/stationData.csv").open())}
    coverage = defaultdict(set)
    duplicates = Counter()
    inventory_drift = Counter()
    selected, stats = {}, defaultdict(Counter)
    count = 0
    with ZipFile(source) as archive, archive.open("5minData_201905.csv") as compressed:
        for record in csv.DictReader(io.TextIOWrapper(compressed)):
            count += 1
            date, payload = record["timestamp"].split()
            sid = record["station_id"]
            station = meta[sid]
            hour, minute, seconds = map(int,payload.split(":"))
            if not (date.startswith("2019-05-") and 0 <= hour < 24 and 0 <= minute < 60 and minute % 5 == 0 and seconds == 0):
                raise ValueError(f"off-grid time at row {count}")
            bin_index = hour * 12 + minute // 5
            stamp = (date, bin_index)
            if stamp in coverage[sid]:
                duplicates[sid] += 1
            coverage[sid].add(stamp)
            for a,b in (("lane_type","type"),("lanes","lanes"),("name","name"),
                        ("abs_pm","abs_pm"),("latitude","latitude"),("longitude","longitude")):
                if a in {"abs_pm","latitude","longitude"}:
                    same = math.isclose(float(record[a]),float(station[b]),abs_tol=1e-7)
                else:
                    same = record[a] == station[b]
                if not same:
                    inventory_drift[f"{sid}/{a}"]+=1
            if date not in days:
                continue
            flags = [record[f"lane_{j}_observed"] == "1" for j in range(int(station["lanes"]))]
            lane_flows = [number(record[f"lane_{j}_flow"]) for j in range(len(flags))]
            q = number(record["total_flow"])
            quality = all(flags) and number(record["obs_percentage"]) == 100
            strict = quality and q is not None and q.is_integer() and None not in lane_flows and sum(lane_flows)==q
            stats[date,sid]["strict"] += strict
            stats[date,sid]["quality_flags"] += quality
            stats[date,sid]["qualified_station_lane_disagreement"] += quality and None not in lane_flows and q!=sum(lane_flows)
            day_station = selected.setdefault(date,{}).setdefault(sid,[None]*288)
            day_station[bin_index] = {"q":q if strict else None,
                                      "mph":number(record["avg_speed"]) if quality else None,
                                      "occ":number(record["avg_occupancy"]) if quality else None,
                                      "archive_row":count+1}
    cross = {}
    for date in days:
        if date not in {"2019-05-01","2019-05-08"}:
            continue
        path = DATA/"CalTrans"/f"d07_text_station_5min_{date.replace('-', '_')}.txt"
        comparisons = defaultdict(Counter)
        unknown = Counter()
        for _,raw in iter_pems_station_5min(path):
            sid = raw["station_id"]
            if sid not in meta:
                if raw["freeway"] == "210" and raw["direction"] == "E":
                    unknown[sid]+=1
                continue
            h,m,_ = map(int,raw["timestamp"][11:].split(":"))
            item = selected[date][sid][12*h+m//5]
            c = comparisons[sid]
            c["pair_rows"] += 1
            if item["q"] is not None:
                c["archive_qualified"] += 1
                c["exact_count"] += item["q"] == number(raw["total_flow"])
                c["archive_qualified_raw_flag_failure"] += number(raw["obs_percentage"]) != 100 or any(
                    raw[f"lane_{j}_observed"] != "1" for j in range(int(meta[sid]["lanes"])))
            if item["mph"] is not None:
                c["speed_pairs"] += 1
                c["exact_speed"] += item["mph"] == number(raw["avg_speed"])
        cross[date] = {"stations":comparisons,"other_route_210e_stations":dict(unknown),"source_sha256":file_sha256(path)}
    return {"archive_sha256":file_sha256(source),"rows":count,"stations":len(coverage),
            "coverage_by_station":{k:len(v) for k,v in coverage.items()},"duplicates":duplicates,
            "inventory_static_mismatches":inventory_drift, "station_inventory_sha256":file_sha256(DATA/"i210/stationData.csv"),
            "quality":{f"{day}/{sid}":v for (day,sid),v in stats.items()},
            "original_pems_crosswalk":cross,"selected":selected}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("partition",choices=("development","evaluation"))
    parser.add_argument("output",type=Path)
    opt=parser.parse_args()
    lock=json.loads((HERE/"partition.json").read_text())
    key = "development_and_calibration" if opt.partition=="development" else "reserved_evaluation"
    if opt.partition == "evaluation" and not (Path(os.environ.get("UC_PEMS_CALIBRATION_LOCK", HERE/"calibration_lock.json"))).is_file():
        raise ValueError("Freeze the development decision before the reserved observations are read")
    with opt.output.open("x") as out:
        json.dump(audit(lock[key]),out,allow_nan=False)


if __name__=="__main__":
    main()
