# SPDX-License-Identifier: MPL-2.0
"""Conditional corridor fixture and field evaluation through corrected Rust.

PeMS consumes audited, normalised station counts. I-24 consumes provider tracks
in normalised, directed metres. Only declared entry observations reach Rust.
"""
import argparse
from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta
import hashlib
import json
import math
from pathlib import Path
import statistics

from urban_cybernetics.authority_system import native
from urban_cybernetics.core import Event, EventType, Link, Node
from urban_cybernetics.empirical.comparison import compare_counts, count_departures, error_metrics
from urban_cybernetics.empirical.importers import read_measurement
from urban_cybernetics.empirical.model import DetectorMapping, Measurement, aware, digest
from urban_cybernetics.extensions.city_scale_v2 import CityScaleSummaryMovementAllocator, CityScaleV2LoadingEngine
from canonical import sending_audit, verify
from benchmark import city_config, LEGACY


def envelope(plan):
    origin, dt, ticks = plan["origin"], plan["dt_s"], plan["ticks"]
    if not math.isfinite(dt) or dt <= 0 or type(ticks) is not int or ticks < 1:
        raise ValueError("Invalid simulation time basis")
    start = aware(origin)
    return start, start + timedelta(seconds=ticks * dt), dt, ticks


def compile_network(plan):
    _, _, dt, _ = envelope(plan)
    links = {k: Link(k, tick_duration_seconds=dt, **v) for k,v in plan["links"].items()}
    nodes = tuple(Node(n["id"], tuple(n["incoming"]), tuple(n["outgoing"]),
                       merge_priorities=tuple(tuple(p) for p in n.get("priorities", ()))) for n in plan["junctions"])
    rates = {k: v.capacity_veh_per_hour_per_lane * v.lane_count * dt/3600 for k,v in links.items()}
    initial = dict.fromkeys(links, 0.0)
    config = city_config(links, nodes, rates, initial)
    config["node_transfer_policy"] = CityScaleSummaryMovementAllocator(nodes)
    return config, rates, initial


def evolve(plan, demand):
    config, rates, initial = compile_network(plan)
    _, _, _, ticks = envelope(plan)
    bridge = native.load()
    specs = [bridge.DemandSpec(name, tick, tuple(route)) for name,tick,route in sorted(demand,key=lambda x:(x[1],x[0]))]
    if any(d.departure < 1 or d.departure > ticks for d in specs):
        raise ValueError("Use a positive-tick warm-up and a complete declared forcing window")
    with bridge.SemanticCityRun(CityScaleV2LoadingEngine(**config), library=str(native.library_path()),
                                semantic_profile="ltm_corrected_v1") as engine:
        engine.start()
        for spec in specs:
            engine.submit(spec)
        engine.advance(ticks)
        rows = engine.events()
        identity = {pid: data["demand"] for pid,data in engine.snapshot()["packets"].items()}
    keys = ("sequence_number", "packet_id", "event_type", "entity_id", "physical_tick")
    audited = verify([dict(zip(keys, row)) for row in rows], specs, identity, config["links"],
                     rates, initial, ticks, nodes=config["nodes"])
    sending_audit(rows, config["links"], rates, ticks, LEGACY)
    events = tuple(Event(packet_id=p, event_type=EventType(k), entity_id=l,
                         physical_tick=t, sequence_number=i) for i,p,k,l,t in rows)
    return events, rows, identity, audited


def check_partition(plan, lock):
    key, role = plan["window_id"], plan["role"]
    if lock["windows"].get(key) != role or role not in ("calibration", "held_out", "infrastructure"):
        raise ValueError("Window and role must be designated in advance")
    if set(lock["windows"].values()) - {"calibration", "held_out", "infrastructure"}:
        raise ValueError("Invalid partition role")
    physical = {k:plan[k] for k in ("links","junctions","dt_s","outlet_evidence")}
    if digest(physical) != lock["physical_sha256"]:
        raise ValueError("Physical profile differs from lock")
    if role == "held_out":
        recorded = lock.get("calibration_run_sha256", "")
        if len(recorded) != 64 or any(c not in "0123456789abcdef" for c in recorded):
            raise ValueError("A held-out run needs a recorded frozen calibration decision")
        operators = {k:plan[k] for k in ("detectors","cuts_m","routes","virtual_detectors",
                                        "max_gap_s","target_bin_s","density_cells") if k in plan}
        if digest(operators) != lock.get("operators_sha256"):
            raise ValueError("Detector, route or scoring definitions differ from the lock")
    if not plan["outlet_evidence"].strip():
        raise ValueError("Document why the represented outlet supply is justified")
    start, end, _, _ = envelope(plan)
    if not start <= aware(plan["score_from"]) < end:
        raise ValueError("Score origin must lie inside the simulation window")
    if "windows_utc" in lock:
        spans = [(aware(a),aware(b),window) for window,(a,b) in lock["windows_utc"].items()]
        if any(a>=b for a,b,_ in spans) or any(b>c for (a,b,_),(c,d,_) in zip(sorted(spans),sorted(spans)[1:])):
            raise ValueError("Locked windows overlap or have an invalid duration")
        if (start,end,key) not in spans:
            raise ValueError("Run differs from the locked time interval")
    elif role != "infrastructure":
        raise ValueError("Field runs require disjoint predeclared absolute windows")


def pems(plan, source):
    start,end,dt,ticks = envelope(plan)
    observations = tuple(read_measurement(row) for row in source["measurements"])
    mapping = plan["detectors"]
    by_station = defaultdict(list)
    for row in observations:
        if row.metric == "vehicle_count":
            by_station[row.station_key].append(row)
    demand, ingress = [], set()
    for detector in mapping:
        if detector["role"] != "forcing":
            continue
        key = detector["station"]
        route = tuple(detector["route"])
        ingress.add(route[0])
        ms = sorted(by_station[key], key=lambda v:aware(v.start))
        if not ms or aware(ms[0].start) != start or aware(ms[-1].end) != end:
            raise ValueError(f"Forcing series {key} must cover the entire run")
        if any(aware(a.end) != aware(b.start) for a,b in zip(ms,ms[1:])):
            raise ValueError(f"Forcing series {key} has a missing interval")
        # Make tick zero an unobserved, empty bootstrap. Preserve observed bin
        # membership when discretising every individual in that bin.
        for value in count_departures(ms, origin=plan["origin"], dt=dt, route=route):
            if value.departure_tick == 0 and dt >= (aware(ms[0].end)-start).total_seconds():
                raise ValueError("First forcing bin has no physical tick after bootstrap")
            demand.append((value.demand_id,max(1,value.departure_tick),route))
    if not demand or len({d["station"] for d in mapping}) != len(mapping):
        raise ValueError("Expected distinct detector roles and non-empty forcing")
    for d in mapping:
        if d["role"] != "forcing" and d.get("event") == "LINK_ENTRY" and d.get("link") in ingress:
            raise ValueError("Target maps to a forced model boundary")
    events, rows, identity, audits = evolve(plan, demand)
    results = {}
    network, _, _ = compile_network(plan)
    geometry_id = digest({"links":plan["links"],"junctions":plan["junctions"]})
    for d in mapping:
        if d["role"] == "forcing":
            continue
        if d["role"] != "target":
            raise ValueError("Unknown detector role")
        config = DetectorMapping(d["station"], geometry_id, d["link"], d["event"],
                                 d["status"], d["evidence"], d["lane_scope"], d["location_semantics"])
        ms = [m for m in by_station[d["station"]] if aware(m.start) >= aware(plan["score_from"])]
        comparison = compare_counts(
            measurements=tuple(ms), mapping=config, topology_hash=geometry_id, link_ids=tuple(plan["links"]),
            events=events, origin=plan["origin"], dt=dt, final_tick=ticks,
            role="held_out" if plan["role"]=="held_out" else "calibration",
            boundary_status=plan["boundary_status"], provenance_status=plan["provenance_status"])
        cumulative = []
        observed_total = predicted_total = 0
        for row in sorted(comparison["pairs"],key=lambda m:aware(m["start"])):
            observed_total += row["observed"]
            predicted_total += row["simulated"]
            cumulative.append({"time":row["end"],"observed":observed_total,"simulated":predicted_total})
        comparison["cumulative_over_matched_bins"] = cumulative
        free_flow = []
        for _, tick, route in demand:
            if d["link"] in route:
                index = route.index(d["link"]) + int(d["event"] == "LINK_EXIT")
                free_flow.append(start + timedelta(seconds=dt*(tick+sum(network["links"][l].free_flow_ticks for l in route[:index]))))
        comparison["free_flow_baseline_metrics"] = error_metrics([
            {"observed":r["observed"], "simulated":sum(aware(r["start"]) <= t < aware(r["end"]) for t in free_flow)}
            for r in comparison["pairs"]])
        comparison["source_speed_context"] = [
            {"start":m.start,"end":m.end,"value":m.value,"unit":m.unit,"quality":m.quality}
            for m in observations if m.station_key==d["station"] and m.metric=="speed"
            and aware(m.start) >= aware(plan["score_from"])]
        results[d["station"]] = comparison
    return {"targets":results,"independent_physical_audit":audits,"history":rows,"packet_demands":identity}


def trajectory_crossings(track, cuts, max_gap):
    times, positions = track["time_s"], track["station_m"]
    if len(times) != len(positions) or not all(math.isfinite(a) for a in times+positions):
        raise ValueError("Track requires paired finite position and time vectors")
    if any(b<=a for a,b in zip(times,times[1:])):
        raise ValueError("Track times must increase strictly")
    result, ambiguous = {}, set()
    for t0,t1,x0,x1 in zip(times,times[1:],positions,positions[1:]):
        if x1 <= x0:
            continue
        for name,cut in cuts.items():
            if x0 < cut <= x1:
                if t1-t0 > max_gap or name in result:
                    ambiguous.add(name)
                else:
                    result[name] = t0+(t1-t0)*(cut-x0)/(x1-x0)
    return {key:v for key,v in result.items() if key not in ambiguous}, ambiguous


def i24(plan, source):
    _,_,dt,ticks = envelope(plan)
    start = aware(plan["origin"]).timestamp()
    score_from = (aware(plan["score_from"])-aware(plan["origin"])).total_seconds()
    cuts = plan["cuts_m"]
    if not cuts["entry"] < cuts["exit"] or any(not cuts["entry"] <= cut <= cuts["exit"] for cut in cuts.values()):
        raise ValueError("Cuts must use direction-aligned, increasing station metres")
    if plan["role"] != "infrastructure" and plan["coverage_status"] != "qualified_all_lane_buffered":
        raise ValueError("Field scoring requires qualified coverage, association and cuts")
    routes, at, demand, stock, ambiguous = plan["routes"], {}, [], [], {}
    for track in source["tracks"]:
        name = track["id"]
        if name in at:
            raise ValueError("Duplicate physical identity in analysis window")
        crossings, uncertain = trajectory_crossings(track,cuts,plan["max_gap_s"])
        at[name] = {key:value-start for key,value in crossings.items()}
        if uncertain:
            ambiguous[name] = sorted(uncertain)
        idx = bisect_left(track["time_s"],start)
        if idx < len(track["time_s"]) and track["time_s"][idx] == start:
            if cuts["entry"] <= track["station_m"][idx] < cuts["exit"]:
                stock.append(name)
        elif 0 < idx < len(track["time_s"]):
            t0,t1 = track["time_s"][idx-1:idx+1]
            x0,x1 = track["station_m"][idx-1:idx+1]
            if t1-t0 <= plan["max_gap_s"]:
                x = x0+(x1-x0)*(start-t0)/(t1-t0)
                if cuts["entry"] <= x < cuts["exit"]:
                    stock.append(name)
        entry = at[name].get("entry")
        if entry is not None and 0 <= entry < ticks*dt:
            tick = max(1,math.ceil(entry/dt))
            demand.append((name,tick,routes[track["route_group"]]))
    if stock and plan["role"] != "infrastructure":
        raise ValueError("Initial stock detected. Move start before entry or supply a qualified pre-roll scenario")
    events, rows, identity, audits = evolve(plan,demand)
    exits = {identity[e.packet_id]:e.physical_tick*dt for e in events if e.event_type==EventType.COMPLETED}
    paired, exposure = [], defaultdict(int)
    horizon = dt*ticks
    for name,_,_ in demand:
        observed = at[name].get("exit")
        predicted = exits.get(name)
        if at[name]["entry"] < score_from:
            exposure["warm_up"] += 1
        elif observed is None or not at[name]["entry"] <= observed < horizon:
            exposure["observed_unmatched_or_censored"] += 1
        elif predicted is None or predicted >= horizon:
            exposure["simulated_right_censored"] += 1
        else:
            paired.append({"id":name,"observed":observed,"simulated":predicted,
                           "observed_travel_s":observed-at[name]["entry"],
                           "simulated_travel_s":predicted-at[name]["entry"]})
    width = plan["target_bin_s"]
    if not 0 <= score_from < horizon or not math.isfinite(width) or width <= 0:
        raise ValueError("Invalid scoring window")
    bins = math.ceil((horizon-score_from)/width)
    counts = {}
    for name,cfg in plan["virtual_detectors"].items():
        ingress = {route[0] for route in routes.values()}
        if name=="entry" or (cfg["link"] in ingress and cfg["event"] == "LINK_ENTRY"):
            raise ValueError("Cannot score the forced entry crossings")
        model_times = [e.physical_tick*dt for e in events if e.entity_id==cfg["link"] and e.event_type.name==cfg["event"]]
        observed_times = [v[name] for v in at.values() if name in v]
        counts[name] = []
        for i in range(bins):
            a = score_from+i*plan["target_bin_s"]
            b = min(a+plan["target_bin_s"],horizon)
            counts[name].append({"start_s":a,"end_s":b,"observed":sum(a<=t<b for t in observed_times),
                                 "simulated":sum(a<=t<b for t in model_times)})
    series = {}
    intervals = [(score_from+i*width,min(score_from+(i+1)*width,horizon)) for i in range(bins)]
    for cell in plan.get("density_cells", []):
        lower,upper = cell["from_m"],cell["to_m"]
        if not cuts["entry"] <= lower < upper <= cuts["exit"]:
            raise ValueError("Invalid density cell")
        length = plan["links"][cell["link"]]["length_m"]
        if not math.isclose(upper-lower,length,rel_tol=0,abs_tol=1e-6):
            raise ValueError("I-24 density target must cover the whole mapped model link")
        entered, model_intervals = {}, []
        for event in events:
            if event.entity_id != cell["link"]:
                continue
            if event.event_type == EventType.LINK_ENTRY:
                entered[event.packet_id] = event.physical_tick*dt
            elif event.event_type == EventType.LINK_EXIT:
                model_intervals.append((entered.pop(event.packet_id),event.physical_tick*dt))
        model_intervals.extend((t,horizon) for t in entered.values())
        observed_intervals = []
        for track in source["tracks"]:
            ts = [t-start for t in track["time_s"]]
            xs = track["station_m"]
            for t0,t1,x0,x1 in zip(ts,ts[1:],xs,xs[1:]):
                if t1-t0 > plan["max_gap_s"]:
                    continue
                if x0==x1:
                    if lower<=x0<upper:
                        observed_intervals.append((t0,t1))
                    continue
                a,b = sorted(((lower-x0)/(x1-x0),(upper-x0)/(x1-x0)))
                a,b = max(0,a),min(1,b)
                if a<b:
                    observed_intervals.append((t0+a*(t1-t0),t0+b*(t1-t0)))
        overlap = lambda spans,a,b: sum(max(0,min(r,b)-max(l,a)) for l,r in spans)
        series[cell["link"]] = [
            {"start_s":a,"end_s":b,
             "observed":overlap(observed_intervals,a,b)/((b-a)*(upper-lower)/1000),
             "simulated":overlap(model_intervals,a,b)/((b-a)*(upper-lower)/1000)}
            for a,b in intervals]
    return {"paired_exits":paired,"paired_only_exit_metrics_s":error_metrics(paired),
            "complete_pair_travel_time_median_s":{
                key:statistics.median(m[key] for m in paired) if paired else None
                for key in ("observed_travel_s","simulated_travel_s")},
            "cohort_status":dict(exposure),"density_veh_per_km_all_lanes":series,
            "density_metrics":{k:error_metrics(v) for k,v in series.items()},"virtual_detector_counts":counts,
            "virtual_detector_metrics":{k:error_metrics(v) for k,v in counts.items()},
            "opening_observed_stock_ids":stock,"ambiguous_crossings_by_id":ambiguous,
            "independent_physical_audit":audits,"history":rows,"packet_demands":identity,
            "note":"Paired exits condition on observed and model exit before the horizon. Count targets include all qualifying crossings."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("pems","i24"))
    for name in ("plan","lock","observations","output"):
        parser.add_argument(name, type=Path)
    opt = parser.parse_args()
    plan,lock,observations = (json.loads(p.read_bytes()) for p in (opt.plan,opt.lock,opt.observations))
    check_partition(plan,lock)
    try:
        outcome = {"pems":pems,"i24":i24}[opt.kind](plan,observations)
    except AssertionError as exc:
        raise ValueError("Independent physical checks failed") from exc
    outcome.update(window_id=plan["window_id"],role=plan["role"],native=native.status(),
                   input_sha256={k:hashlib.sha256(getattr(opt,k).read_bytes()).hexdigest()
                                 for k in ("plan","lock","observations")})
    with opt.output.open("x") as target:
        json.dump(outcome,target,indent=2)
        target.write("\n")


if __name__ == "__main__":
    main()
