# SPDX-License-Identifier: MPL-2.0
"""Compact native tests of first service, steady discharge and a downstream cut."""
import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import statistics

from urban_cybernetics.authority_system import native
from urban_cybernetics.core import Link, Node
from canonical import sending_audit, verify
from benchmark import BOUNDED, LEGACY, city_config, repeated


def chain(lengths, dt, q, *, storage_extra=0, wave=5, free_speed=10):
    links, rates = {}, {}
    for i, (length, capacity) in enumerate(zip(lengths, q, strict=True)):
        name = f"L{i+1}"
        density = capacity * (1/free_speed + 1/wave)
        links[name] = Link(name, length_m=length, lane_count=1, free_flow_speed_mps=free_speed,
                           backward_wave_speed_mps=wave, jam_density_veh_per_km_per_lane=density*1000,
                           capacity_veh_per_hour_per_lane=capacity*3600, tick_duration_seconds=dt,
                           declared_storage_capacity_packets=math.floor(length*density) + (storage_extra if i == 0 else 0))
        rates[name] = capacity*dt
    names = tuple(links)
    nodes = tuple(Node(f"N{i+1}", (a,), (b,)) for i,(a,b) in enumerate(zip(names, names[1:])))
    initial = {name: float(math.ceil(rate)+1) for name,rate in rates.items()}
    return city_config(links, nodes, rates, initial), names, rates, initial


def compare(case, lengths, dt, q, count, ticks, libraries, archive):
    storage_extra = 8 if case == "sustained-open" else 0
    config, route, rates, initial = chain(lengths, dt, q, storage_extra=storage_extra)
    trips = [(f"D{i+1}", 1, route) for i in range(count)]
    declarations = [libraries[0].DemandSpec(*trip) for trip in trips]
    link_objects = config["links"]
    result = {
        "case": case, "dt_s": dt, "ticks": ticks, "lengths_m": lengths, "rates_per_s": q,
        "links": len(route), "requested": count, "storage_control_extra_slots": storage_extra,
        "continuous_free_flow_s": sum(lengths) / 10,
        "grid_free_flow_s": sum(l.free_flow_ticks for l in link_objects.values())*dt,
        "policies": {},
    }
    for policy in (LEGACY, BOUNDED):
        _, events, ids = repeated(config, trips, ticks, policy, "rust", libraries, 2, predeclare=True)
        rows = [dict(zip(("sequence_number", "packet_id", "event_type", "entity_id", "physical_tick"), e)) for e in events]
        independent = verify(rows, declarations, ids, link_objects, rates, initial, ticks, nodes=config["nodes"])
        excess = sending_audit(events, link_objects, rates, ticks, policy)
        exit_ticks = [t for _,_,kind,_,t in events if kind == "completed"]
        transfer_ticks = [t for _,_,kind,l,t in events if kind == "link_exit" and l == route[0]]
        entry_tick = next(t for _,_,kind,_,t in events if kind == "link_entry")
        cut = ticks//2
        waits = {l: [] for l in route}
        starts = {}
        for _,pid,kind,l,t in events:
            if kind == "link_entry":
                starts[pid,l] = t
            elif kind == "link_exit":
                waits[l].append(t-starts.pop((pid,l))-link_objects[l].free_flow_ticks)
        result["policies"][policy] = {
            "independent": independent, "deterministic_exact": True,
            "first_journey_s": (exit_ticks[0]-entry_tick)*dt if exit_ticks else None,
            "second_half_sink_rate_per_s": sum(t>cut for t in exit_ticks)/((ticks-cut)*dt),
            "second_half_first_link_rate_per_s": sum(t>cut for t in transfer_ticks)/((ticks-cut)*dt),
            "mean_completed_link_wait_ticks": {l: statistics.fmean(v) if v else None for l,v in waits.items()},
            "open_interval_max_excess": excess,
        }
        archive[f"{case}.{policy}"] = {"links": {n: asdict(l) for n,l in link_objects.items()},
                                       "nodes": [asdict(n) for n in config["nodes"]],
                                       "sending_rates": rates, "receiving_rates": rates, "initial": initial, "ticks": ticks,
                                       "trips": trips, "packet_demands": ids, "events": events}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("open_library", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    bridge = native.load()
    libraries = (bridge, bridge.load_library(str(native.library_path())),
                 bridge.load_library(str(args.open_library)), "ltm_corrected_v1")
    cases = [(f"1.2km-{n}links-dt{dt}", [1200/n]*n, dt, [.4]*n, 1, int(250/dt))
             for n,dt in [(1,1),(4,1),(12,1),(24,1),(12,.5),(12,2),(24,2)]]
    cases += [("2.4km-12links", [200]*12, 1, [.4]*12, 1, 350),
              ("1.2km-12links-low-capacity", [100]*12, 1, [.27]*12, 1, 250),
              ("sustained-open", [100], 1, [.4], 400, 500),
              ("sustained-receiving-limited", [100,100], 1, [.75,.25], 400, 500)]
    archive = {}
    report = [compare(*case, libraries, archive) for case in cases]
    import gzip
    (args.output/"methods.json").write_text(json.dumps(report, indent=2)+"\n")
    (args.output/"methods-events.json.gz").write_bytes(gzip.compress(json.dumps(archive, separators=(",",":")).encode(), mtime=0))


if __name__ == "__main__":
    main()
