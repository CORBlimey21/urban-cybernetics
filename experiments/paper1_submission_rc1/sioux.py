# SPDX-License-Identifier: MPL-2.0
"""Fresh-process Sioux Falls population ladder with equal workload boundaries."""
import argparse
from collections import Counter
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import sys
import time

from urban_cybernetics.authority_system import native
from urban_cybernetics.benchmarks.sioux_falls import SIOUX_FALLS_NET_PATH, SIOUX_FALLS_TRIPS_PATH
from urban_cybernetics.canonical_validation.sioux_falls_physical_profile import build_sioux_falls_uc_default_physical_profile
from urban_cybernetics.demand import FixedDepartureSchedule, load_sioux_falls_demand_manifest, resolve_demand_routes
from urban_cybernetics.extensions.city_scale_v2 import CityScaleSummaryMovementAllocator, CityScaleV2LoadingEngine
from urban_cybernetics.topology.sioux_falls import load_sioux_falls_topology
from canonical import sending_audit, verify
from benchmark import city_config, LEGACY

DT = 60.0
TICKS = 180


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def peak_mib():
    scale = 1 if platform.system() == "Darwin" else 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale / 1048576


def worker(population, output):
    start = time.perf_counter()
    bridge = native.load()
    input_dir = Path(os.environ.get("UC_SIOUX_FALLS_INPUT_DIR", SIOUX_FALLS_NET_PATH.parent))
    network, trips = (input_dir / item.name for item in (SIOUX_FALLS_NET_PATH, SIOUX_FALLS_TRIPS_PATH))
    topology = load_sioux_falls_topology(network)
    profile = build_sioux_falls_uc_default_physical_profile(topology=topology)
    manifest = load_sioux_falls_demand_manifest(
        trips_path=trips, topology=topology, departure_schedule=FixedDepartureSchedule(departure_tick=1),
    )
    resolved = resolve_demand_routes(manifest, topology)
    denominator = manifest.total_declared_quantity_packets
    counts, remainders = {}, {}
    for item in manifest.declarations:
        counts[item.demand_id], remainders[item.demand_id] = divmod(item.quantity_packets * population, denominator)
    for name in sorted(counts, key=lambda x: (-remainders[x], x))[:population-sum(counts.values())]:
        counts[name] += 1
    demands = [bridge.DemandSpec(f"{name}:{i+1}", 1, resolved.route_by_demand_id[name].ordered_link_ids)
               for name in sorted(counts) for i in range(counts[name])]
    assert len(demands) == population
    links = profile.as_loading_links(tick_duration_seconds=DT)
    nodes = topology.as_loading_nodes()
    rates = profile.parity_capacity_rates_by_link(tick_duration_seconds=DT)
    initial = dict.fromkeys(links, 0.0)
    config = city_config(links, nodes, rates, initial)
    config["node_transfer_policy"] = CityScaleSummaryMovementAllocator(nodes)
    reference = CityScaleV2LoadingEngine(**config)
    before_native = time.perf_counter()
    with bridge.SemanticCityRun(reference, library=str(native.library_path()), semantic_profile="ltm_corrected_v1") as run:
        run.start()
        for demand in demands:
            run.submit(demand)
        before_step = time.perf_counter()
        run.advance(TICKS)
        stepped = time.perf_counter()
        rss_physical = peak_mib()
        events = run.events()
        native_event_count = run.city_summary()["canonical_events_observed"]
        identity = {}
        for index, demand in enumerate(demands):
            packet = run.lib.np_demand_packet(run._engine, index)
            if packet != 2**32-1:
                identity[f"P{packet+1}"] = demand.demand_id
    assert native_event_count == len(events)
    archive = output.with_suffix(".jsonl.gz")
    with archive.open("wb") as target, gzip.GzipFile(fileobj=target, mode="wb", compresslevel=3, mtime=0, filename="") as stream:
        stream.write((json.dumps({"demand_manifest": manifest.manifest_hash, "packet_demands": identity,
                                  "offered": [list((x.demand_id, x.departure, x.route)) for x in demands]},
                                 separators=(",", ":")) + "\n").encode())
        for event in events:
            stream.write((json.dumps(event, separators=(",", ":")) + "\n").encode())
    checksum = digest(archive)
    exported = time.perf_counter()
    rss_export = peak_mib()
    counts = Counter(event[2] for event in events)
    deltas = Counter()
    for _, _, kind, _, tick in events:
        deltas[tick] += (kind == "instantiated") - (kind == "completed")
    active = maximum = 0
    for tick in range(TICKS+1):
        active += deltas[tick]
        assert active >= 0
        maximum = max(maximum, active)
    rows = [dict(zip(("sequence_number", "packet_id", "event_type", "entity_id", "physical_tick"), e)) for e in events]
    final = verify(rows, demands, identity, links, rates, initial, TICKS, nodes=nodes)
    del rows
    sending_audit(events, links, rates, TICKS, LEGACY)
    final.update(peak_end_tick_active=maximum, transfers=counts["link_exit"]-counts["completed"])
    output.write_text(json.dumps({
        "requested": population, "horizon_ticks": TICKS, "timestep_s": DT,
        "final": final, "history_sha256": checksum,
        "network_sha256": digest(network), "od_sha256": digest(trips),
        "profile_sha256": profile.profile_hash, "demand_manifest_sha256": manifest.manifest_hash,
        "source_revision": (subprocess.check_output(["git","rev-parse","HEAD"], cwd=native.ROOT, text=True).strip() if (native.ROOT / ".git").exists() else None),
        "native": native.status(), "python": platform.python_version(),
        "physical_s": stepped-before_step, "setup_and_dispatch_s": before_step-before_native,
        "input_preparation_s": before_native-start, "end_to_end_s": exported-start,
        "audit_s": time.perf_counter()-exported,
        "process_peak_at_evolution_mib": rss_physical, "process_peak_through_export_mib": rss_export,
    }, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--worker", type=int)
    args = parser.parse_args()
    if args.worker:
        worker(args.worker, args.output)
        return
    args.output.mkdir(parents=True, exist_ok=False)
    for pop in (10000, 50000, 100000, 200000):
        for repetition in (1, 2):
            out = args.output / f"{pop}-{repetition}.json"
            subprocess.run([sys.executable, "-B", __file__, str(out), "--worker", str(pop)], check=True)
            print(out.name, flush=True)
        a,b = [json.loads((args.output / f"{pop}-{n}.json").read_text()) for n in (1,2)]
        assert a["history_sha256"] == b["history_sha256"] and a["final"] == b["final"]


if __name__ == "__main__":
    main()
