# SPDX-License-Identifier: MPL-2.0
"""Compare executable sending policies on verified CSVs and frozen pilot inputs."""

import argparse
import csv
import hashlib
from itertools import accumulate, pairwise
import json
import math
from pathlib import Path
import statistics
import sys
import time
from unittest.mock import patch

from urban_cybernetics.authority_system import native
from urban_cybernetics.canonical_validation import desouza_figure9 as figure9
from urban_cybernetics.config import ACADEMIC_LTM_PARITY_PROFILE_ID
from urban_cybernetics.core import DemandDeclaration, Link, Node
from urban_cybernetics.extensions.bounded_open_sending import BoundedOpenSendingCityEngine, BOUNDED_OPEN_SENDING_POLICY
from urban_cybernetics.extensions.city_scale_v2 import CityScaleSummaryMovementAllocator, CityScaleV2LoadingEngine
from urban_cybernetics.extensions.gate_aware_fractional_service import GateAwareFractionalServiceConfig
from urban_cybernetics.validation.physical import assess_physical_parameter_eligibility
from urban_cybernetics.visualisation import validation_cases

# Direct script invocation ensures this resolves to the local opt-in bridge.
from sending_bridge import BoundedOpenSendingCityRun, DemandSpec


LEGACY = "legacy_v2"
BOUNDED = BOUNDED_OPEN_SENDING_POLICY


def city_config(links, nodes, rates, initial):
    return dict(
        links=links, nodes=nodes, model_profile_id=ACADEMIC_LTM_PARITY_PROFILE_ID,
        gate_aware_fractional_service_config=GateAwareFractionalServiceConfig(tuple(rates.items())),
        parity_initial_receiving_credit_by_link=initial,
    )


def run_once(kwargs, trips, ticks, policy, backend, libraries, *, predeclare=False):
    """Return setup + evolution time, then independently extract physical events."""
    start = time.perf_counter()
    # The allocator owns mutable deficits. Each timed run starts fresh.
    kwargs = {**kwargs, "node_transfer_policy": CityScaleSummaryMovementAllocator(kwargs["nodes"])}
    if backend == "rust":
        old_bridge, old_lib, new_lib, receiving = libraries
        ref = CityScaleV2LoadingEngine(**kwargs)
        cls = old_bridge.SemanticCityRun if policy == LEGACY else BoundedOpenSendingCityRun
        lib = old_lib if policy == LEGACY else new_lib
        with cls(ref, library=lib, semantic_profile=receiving) as engine:
            declarations = [(tick,DemandSpec(demand_id,tick,route)) for demand_id,tick,route in trips]
            engine.start()
            if predeclare:
                assert all(tick > 0 for tick, _ in declarations)
                for _, demand in declarations:
                    engine.submit(demand)
                engine.advance(ticks)
            else:
                evolve(ticks, declarations, engine.submit, engine.advance)
            elapsed=time.perf_counter()-start
            assert engine.tick==ticks
            events=engine.events()
            identity={name:value["demand"] for name,value in engine.snapshot()["packets"].items()}
    else:
        cls = CityScaleV2LoadingEngine if policy == LEGACY else BoundedOpenSendingCityEngine
        engine=cls(**kwargs)
        declarations = [(tick,DemandDeclaration(demand_id,tick,route)) for demand_id,tick,route in trips]
        if predeclare:
            for _, demand in declarations:
                engine.instantiate(demand)
            for _ in range(ticks):
                engine.step()
        else:
            evolve(ticks,declarations,engine.instantiate,engine.step)
        elapsed=time.perf_counter()-start
        events=[(e.sequence_number,e.packet_id,e.event_type.value,e.entity_id,e.physical_tick) for e in engine.event_log]
        identity={pid:packet.demand_id for pid,packet in engine.packets.items()}
    assert all(i==event[0] for i,event in enumerate(events))
    return elapsed,events,identity


def evolve(horizon, declarations, submit, advance):
    assert all(a[0] <= b[0] for a, b in pairwise(declarations))
    cursor=0
    for tick in range(1,horizon+1):
        while cursor<len(declarations) and declarations[cursor][0]<=tick:
            submit(declarations[cursor][1])
            cursor+=1
        advance()
    assert cursor==len(declarations)


def canonical_case(key, dt):
    # Reuse the exact UC demand schedules, routes, and physical setup. Control
    # only the city sending policy (and declare that this is a V2 rebaseline).
    recorder = sys.modules["run"].Recorder
    if key.startswith("merge"):
        weights = figure9.FIGURE9_EQUAL_PRIORITY_WEIGHTS if "equal" in key else figure9.FIGURE9_ASYMMETRIC_PRIORITY_WEIGHTS
        with patch.object(figure9, "LoadingEngine", recorder):
            captured, _ = figure9._run_engine(weights,figure9.figure9_departures_l1(),figure9.figure9_departures_l2())
        ticks=figure9.FIGURE9_FINAL_TICK
    else:
        prefix=validation_cases.DESOUZA_FIGURE5_CASE_PREFIX if key.startswith("lane_drop") else validation_cases.DESOUZA_FIGURE7_CASE_PREFIX
        case=validation_cases.CASES_BY_ID[f"{prefix}{dt}"]
        with patch.object(validation_cases, "LoadingEngine", recorder):
            captured, _ = validation_cases._setup(case.case_id)
        ticks=case.default_final_tick
    kwargs=city_config(captured.links,tuple(captured.nodes.values()),
                       captured.record_kwargs["parity_sending_capacity_vehicles_per_tick_by_link"],
                       captured.record_kwargs.get("parity_initial_receiving_credit_by_link"))
    demands=[(d.demand_id,d.departure,d.route) for d in captured.record_demands]
    return kwargs,demands,ticks


def audit(trips, events, identity, dt, *, connector_prefixes=()):
    routes={demand_id:route for demand_id,_,route in trips}
    offsets=dict.fromkeys(identity,0)
    active={}
    complete={}
    origin_entry={}
    entries=0
    road_entries=0
    queue_entries=0
    instantiated=set()
    for _,pid,kind,link,tick in events:
        if kind=="instantiated":
            assert pid not in instantiated
            instantiated.add(pid)
        elif kind=="link_entry":
            route=routes[identity[pid]]
            assert pid not in active and route[offsets[pid]]==link
            if not offsets[pid]:
                origin_entry[pid]=tick
            offsets[pid]+=1
            active[pid]=link
            entries+=1
            road_entries+=not link.startswith(connector_prefixes)
        elif kind=="link_exit":
            assert active.pop(pid)==link
        elif kind=="completed":
            assert offsets[pid]==len(routes[identity[pid]]) and pid not in active and pid not in complete
            complete[pid]=tick
        elif kind=="queue_entry":
            queue_entries+=1
    assert instantiated==set(identity)==set(active)|set(complete)
    return dict(
        admitted=len(identity), complete=len(complete), road_entries=road_entries, entries=entries,
        active=len(active), pending=len(trips)-len(identity), queue_entries=queue_entries,
        completed_median_entry_to_exit_s=statistics.median((tick-origin_entry[pid])*dt for pid,tick in complete.items()) if complete else None,
        event_sha256=hashlib.sha256(json.dumps(events,separators=(",",":")).encode()).hexdigest(),
    )


def fold(events, fields, ticks):
    counts={name:[0]*(ticks+1) for name in fields if not name.startswith("N")}
    for _,_,kind,link,tick in events:
        if kind in ("link_entry","link_exit"):
            counts[("F" if kind=="link_entry" else "G")+link[1:]][tick]+=1
    totals={name:list(accumulate(values)) for name,values in counts.items()}
    for name in fields:
        if name.startswith("N"):
            totals[name]=[f-g for f,g in zip(totals["F"+name[1:]],totals["G"+name[1:]],strict=True)]
    return totals


def scoreboard(totals, reference):
    score={}
    for name, series in reference.items():
        residual=[a-b for a,b in zip(totals[name],series,strict=True)]
        score[name]=dict(rmse=math.sqrt(sum(x*x for x in residual)/len(residual)),
                         mae=sum(abs(x) for x in residual)/len(residual), exact=residual.count(0),
                         count=len(residual), final=totals[name][-1], abmmeso_final=series[-1])
    return score


def network_config(scenario, source):
    dt=scenario["dt"]
    links={}
    rates={}
    for name,item in scenario["links"].items():
        if source=="cork":
            length,vf,w,kj,lanes,cap_hour=item
            storage=math.floor(length*kj)
        else:
            length,vf,w,kj,lanes,cap_hour=(item["length"],item["vf"],item["w"],item["kj"],1,item["cap"]*3600)
            storage=item["storage"]
        links[name]=Link(name,length_m=length,lane_count=lanes,free_flow_speed_mps=vf,
                         backward_wave_speed_mps=w,jam_density_veh_per_km_per_lane=kj*1000/lanes,
                         capacity_veh_per_hour_per_lane=cap_hour,tick_duration_seconds=dt,
                         declared_storage_capacity_packets=storage)
        rates[name]=cap_hour*lanes*dt/3600
    nodes=tuple(Node(name,tuple(item[0]),tuple(item[1])) if source=="cork"
                else Node(name,tuple(item["incoming"]),tuple(item["outgoing"]))
                for name,item in scenario["nodes"].items())
    return city_config(links,nodes,rates,dict.fromkeys(links,0.0))


def repeated(kwargs, trips, ticks, policy, backend, libraries, reps, *, predeclare=False):
    samples=[]
    last_events=last_identity=None
    for _ in range(reps):
        elapsed,events,identity=run_once(kwargs,trips,ticks,policy,backend,libraries,predeclare=predeclare)
        if last_events is not None:
            assert events==last_events and identity==last_identity
        samples.append(elapsed)
        last_events,last_identity=events,identity
    return samples,last_events,last_identity


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind",choices=("canonical","cork","sioux","isolated-cork"))
    parser.add_argument("input",type=Path,help="verified ABMMeso CSV directory or previous pilot scenario JSON")
    parser.add_argument("library",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--backend",choices=("rust","python"),default="rust")
    parser.add_argument("--reps",type=int,default=3)
    parser.add_argument("--native-receiving", choices=("ltm_corrected_v1","python_v1_compat"),
                        default="ltm_corrected_v1")
    parser.add_argument("--policy",choices=(LEGACY,BOUNDED))
    args=parser.parse_args()
    if args.reps < 1:
        parser.error("--reps must be positive")
    old_bridge=native.load()
    libraries=(old_bridge,old_bridge.load_library(str(native.library_path())),old_bridge.load_library(str(args.library)),args.native_receiving)
    report={"backend":args.backend,"native_receiving":args.native_receiving if args.backend=="rust" else "python_city_v2",
            "policy_library_sha256":hashlib.sha256(args.library.read_bytes()).hexdigest(),
            "baseline_library_sha256":native.status()["library_sha256"],"cases":{}}
    cases=[]
    if args.kind=="canonical":
        for path in sorted(args.input.glob("*_cumulative.csv")):
            key=path.name.removesuffix("_cumulative.csv")
            dt=int(key[-1])
            kwargs,demands,ticks=canonical_case(key,dt)
            with path.open() as handle:
                rows=list(csv.DictReader(handle))
            assert [int(row["time_s"]) for row in rows]==list(range(0,(ticks+1)*dt,dt))
            reference={name:[int(row[name]) for row in rows] for name in rows[0] if name!="time_s"}
            with (args.input / f"{key}_flows.csv").open() as handle:
                reference_steps=list(csv.DictReader(handle))
            assert [int(row["time_s"]) for row in reference_steps]==list(range(0,ticks*dt,dt))
            for name,values in reference.items():
                if not name.startswith("N"):
                    assert [int(row[name.lower()]) for row in reference_steps]==[b-a for a,b in pairwise(values)]
            cases.append((key,kwargs,demands,ticks,dt,reference,()))
        assert len(cases)==7
    else:
        raw=args.input.read_bytes()
        report["input_sha256"]=hashlib.sha256(raw).hexdigest()
        scenario=json.loads(raw)
        dt=scenario["dt"]
        ticks=int(scenario["horizon"]/dt)
        if args.kind=="isolated-cork":
            selected=[row for row in scenario["demands"]["1000"] if len(row[2])==62]
            ident,_,route=selected[len(selected)//2]
            scenario["links"]={name:scenario["links"][name] for name in route}
            scenario["nodes"]={f"isolated-{i:02}":[[a],[b]] for i,(a,b) in enumerate(zip(route,route[1:]))}
            kwargs=network_config(scenario,"cork")
            report["rounded_route_free_flow_s"]=sum(link.free_flow_ticks for link in kwargs["links"].values())*dt
            cases.append(("isolated route",kwargs,[(str(ident),100,tuple(route))],2400,dt,None,("A:","Z:")))
        else:
            kwargs=network_config(scenario,args.kind)
            for key, rows in scenario["demands"].items():
                demands=([(str(ident),tick,tuple(route)) for ident,tick,route in rows] if args.kind=="cork"
                         else [(str(r["id"]),r["tick"],tuple(r["route"])) for r in rows])
                connectors=("A:","Z:") if args.kind=="cork" else ("A","Z")
                cases.append((key,kwargs,demands,ticks,dt,None,connectors))
    policies=(args.policy,) if args.policy else (LEGACY,BOUNDED)
    for key, kwargs, demands, ticks, dt, reference, connectors in cases:
        comparison={"horizon_seconds":ticks*dt}
        if reference is not None:
            comparison["physical_eligibility"]=assess_physical_parameter_eligibility(tuple(kwargs["links"].values())).is_parity_eligible
        for policy in policies:
            samples, events, identity = repeated(kwargs,demands,ticks,policy,args.backend,libraries,args.reps,predeclare=reference is not None)
            details=audit(demands,events,identity,dt,connector_prefixes=connectors)
            details.update(timing_seconds=samples, median_seconds=statistics.median(samples))
            if reference is not None:
                totals=fold(events,reference,ticks)
                details["against_abmmeso"]=scoreboard(totals,reference)
                def flows(series):
                    return {name.lower():[b-a for a,b in pairwise(values)]
                            for name,values in series.items() if not name.startswith("N")}
                details["per_step_against_abmmeso"]=scoreboard(flows(totals),flows(reference))
            comparison[policy]=details
            print(key, policy, details["complete"], details["road_entries"], details["median_seconds"], flush=True)
        report["cases"][key]=comparison
        args.output.write_text(json.dumps(report,indent=2)+"\n")


if __name__=="__main__":
    main()
