"""Freeze development estimates and evaluate the reserved I-210 HOV windows."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime
import gzip
import json
import math
import os
from pathlib import Path
import statistics
import sys
from zoneinfo import ZoneInfo

from urban_cybernetics.authority_system import native
from urban_cybernetics.empirical.comparison import error_metrics
from urban_cybernetics.empirical.model import digest,file_sha256

HERE = Path(__file__).resolve().parent
RC = HERE.parent/"paper1_submission_rc1"
sys.path.insert(0,str(RC))
from canonical import sending_audit, verify
from empirical import compile_network
from benchmark import BOUNDED, LEGACY
from sending_bridge import BoundedOpenSendingCityRun
from urban_cybernetics.extensions.city_scale_v2 import CityScaleV2LoadingEngine

ZONE=ZoneInfo("America/Los_Angeles")


def read(path):
    return json.loads(path.read_text())


def put(path,data):
    with path.open("x") as out:
        json.dump(data,out,indent=2,allow_nan=False)
        out.write("\n")


def qualify(data,spec):
    inbound,outlet,guard=(data[spec[k]][:60] for k in ("upstream","outlet","downstream_speed_guard"))
    guard_speeds=[r["mph"] for r in guard if r["mph"] is not None]
    speed_ok = all(r["mph"] is not None and r["mph"]>=50 for r in outlet)
    return {"complete_upstream_counts":all(r["q"] is not None for r in inbound),
            "free_outlet_supported":speed_ok and all(x>=50 for x in guard_speeds),
            "outlet_speed_bins_over_50_or_equal":sum(r["mph"] is not None and r["mph"]>=50 for r in outlet),
            "downstream_speed_bins_available":len(guard_speeds),
            "downstream_min_mph":min(guard_speeds) if guard_speeds else None}


def freeze(path):
    parts=read(HERE/"partition.json")
    spec=read(HERE/"corridor.json")
    data=read(path)
    assert set(data["selected"])==set(parts["development_and_calibration"])
    checks={day:qualify(w,spec) for day,w in data["selected"].items()}
    assert all(x["complete_upstream_counts"] and x["free_outlet_supported"] for x in checks.values()),checks
    speeds=[row["mph"] for w in data["selected"].values() for row in w[spec["upstream"]][12:60]
            if row["q"] is not None and row["q"]>0 and row["mph"] is not None]
    v=statistics.median(speeds)*0.44704
    w=spec["backward_wave_speed_mps"]
    q=spec["capacity_veh_per_hour_per_lane"]
    k=(q/3600)*(1/v+1/w)
    links={f"L{i+1}":dict(length_m=length,lane_count=1,free_flow_speed_mps=v,backward_wave_speed_mps=w,
                          jam_density_veh_per_km_per_lane=k*1000,capacity_veh_per_hour_per_lane=q,
                          declared_storage_capacity_packets=math.floor(length*k))
           for i,length in enumerate(spec["distance_m"])}
    put(Path(os.environ.get("UC_PEMS_CALIBRATION_LOCK", HERE/"calibration_lock.json")),{"partition_sha256":file_sha256(HERE/"partition.json"),
        "corridor_sha256":file_sha256(HERE/"corridor.json"),"archive_sha256":data["archive_sha256"],
        "development_calculation_sha256":digest({d:w for d,w in data["selected"].items()}),
        "speed_qualified_bins":len(speeds),"fitted_speed_mph":statistics.median(speeds),
        "development_outlet_checks":checks,"links":links,
        "junctions":[{"id":"glendora","incoming":["L1"],"outgoing":["L2"]}]})


def bin_counts(times, lower, upper):
    return bisect_left(times,upper)-bisect_left(times,lower)


def observed_ledger(data, spec, storage):
    out={}
    for station in spec["targets"]:
        residual=[0]
        for upstream,downstream in zip(data[spec["upstream"]][12:60],data[station][12:60]):
            if upstream["q"] is None or downstream["q"] is None:
                residual=[]
                break
            residual.append(residual[-1]+int(upstream["q"]-downstream["q"]))
        out[station]={"all_score_bins_present":bool(residual),"cumulative_in_minus_out":residual,
                      "stock_change_range":max(residual)-min(residual) if residual else None,
                      "cannot_fit_in_model_storage":max(residual)-min(residual)>storage[station] if residual else None}
    return out


def declarations(inbound, first_bin, bridge):
    specs=[]
    for b,row in enumerate(inbound[first_bin:60]):
        n=int(row["q"])
        for j in range(n):
            tick = max(1,b*300 + (2*j+1)*300//(2*n))
            specs.append(bridge.DemandSpec(f"{b}:{j}",tick,("L1","L2")))
    return specs


def simulate(day, data,spec, calibration,policy, first_bin=0):
    plan={"origin":datetime.fromisoformat(day).replace(tzinfo=ZONE).isoformat(),
          "ticks":(60-first_bin)*300,"dt_s":1,"links":calibration["links"],"junctions":calibration["junctions"]}
    config,rates,initial=compile_network(plan)
    bridge=native.load()
    specs=declarations(data[spec["upstream"]],first_bin,bridge)
    lib=(bridge.load_library(str(Path(os.environ["UC_BOUNDED_OPEN_SENDING_LIBRARY"]))) if policy==BOUNDED
         else bridge.load_library(str(native.library_path())))
    runner=BoundedOpenSendingCityRun if policy==BOUNDED else bridge.SemanticCityRun
    with runner(CityScaleV2LoadingEngine(**config),library=lib,semantic_profile="ltm_corrected_v1") as engine:
        engine.start()
        for d in specs:
            engine.submit(d)
        engine.advance(plan["ticks"])
        events=engine.events()
        identities={pid: entry["demand"] for pid,entry in engine.snapshot()["packets"].items()}
    event_fields=("sequence_number","packet_id","event_type","entity_id","physical_tick")
    audit=verify([dict(zip(event_fields,e)) for e in events],specs,identities,config["links"],rates,initial,
                 plan["ticks"],nodes=config["nodes"])
    sending_audit(events,config["links"],rates,plan["ticks"],policy)
    entry,exits=defaultdict(list),defaultdict(list)
    completed={}
    for _,pid,kind,entity,tick in events:
        if kind=="link_entry":
            entry[entity].append(tick)
        elif kind=="link_exit":
            exits[entity].append(tick)
        elif kind=="completed":
            completed[identities[pid]]=tick
    shift=first_bin*300
    travel=[l.free_flow_ticks for l in config["links"].values()]
    scores={}
    for idx,station in enumerate(spec["targets"],1):
        times=exits[f"L{idx}"]
        free=[d.departure+sum(travel[:idx]) for d in specs]
        rows=[]
        for i in range(12,60):
            a,b=i*300-shift,(i+1)*300-shift
            obs=data[station][i]
            rows.append({"local_bin":i,"archive_row":obs["archive_row"],"observed":obs["q"],
                         "simulated":bin_counts(times,a,b),"free_flow":bin_counts(free,a,b)})
        pairs=[r for r in rows if r["observed"] is not None]
        scores[station]={"rows":rows,"model":error_metrics(pairs),
                         "free_flow":error_metrics([{"observed":r["observed"],"simulated":r["free_flow"]} for r in pairs]),
                         "cumulative_model_minus_observed":sum(r["simulated"]-r["observed"] for r in pairs)}
    departures={d.demand_id:d.departure for d in specs}
    first={identities[p]:t for _,p,k,l,t in events if k=="link_entry" and l=="L1"}
    sim_time={name:tick-first[name] for name,tick in completed.items() if first[name]>=3600-shift}
    admissions=Counter(t//300 for t in entry["L1"] if t<plan["ticks"])
    offered=Counter(t//300 for t in departures.values())
    transport={"declared":len(specs),"admitted":len(first),"completed":len(completed),
        "active":len(first)-len(completed),"pending":len(specs)-len(first),
        "transfers":len(exits["L1"]),"events":len(events),
        "max_admission_wait_s":max((t-departures[d] for d,t in first.items()),default=0),
        "admitted_minus_requested_by_bin_abs_sum":sum(abs(admissions[i]-offered[i]) for i in range(60-first_bin)),
        "initial_physical_stock":0,"rounded_free_flow_seconds":travel,
        "scored_entry_cohort_completed_journeys":len(sim_time),
        "scored_entry_cohort_travel_time_median_s":statistics.median(sim_time.values()) if sim_time else None}
    return {"scores":scores,"audit":audit,"transport":transport,
            "event_digest":digest(events)}, events


def run(parser):
    audit=read(parser.input)
    spec=read(HERE/"corridor.json")
    lock=read(Path(os.environ.get("UC_PEMS_CALIBRATION_LOCK", HERE/"calibration_lock.json")))
    assert lock["partition_sha256"]==file_sha256(HERE/"partition.json")
    assert lock["corridor_sha256"]==file_sha256(HERE/"corridor.json")
    assert lock["archive_sha256"]==audit["archive_sha256"]
    assert sorted(audit["selected"])==sorted(read(HERE/"partition.json")["reserved_evaluation"])
    storage=next(iter(lock["links"].values()))["declared_storage_capacity_packets"]
    total=sum(x["declared_storage_capacity_packets"] for x in lock["links"].values())
    answer={"reference":native.status(),"bounded_sha256":file_sha256(Path(os.environ["UC_BOUNDED_OPEN_SENDING_LIBRARY"])),
            "lock_sha256":file_sha256(Path(os.environ.get("UC_PEMS_CALIBRATION_LOCK", HERE/"calibration_lock.json"))),"dates":{}}
    parser.output.mkdir()
    for day,data in audit["selected"].items():
        qual=qualify(data,spec)
        obs=observed_ledger(data,spec,{spec["interior"]:storage,spec["outlet"]:total})
        result={"qualification":qual,"observed_ledger":obs,"policy_results":{}}
        answer["dates"][day]=result
        if not (qual["complete_upstream_counts"] and qual["free_outlet_supported"]):
            continue
        for policy in (LEGACY,BOUNDED):
            outcome,events=simulate(day,data,spec,lock,policy)
            reduced,_=simulate(day,data,spec,lock,policy,first_bin=6)
            outcome["score_count_changes_shorter_warmup"]=sum(
                a["simulated"]!=b["simulated"] for station in spec["targets"] for a,b in
                zip(outcome["scores"][station]["rows"],reduced["scores"][station]["rows"],strict=True))
            result["policy_results"][policy]=outcome
            with (parser.output/f"{day}-{policy}-events.json.gz").open("xb") as file:
                file.write(gzip.compress(json.dumps(events,separators=(",",":")).encode(),mtime=0))
    put(parser.output/"evaluation.json",answer)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("freeze","evaluate"))
    p.add_argument("input",type=Path)
    p.add_argument("--output",type=Path,default=HERE/"runs")
    a=p.parse_args()
    freeze(a.input) if a.stage=="freeze" else run(a)
