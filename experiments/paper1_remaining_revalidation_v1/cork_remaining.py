# SPDX-License-Identifier: MPL-2.0
from setup import *
from collections import defaultdict,Counter
from time import perf_counter,process_time
import resource
from urban_cybernetics.topology.cork import load_cork_canonical_network
from urban_cybernetics.demand.cork_synthetic import build_cork_synthetic_demand,resolve_cork_weighted_routes
from urban_cybernetics.demand.scheduled_loading import ScheduledDemandLoader
from urban_cybernetics.experiments.cork_city_scale import _build_engine
import cork_stress

def run(count):
 refuse_sealed();out=OUT/f'evidence/cork_{count}';out.mkdir(parents=True,exist_ok=True);before=protected()
 oldpath=retained_baseline(f'outputs/cork_fixed_horizon_v1/cork_fixed_horizon_rung_{count}_v1.json');old=json.loads(oldpath.read_text());net=load_cork_canonical_network(Path(os.environ.get('UC_CORK_GRAPHML', ROOT/'external/pinned/cork_full_drive.graphml')));d=build_cork_synthetic_demand(net,packet_count=count);routes=resolve_cork_weighted_routes(net,d);requests=ScheduledDemandLoader(routes.resolved_manifest).scheduled_requests
 identity=dict(graph_sha256=net.topology.source_metadata.source_file_sha256,topology_hash=net.topology_hash,physical_profile_hash=net.physical_profile_hash,manifest_hash=d.manifest.manifest_hash,route_resolution_hash=routes.route_resolution_hash)
 for key,section,field in [('graph_sha256','network','source_file_sha256'),('topology_hash','network','topology_hash'),('physical_profile_hash','network','physical_profile_hash'),('manifest_hash','demand','manifest_hash'),('route_resolution_hash','routing','route_resolution_hash')]:assert identity[key]==old[section][field],key
 e=_build_engine(net);n=SemanticCityRun(e,library=str(LIB),semantic_profile='ltm_corrected_v1');n.start();late=defaultdict(Counter);cursor=0;wall=perf_counter();cpu=process_time()
 try:
  for tick in range(15000):
   while cursor<len(requests) and requests[cursor].departure_tick<=tick:
    r=requests[cursor];p=n.submit(DemandSpec(r.loading_demand_id,r.departure_tick,r.route_intent))
    if p is not None:late[r.route_intent[0]][tick]+=1
    cursor+=1
   n.advance()
  elapsed=perf_counter()-wall;cpu_elapsed=process_time()-cpu;execution_peak_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
  assert cursor==count and n.tick==15000
  cork_stress.HERE=OUT;audit=cork_stress.audit(n,e,late,out,180)
  state=n.snapshot();corrected=dict(admitted=audit['admitted'],completed=audit['completed'],active=audit['active'],pending=audit['pending'],canonical_events=audit['events'])
  admission={p:t for _,p,k,l,t in n.events() if k=='instantiated'};origin_wait=0
  for p,v in state['packets'].items():
   spec=next_spec=None
   # Native metadata supplies only identity; declared departure is from original input.
   index=n.lib.np_packets(n._engine)[int(p[1:])-1].demand;origin_wait+=admission[p]-requests[index].departure_tick
  departure_by_id={r.loading_demand_id:r.departure_tick for r in requests}
  origin_wait+=sum(15000-departure_by_id[d] for d in state['pending'])
  corrected['origin_wait_observed_packet_ticks']=origin_wait
 finally:n.close()
 keys={'admitted':'admitted_by_horizon','completed':'completed_by_horizon','active':'active_or_queued_by_horizon','pending':'pending_origin_admission','canonical_events':'canonical_event_count'}
 # Archived pending field has varied names; use the validated horizon ledger if needed.
 primary=old['primary'];baseline={}
 for k,v in keys.items():
  if v in primary:baseline[k]=primary[v]
  elif k=='pending':baseline[k]=count-primary['admitted_by_horizon']
  else:raise KeyError(v)
 report=dict(version=VERSION_REMAINING,population=count,identities=identity,horizon_ticks=15000,baseline=baseline,corrected=corrected,delta={k:corrected[k]-baseline[k] for k in baseline},performance=dict(published_loading_wall_seconds=old['phase_seconds']['loading_and_evolution_wall_seconds'],corrected_loading_wall_seconds=elapsed,corrected_loading_cpu_seconds=cpu_elapsed,published_peak_rss_bytes=old['peak_rss_bytes'],corrected_peak_rss_before_verification_bytes=execution_peak_rss,verification_seconds=audit['verification_seconds'],interpretation='Different implementation, semantic profile and measurement date; descriptive comparison, not a paired causal speedup estimate'),audit=audit,provenance=provenance(),archived_file_sha256=hashlib.sha256(oldpath.read_bytes()).hexdigest(),protected_unchanged=before==protected())
 write(out/'late_origins.json',late);write(out/'report.json',report);print('Cork',count,json.dumps(report),flush=True)


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("population", nargs="+", type=int, choices=(1000, 2500, 5000, 10000))
    for population in parser.parse_args().population:
        run(population)
