# SPDX-License-Identifier: MPL-2.0
"""Run the corrected Rust canonical cases with independently folded histories."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from dataclasses import asdict
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import statistics
import sys

from urban_cybernetics.authority_system import native
from urban_cybernetics.canonical_validation.desouza_figure8 import (
    FIGURE8_SEEDS, figure8_route_sequence,
)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bounded_open_sending_v1"))
from benchmark import BOUNDED, LEGACY, audit, canonical_case, fold, repeated, scoreboard
sys.path.insert(0, str(HERE.parent / "paper1_corrected_rust_comparison_v1"))
from archive_audit import verify


from abmmeso_upstream import UPSTREAM_COMMIT, curves as reference_curves, models


def lag_diagnostic(model, key, rows, end, dt, policies):
    target = reference_curves(model, key, rows, end, dt, ceil_lag=True)
    return {
        "reference_curves":target,
        "against_ceil_lag_reference": {p:scoreboard(v["curves"],target) for p,v in policies.items()},
    }


def read_csv(value):
    return list(csv.DictReader(io.StringIO(value)))


def make_trips(rows, dt):
    trips = []
    for row in rows:
        origin = row["origin"]
        route = tuple("L" + index for index in row["route"].split("-")) if row["route"] else ("L" + origin, "L3")
        # ABMMeso samples an update at t on cumulative row t + dt.
        tick = 1 + math.ceil(float(row["start_s"]) / dt - 1e-10)
        trips.append((f'{origin}:{row["trip_id"]}', tick, route))
    return sorted(trips, key=lambda row: row[1])


def sending_audit(events, links, rates, ticks, policy, *, exposed=None):
    """Build eligibility from link-entry and exit events; no native counters."""
    changes = defaultdict(list)
    for _, pid, kind, link, tick in events:
        if kind in {"link_entry", "link_exit"}:
            changes[tick, link].append((pid, kind))
    max_slack = {}
    for link, config in links.items():
        rate = rates[link]
        use_open = policy == BOUNDED and 0 < rate < 1
        balance = float(use_open)
        active = {}
        # Prefix of cumulative exits minus accrueable service, relative to its
        # running minimum. For open links this tests all contiguous intervals.
        prefix = minimum = peak = 0.0
        for pid, kind in changes[0, link]:
            assert kind == "link_entry"
            active[pid] = 0
        for tick in range(1, ticks + 1):
            eligible = any(tick - entry >= config.free_flow_ticks for entry in active.values())
            exits = sum(kind == "link_exit" for _, kind in changes[tick, link])
            if use_open:
                available = balance + rate
                if 1 - min(1e-15, rate * 1e-8) <= available < 1:
                    available = 1.0
                slots = int(eligible and available >= 1)
                assert exits <= slots, (link, tick, exits, balance)
                balance = min(1.0, available - exits)
                prefix += exits - rate
                minimum = min(minimum, prefix)
                peak = max(peak, prefix - minimum)
                assert peak <= 1 + 1e-9, (link, tick, peak)
            else:
                available = balance + (rate if eligible else 0)
                slots = math.floor(available)
                assert exits <= slots, (link, tick, exits, available)
                balance = available - slots
            if exposed is not None:
                exposed[link,tick] = min(slots,sum(tick-entry >= config.free_flow_ticks for entry in active.values()))
            for pid, kind in changes[tick, link]:
                if kind == "link_entry":
                    assert pid not in active
                    active[pid] = tick
                else:
                    assert tick - active.pop(pid) >= config.free_flow_ticks
        max_slack[link] = peak if use_open else None
    return max_slack


def merge_audit(events, exposed, links, nodes, rates, initial, ticks):
    """Independently verify service choice for the unregulated two-input merge."""
    node, = nodes
    movements = node.junction_spec.movement_specs
    names = tuple(m.upstream_link_id for m in movements)
    weights = {m.upstream_link_id:m.priority_weight for m in movements}
    assert set(names) == {"L1","L2"} and all(m.downstream_link_id=="L3" for m in movements)
    out = Counter((link,tick) for _,_,kind,link,tick in events if kind=="link_exit")
    entry = Counter(tick for _,_,kind,link,tick in events if kind=="link_entry" and link=="L3")
    exit_ticks = [tick for _,_,kind,link,tick in events if kind=="link_exit" and link=="L3"]
    rate,credit,entered = rates["L3"],initial["L3"],0
    link = links["L3"]
    lag = max(1,math.ceil(link.length_m/link.backward_wave_speed_mps/link.tick_duration_seconds))
    deficit = dict.fromkeys(names,0.0)
    competitive = Counter()
    for tick in range(1,ticks+1):
        vacancy = link.declared_storage_capacity_packets+bisect_right(exit_ticks,tick-lag)-entered
        slots = min(vacancy,math.floor(credit))
        available = {name:exposed[name,tick] for name in names if exposed[name,tick]}
        allocated = Counter()
        constrained = len(available)==2 and 0<slots<sum(available.values())
        if slots and available:
            weight_total = sum(weights[name] for name in available)
            for name in available:
                deficit[name] += weights[name]/weight_total*slots
            for _ in range(slots):
                candidates = [name for name in names if available.get(name,0)>allocated[name]]
                if not candidates:
                    break
                chosen = max(candidates,key=deficit.__getitem__)
                allocated[chosen]+=1
                deficit[chosen]-=1
        assert all(allocated[n]==out[n,tick] for n in names), ("merge priority",tick,allocated)
        if constrained:
            competitive.update(allocated)
        assert sum(allocated.values())==entry[tick]
        entered += entry[tick]
        credit = min(credit+rate-entry[tick],math.ceil(rate)+1)
    return {"verified_ticks":ticks,"transfers_on_paired_supply_constrained_ticks":dict(competitive)}


def evidence(key, kwargs, trips, ticks, dt, policies, libraries, reference, output):
    links, nodes = kwargs["links"], kwargs["nodes"]
    rates = dict(kwargs["gate_aware_fractional_service_config"].continuous_capacity_by_link)
    # All notebook constructors set initial_capacity=0 for both directions.
    initial = dict.fromkeys(links, 0.0)
    kwargs = {**kwargs, "parity_initial_receiving_credit_by_link": initial}
    declarations = [libraries[0].DemandSpec(*trip) for trip in trips]
    result = {
        "dt_s": dt, "horizon_s": dt * ticks, "declared": len(trips),
        "link_config": {name: asdict(link) for name, link in links.items()},
        "junctions": [asdict(node) for node in nodes],
        "initial_receiving_credit": initial, "rate": rates, "policies": {},
    }
    fields = [f"{kind}{name[1:]}" for name in links for kind in ("F", "G", "N")]
    for policy in policies:
        _, events, identity = repeated(kwargs, trips, ticks, policy, "rust", libraries, 2, predeclare=True)
        rows = [dict(zip(("sequence_number", "packet_id", "event_type", "entity_id", "physical_tick"), e)) for e in events]
        independent = verify(rows, declarations, identity, links, rates, initial, ticks, nodes=nodes)
        exposed = {} if key.startswith("merge") else None
        sends = sending_audit(events, links, rates, ticks, policy, exposed=exposed)
        merge = merge_audit(events, exposed, links, nodes, rates, initial, ticks) if exposed is not None else None
        curves = fold(events, fields, ticks)
        if key.startswith("merge"):
            assert all(a + b == c for a, b, c in zip(curves["G1"], curves["G2"], curves["F3"]))
        elif len(links) == 3:
            assert all(a == b + c for a, b, c in zip(curves["G1"], curves["F2"], curves["F3"]))
        else:
            assert curves["G1"] == curves["F2"]
        result["policies"][policy] = {
            **audit(trips, events, identity, dt), "independent": independent,
            "deterministic_exact": True, "open_interval_max_excess": sends, "merge_allocation_audit": merge,
            "curves": curves, "peak_storage": {k: max(v) for k, v in curves.items() if k.startswith("N")},
        }
        if reference:
            result["policies"][policy]["cumulative"] = scoreboard(curves, reference)
            flow = lambda series: {k: [b-a for a,b in zip(v,v[1:])] for k,v in series.items() if not k.startswith("N")}
            result["policies"][policy]["per_step"] = scoreboard(flow(curves), flow(reference))
        path = output / f"{key}.{policy}.json.gz"
        body = json.dumps({"demands": trips, "packet_demands": identity, "events": rows}, separators=(",", ":"))
        path.write_bytes(gzip.compress(body.encode(), mtime=0))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference_inputs", type=Path)
    parser.add_argument("--abmmeso", type=Path, required=True, help="Clean pinned upstream checkout")
    parser.add_argument("open_library", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    event_dir = args.output / "events"
    event_dir.mkdir()
    raw = args.reference_inputs.read_bytes()
    reference_id = hashlib.sha256(raw).hexdigest()
    if reference_id != "d4ecdce8dfe893bd3c9032f41cf3bc6d682a09ad8a94a6bfe39117fc1277ece2":
        raise ValueError("Reference export differs from the frozen benchmark inputs")
    inputs = json.loads(raw)
    reference, trip_data = inputs["cumulative_csv"], inputs["trip_csv"]
    abmmeso = models(args.abmmeso)
    bridge = native.load()
    libraries = (bridge, bridge.load_library(str(native.library_path())),
                 bridge.load_library(str(args.open_library)), "ltm_corrected_v1")
    report = {"reference_inputs_sha256": reference_id, "abmmeso_commit": UPSTREAM_COMMIT,
              "baseline": native.status()["library_sha256"],
              "open_library": hashlib.sha256(args.open_library.read_bytes()).hexdigest(),
              "reference": "Supplied discrete reference, independently replayed using pinned public ABMMeso modules.",
              "cases": {}, "stochastic": {}}
    for key, raw_series in sorted(reference.items()):
        dt = int(key[-1])
        kwargs, old_trips, ticks = canonical_case(key, dt)
        rows = read_csv(raw_series)
        assert [int(r["time_s"]) for r in rows] == list(range(0, (ticks + 1) * dt, dt))
        target = {k: [int(row[k]) for row in rows] for k in rows[0] if k != "time_s"}
        trip_rows = read_csv(trip_data[key])
        regenerated = reference_curves(abmmeso, key, trip_rows, ticks * dt, dt)
        if regenerated != target:
            raise ValueError(f"Public ABMMeso does not reproduce the supplied curves for {key}")
        trips = make_trips(trip_rows, dt)
        assert len(trips) == len(old_trips)
        report["cases"][key] = evidence(key, kwargs, trips, ticks, dt, (LEGACY, BOUNDED), libraries, target, event_dir)
        report["cases"][key]["reference_csv_sha256"] = hashlib.sha256(raw_series.encode()).hexdigest()
        report["cases"][key]["trip_csv_sha256"] = hashlib.sha256(trip_data[key].encode()).hexdigest()
        report["cases"][key]["reference_curves"] = target
        case = report["cases"][key]
        if dt > 1:
            case["lag_diagnostic"] = lag_diagnostic(abmmeso,key,trip_rows,ticks*dt,dt,case["policies"])
        print(key, flush=True)
    kwargs, _, ticks = canonical_case("diverge_dt1", 1)
    stochastic_rows = read_csv(trip_data["diverge_dt1"])
    trips = make_trips(stochastic_rows, 1)
    for seed in FIGURE8_SEEDS:
        route = figure8_route_sequence(seed)
        draw = [(name, tick, ("L1", branch)) for (name, tick, _), branch in zip(trips, route, strict=True)]
        target = reference_curves(abmmeso, "diverge_dt1", stochastic_rows, ticks, 1, routes=route)
        result = evidence(f"stochastic-{seed:03d}", kwargs, draw, ticks, 1, (LEGACY,), libraries, target, event_dir)
        report["stochastic"][seed] = result["policies"][LEGACY]
        report["stochastic"][seed]["abmmeso_curves"] = target
        report["stochastic"][seed]["offered_branch_2"] = route.count("L2")
    det = report["cases"]["diverge_dt1"]["policies"][LEGACY]["curves"]
    report["stochastic_summary"] = {}
    for field in ("G1", "F2", "F3"):
        samples = [v["curves"][field] for v in report["stochastic"].values()]
        reference_samples = [v["abmmeso_curves"][field] for v in report["stochastic"].values()]
        ending = [v[-1] for v in samples]
        mean = [statistics.fmean(col) for col in zip(*samples)]
        report["stochastic_summary"][field] = {
            "paired_rmse": math.sqrt(statistics.fmean(
                (x-y)**2 for a,b in zip(samples, reference_samples) for x,y in zip(a,b))),
            "reference_mean": [statistics.fmean(col) for col in zip(*reference_samples)],
            "mean": mean, "min": list(map(min, zip(*samples))), "max": list(map(max, zip(*samples))),
            "end_range": [min(ending), max(ending)], "end_sd": statistics.stdev(ending),
            "mean_rmse_to_corrected_deterministic": math.sqrt(statistics.fmean((a-b)**2 for a,b in zip(mean, det[field]))),
        }
    (args.output / "canonical.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
