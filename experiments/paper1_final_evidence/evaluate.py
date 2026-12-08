"""Fit on one I-80 recording and evaluate the frozen policies on a later recording."""
import argparse
from collections import Counter, defaultdict
import gzip
from itertools import product
import json
import math
import os
from pathlib import Path
import sys

import numpy as np
from urban_cybernetics.authority_system import native
from urban_cybernetics.core import JunctionSpec, Link, MovementSpec, Node
from urban_cybernetics.empirical.model import digest, file_sha256
from urban_cybernetics.extensions.city_scale_v2 import (
    CityScaleSummaryMovementAllocator, CityScaleV2LoadingEngine,
)

HERE = Path(__file__).resolve().parent
RC = HERE.parent / "paper1_submission_rc1"
sys.path.insert(0, str(RC))
from canonical import sending_audit, verify
from benchmark import BOUNDED, LEGACY, city_config
from sending_bridge import BoundedOpenSendingCityRun

PROFILE = "ltm_corrected_v1"
RESOURCE = "outlet_budget"
WINDOW = slice(16, 44)
DURATION = 720
BIN = 15


def read(path):
    return json.loads(path.read_text())


def put(path, data):
    with path.open("x") as out:
        json.dump(data, out, indent=2, allow_nan=False)
        out.write("\n")


def qualify(obs):
    w = obs["window"]
    n = len(obs["mainline_cuts_ft"])
    accepted = {int(p) for p,r in obs["unambiguous_entry_cohort"].items()
                if 240 <= r["in"] < 660 and len(r["cuts"]) == n}
    all_in = {p for p,t,sign,_ in obs["crossings"][str(obs["mainline_cuts_ft"][0])]
              if 240 <= t < 660 and sign == 1}
    audit = {
        "all_six_mainline_lanes": set(obs["lane_sample_counts"]) >= set("123456"),
        "no_side_stream": obs["quality"].get("tracks_with_side_lane_samples_inside", 0) == 0,
        "no_duplicate_frame_keys": obs["quality"].get("duplicate_frame_keys", 0) == 0,
        "cumulative_residual_within_protocol": w["max_abs_cumulative_residual"] <= max(3, .01*w["in"]),
        "incomplete_crossings_in_cohort": len(all_in-accepted),
        "crossing_completeness_pass": len(all_in-accepted) <= .01*len(all_in),
        "both_boundary_flows_positive": min(w["in"], w["out"]) > 0,
        "sustained_low_speed": max(w["cells_seconds_below_15_mps"]) >= 60,
    }
    assert all(v for k,v in audit.items() if k != "incomplete_crossings_in_cohort"), audit
    return audit


def network(cuts, parameters, dt, subdivide):
    v,w,q = parameters
    lengths = [((b-a)*.3048) for a,b in zip(cuts,cuts[1:])]
    groups = [(f"L{i+1}",) for i in range(len(lengths))]
    sizes = dict(zip((g[0] for g in groups), lengths))
    if subdivide:
        sizes = {"L1a": lengths[0]/2, "L1": lengths[0]/2, **dict(list(sizes.items())[1:])}
        groups[0] = ("L1a", "L1")
    k = q/3600*(1/v+1/w)
    links = {link: Link(link,length_m=length, lane_count=6, free_flow_speed_mps=v,
                        backward_wave_speed_mps=w, tick_duration_seconds=dt,
                        jam_density_veh_per_km_per_lane=k*1000,
                        capacity_veh_per_hour_per_lane=q,
                        declared_storage_capacity_packets=math.floor(length*6*k))
             for link,length in sizes.items()}
    # Unscored terminal connector. Its own flow, storage and lag are nonbinding.
    links["OUT"] = Link("OUT", length_m=10, lane_count=1, free_flow_speed_mps=25,
                        backward_wave_speed_mps=10, tick_duration_seconds=dt,
                        declared_storage_capacity_packets=512)
    route = tuple(links)
    nodes = [Node(f"N{i+1}",(a,),(b,)) for i,(a,b) in enumerate(zip(route,route[1:-1]))]
    last = groups[-1][-1]
    movement = MovementSpec(last,"OUT",conflict_resource_ids=(RESOURCE,))
    rule = JunctionSpec("boundary",(last,),("OUT",),movement_specs=(movement,),
                        conflict_resource_ids=(RESOURCE,),conflict_resource_capacities=((RESOURCE,1),))
    nodes.append(Node("boundary",(last,),("OUT",),junction_spec=rule))
    rates = {l: (2.0 if l == "OUT" else 6*q*dt/3600) for l in links}
    initial = dict.fromkeys(links,0.0)
    config = city_config(links,tuple(nodes),rates,initial)
    config["node_transfer_policy"] = CityScaleSummaryMovementAllocator(tuple(nodes))
    return groups, config, rates, initial


def released(tick, bin_ticks, count):
    """Offered slots at the start of this tick, cumulative within the bin."""
    return ((tick % bin_ticks + 1)*count)//bin_ticks


def assert_boundary(events, bins, bin_ticks, ticks):
    delivered = Counter(t for _,_,k,l,t in events if l == "OUT" and k == "link_entry")
    assert not delivered[0]
    used = 0
    for tick in range(1,ticks+1):
        if tick % bin_ticks == 0:
            used = 0
        used += delivered[tick]
        assert used <= released(tick,bin_ticks,bins[tick//bin_ticks]), (tick,used)
    return sum(delivered.values())


def loading(obs, parameters, policy, *, dt=.1, warmup=0, subdivide=False, audited=False):
    cuts = obs["mainline_cuts_ft"]
    groups, config, rates, initial = network(cuts,parameters,dt,subdivide)
    bridge = native.load()
    ticks, bin_ticks = round(DURATION/dt), round(BIN/dt)
    departures = sorted((r["in"],p) for p,r in obs["unambiguous_entry_cohort"].items()
                        if warmup <= r["in"] < DURATION)
    specs = [bridge.DemandSpec(p,max(1,math.ceil(t/dt-1e-8)),tuple(config["links"])) for t,p in departures]
    bins = obs["signed_cut_flux"][-1]
    assert min(bins) >= 0
    runner = BoundedOpenSendingCityRun if policy == BOUNDED else bridge.SemanticCityRun
    library = Path(os.environ["UC_BOUNDED_OPEN_SENDING_LIBRARY"]) if policy == BOUNDED else native.library_path()
    with runner(CityScaleV2LoadingEngine(**config),library=bridge.load_library(str(library)),
                semantic_profile=PROFILE) as engine:
        engine.start()
        for d in specs:
            engine.submit(d)
        used, previous = 0, None
        index = engine.link_index["OUT"]
        for tick in range(1,ticks+1):
            if tick % bin_ticks == 0:
                used = 0
            available = released(tick,bin_ticks,bins[tick//bin_ticks])-used
            if available != previous:
                engine.gate("OUT",available>0)
                engine.capacity("boundary",0,RESOURCE,max(1,available))
                previous = available
            engine.advance(1)
            used = released(tick,bin_ticks,bins[tick//bin_ticks])-available
            used += engine.lib.pp_count_at(engine._engine,index,0,tick)-engine.lib.pp_count_at(engine._engine,index,0,tick-1)
        events = engine.events()
        state = engine.snapshot()
        identities = {pid:r["demand"] for pid,r in state["packets"].items()}
        reconstruction = None
        if audited:
            with engine.reconstruct() as replay:
                assert replay.events() == events
                assert replay.snapshot() == state
                actual = Counter((k,l,t) for _,_,k,l,t in events if k in {"link_entry","link_exit"})
                for link,i in engine.link_index.items():
                    for kind,label in enumerate(("link_entry","link_exit")):
                        cumulative = 0
                        for tick in range(ticks+1):
                            cumulative += actual[label,link,tick]
                            assert replay.lib.pp_count_at(replay._engine,i,kind,tick) == cumulative
            reconstruction = "event-only native reconstruction matched packet/queue snapshots and per-tick link cumulative counts"
    keys = ("sequence_number","packet_id","event_type","entity_id","physical_tick")
    audit = verify([dict(zip(keys,row)) for row in events],specs,identities,config["links"],rates,initial,
                   ticks,nodes=config["nodes"])
    audit["conditional_boundary_transfers"] = assert_boundary(events,bins,bin_ticks,ticks)
    audit["reconstruction"] = reconstruction
    if policy == BOUNDED:
        legacy_links = (groups[-1][-1],"OUT")
        sending_audit(events,{l:c for l,c in config["links"].items() if l not in legacy_links},rates,ticks,BOUNDED)
        sending_audit(events,{l:config["links"][l] for l in legacy_links},rates,ticks,LEGACY)
    else:
        sending_audit(events,config["links"],rates,ticks,LEGACY)
    audit["sending"] = "passed event-derived sending eligibility and service bound checks"
    audit["library_sha256"] = file_sha256(library)
    intervals = defaultdict(dict)
    for _,pid,k,l,t in events:
        if k in {"link_entry","link_exit"}:
            intervals[identities[pid]][l,k] = t*dt
    cut_times = [dict() for _ in cuts[1:]]
    entries = [dict() for _ in groups]
    terminal = {}
    for p,result in intervals.items():
        for i,group in enumerate(groups):
            if (group[0],"link_entry") in result:
                entries[i][p] = result[group[0],"link_entry"]
            if (group[-1],"link_exit") in result:
                cut_times[i][p] = result[group[-1],"link_exit"]
        if ("OUT","link_exit") in result:
            terminal[p] = result["OUT","link_exit"]
    wait = {p:entries[0][p]-t for t,p in departures if p in entries[0] and 240 <= t < 660}
    return cut_times,entries,{"verification":audit,"event_sha256":digest(events),
                            "max_origin_wait_s":max((entries[0][p]-t for t,p in departures if p in entries[0]),default=0),
                            "scored_admitted_origin_wait_quantiles_s":np.quantile(list(wait.values()),[.1,.5,.9]).tolist(),
                            "initial_stock":0,"dt_s":dt,"warmup_start_s":warmup,"subdivided":subdivide,
                            "free_flow_ticks":{l:x.free_flow_ticks for l,x in config["links"].items()},
                            "lag_storage":{l:x.declared_storage_capacity_packets for l,x in config["links"].items()},
                            "terminal_connector_at_horizon":len(cut_times[-1])-len(terminal)},events,identities


def baseline(obs,v):
    cuts = obs["mainline_cuts_ft"]
    times = [{p:r["in"]+(c-cuts[0])*.3048/v for p,r in obs["unambiguous_entry_cohort"].items() if r["in"] < DURATION}
             for c in cuts]
    return times[1:],times[:-1]


def errors(observed, modeled):
    delta = np.asarray(modeled)-np.asarray(observed)
    return {"n":delta.size,"observed_mean":float(np.mean(observed)),"modeled_mean":float(np.mean(modeled)),
            "mae":float(np.mean(np.abs(delta))),"rmse":float(np.sqrt(np.mean(delta**2))),
            "bias":float(np.mean(delta)),"total_difference":float(delta.sum())}


def mean_stock(entries,exits):
    edges = np.arange(0,DURATION+BIN,BIN)
    area = np.zeros(len(edges)-1)
    for p,start in entries.items():
        end = exits.get(p,DURATION)
        area += np.maximum(0,np.minimum(end,edges[1:])-np.maximum(start,edges[:-1]))
    return area/BIN


def score(obs,cut_times,entries):
    cuts = obs["mainline_cuts_ft"]
    output, pairs = [], {}
    for i,c in enumerate(cuts[1:-1]):
        predicted = np.zeros(DURATION//BIN,dtype=int)
        for t in cut_times[i].values():
            if 0 <= t < DURATION:
                predicted[int(t//BIN)] += 1
        measured = np.array(obs["signed_cut_flux"][i+1][:DURATION//BIN])
        output.append({"cut_ft":c,"observed":measured.tolist(),"predicted":predicted.tolist(),
                       "metrics":errors(measured[WINDOW],predicted[WINDOW])})
        selected = [(p,r) for p,r in obs["unambiguous_entry_cohort"].items() if 240<=r["in"]<660]
        paired, unmatched = [], Counter()
        for p,r in selected:
            a = r["cuts"].get(str(c),float("inf"))
            b = cut_times[i].get(p,float("inf"))
            if max(a,b) >= DURATION:
                unmatched["both" if min(a,b)>=DURATION else "observed" if a>=DURATION else "simulated"] += 1
            else:
                paired.append([p,r["in"],a-r["in"],b-r["in"]])
        a,b = np.array([s[2:] for s in paired]).T
        pairs[str(c)] = {"paired":paired,"unmatched":dict(unmatched),"cohort":len(selected),
                         "metrics_s":errors(a,b),
                         "observed_p10_median_p90_s":np.quantile(a,[.1,.5,.9]).tolist(),
                         "model_p10_median_p90_s":np.quantile(b,[.1,.5,.9]).tolist()}
    stock = []
    for i in range(1,len(cuts)-2):
        observed = np.asarray(obs["observed_vehicle_seconds"][i][:DURATION//BIN])/BIN
        model = mean_stock(entries[i],cut_times[i])
        stock.append({"limits_ft":cuts[i:i+2],"observed":observed.tolist(),"predicted":model.tolist(),
                      "metrics":errors(observed[WINDOW],model[WINDOW])})
    return {"counts":output,"stock":stock,"time":pairs}


def objective(result):
    return sum(np.mean([r["metrics"]["mae"] for r in result[key]]) /
               np.mean([r["metrics"]["observed_mean"] for r in result[key]]) for key in ("counts","stock"))


def fit(source,target):
    obs = read(source)
    design = read(HERE/"FROZEN_DESIGN.json")
    qual = qualify(obs)
    grid = []
    for w,q in product(design["wave_grid_mps"],design["capacity_grid_veh_h_lane"]):
        parameters = [design["v_mps_engineering_prior"],w,q]
        crossing,entry,check,_,_ = loading(obs,parameters,LEGACY)
        results = score(obs,crossing,entry)
        grid.append({"parameters":parameters,"loss":objective(results),"event_sha256":check["event_sha256"]})
        print(grid[-1],flush=True)
    put(target,{"protocol_sha256":file_sha256(HERE/"protocol.json"),
                "design_sha256":file_sha256(HERE/"FROZEN_DESIGN.json"),
                "obs_cal_sha256":file_sha256(source),"qualification":qual,"grid":grid,
                "selected":min(grid,key=lambda item:item["loss"])["parameters"]})


def evaluate(source,lock_path,target):
    obs,lock = read(source),read(lock_path)
    assert lock["protocol_sha256"] == file_sha256(HERE/"protocol.json")
    assert lock["design_sha256"] == file_sha256(HERE/"FROZEN_DESIGN.json")
    result = {"qualification":qualify(obs),"obs_heldout_sha256":file_sha256(source),
              "calibration_lock_sha256":file_sha256(lock_path),"parameters":lock["selected"],"policies":{}}
    target.mkdir()
    for policy in (LEGACY,BOUNDED):
        x,y,details,events,identities = loading(obs,lock["selected"],policy,audited=True)
        _,_,repeat,repeated_events,repeated_ids = loading(obs,lock["selected"],policy)
        assert events == repeated_events and identities == repeated_ids and repeat["event_sha256"] == details["event_sha256"]
        with (target/f"{policy}.events.json.gz").open("xb") as file:
            file.write(gzip.compress(json.dumps(events,separators=(",",":")).encode(),mtime=0))
        put(target/f"{policy}.packet_to_observed_id.json",identities)
        result["policies"][policy] = {"primary":score(obs,x,y),"configuration_and_audit":details,
                                      "deterministic_rerun":True,"sensitivities":{}}
        for name,options in (("half_timestep",{"dt":.05}),("split_first_link",{"subdivide":True}),
                             ("shorter_warmup",{"warmup":60})):
            x,y,details,_,_ = loading(obs,lock["selected"],policy,**options)
            result["policies"][policy]["sensitivities"][name] = {
                "scores":score(obs,x,y),"configuration_and_audit":details}
        print(policy,"finished",flush=True)
    result["free_flow_baseline"] = score(obs,*baseline(obs,lock["selected"][0]))
    put(target/"evaluation.json",result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("fit","evaluate"))
    p.add_argument("source",type=Path)
    p.add_argument("lock",type=Path)
    p.add_argument("--out",type=Path,default=HERE/"runs")
    a = p.parse_args()
    if a.stage == "fit":
        fit(a.source,a.lock)
    else:
        evaluate(a.source,a.lock,a.out)
