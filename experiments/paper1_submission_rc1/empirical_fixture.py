# SPDX-License-Identifier: MPL-2.0
"""Generate and execute small labelled infrastructure fixtures."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

from urban_cybernetics.empirical.model import Measurement, digest


def main(output):
    output.mkdir(parents=True,exist_ok=False)
    epoch = datetime(2026,1,1,tzinfo=timezone.utc)
    at = lambda offset: (epoch + timedelta(seconds=offset)).isoformat()
    element = dict(length_m=50,lane_count=1,free_flow_speed_mps=10,
                   backward_wave_speed_mps=5,jam_density_veh_per_km_per_lane=150,
                   capacity_veh_per_hour_per_lane=1800,declared_storage_capacity_packets=7)
    plan = dict(window_id="synthetic",role="infrastructure",origin=at(0),score_from=at(10),
                dt_s=1,ticks=40,links={"A":element,"B":element},
                junctions=[dict(id="N",incoming=["A"],outgoing=["B"])],
                outlet_evidence="Synthetic free outlet specified by the fixture.")
    lock = dict(windows={"synthetic":"infrastructure"},
                physical_sha256=digest({k:plan[k] for k in ("links","junctions","dt_s","outlet_evidence")}))
    pems = deepcopy(plan)
    pems.update(detectors=[dict(station="pems:in",role="forcing",route=["A","B"]),
                          dict(station="pems:mid",role="target",link="A",event="LINK_EXIT",
                               status="verified",evidence="Synthetic cross-section",
                               lane_scope="all",location_semantics="at_link_exit")],
                boundary_status="synthetic",provenance_status="synthetic")
    measurements = []
    for key, counts in [("pems:in",[2,0,2,2]),("pems:mid",[0,2,None,1])]:
        for idx,value in enumerate(counts):
            measurements.append(Measurement(key,at(10*idx),at(10*(idx+1)),"vehicle_count",
                value,"vehicles","synthetic",str(idx),str(value),"vehicles",
                100 if value is not None else 0,() if value is not None else ("unobserved",)).payload())
    i24 = deepcopy(plan)
    i24.update(cuts_m={"entry":0,"mid":50,"exit":100},routes={"main":["A","B"]},
               virtual_detectors={"mid":{"link":"A","event":"LINK_EXIT"},
                                  "exit":{"link":"B","event":"LINK_EXIT"}},
               max_gap_s=1.5,target_bin_s=10,density_cells=[
                   {"link":"A","from_m":0,"to_m":50},{"link":"B","from_m":50,"to_m":100}])
    tracks = []
    for name,entry,last in [("early",3,16),("a",12,25),("b",19,35),("right-censored",34,39)]:
        times = list(range(entry-1,last+1))
        tracks.append({"id":name,"route_group":"main","time_s":[epoch.timestamp()+t for t in times],
                       "station_m":[(t-entry)*8 for t in times]})
    for name,case,observations in [("pems",pems,{"measurements":measurements}),("i24",i24,{"tracks":tracks})]:
        for part,payload in [("plan",case),("lock",lock),("observations",observations)]:
            (output/f"{name}-{part}.json").write_text(json.dumps(payload,indent=2)+"\n")
        subprocess.run([sys.executable,"-B",str(Path(__file__).with_name("empirical.py")),name,
                        *(str(output/f"{name}-{part}.json") for part in ("plan","lock","observations","result"))],check=True)
    p = json.loads((output/"pems-result.json").read_text())
    m = json.loads((output/"i24-result.json").read_text())
    assert p["targets"]["pems:mid"]["evaluation_metrics"] is None
    assert len(p["targets"]["pems:mid"]["excluded"]) == 1
    assert len(m["paired_exits"]) == 2 and m["cohort_status"]["observed_unmatched_or_censored"] == 1
    assert m["independent_physical_audit"]["status"] == "passed"
    from empirical import i24 as run_i24, pems as run_pems, check_partition, trajectory_crossings
    leaked = deepcopy(i24)
    leaked["virtual_detectors"] = {"entry":{"link":"A","event":"LINK_ENTRY"}}
    pems_leaked = deepcopy(pems)
    pems_leaked["detectors"][1].update(event="LINK_ENTRY")
    wrong_lock = {**lock,"physical_sha256":"0"*64}
    for control in (lambda:run_i24(leaked,{"tracks":tracks}),
                    lambda:run_pems(pems_leaked,{"measurements":measurements}),
                    lambda:check_partition(i24,wrong_lock)):
        try:
            control()
        except ValueError:
            continue
        raise AssertionError("Invalid synthetic control was accepted")
    assert trajectory_crossings({"time_s":[0,1,2,3],"station_m":[-1,1,-1,1]},
                                {"entry":0},1) == ({},{"entry"})
    print("Both synthetic fixtures and four failure controls passed.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
