# SPDX-License-Identifier: MPL-2.0
from common import *
from collections import defaultdict,Counter
from time import perf_counter
from unittest.mock import patch
from urban_cybernetics.topology.cork import load_cork_canonical_network
from urban_cybernetics.demand.cork_synthetic import build_cork_synthetic_demand,resolve_cork_weighted_routes
from urban_cybernetics.demand.scheduled_loading import ScheduledDemandLoader
from urban_cybernetics.experiments import cork_fixed_horizon as frozen
from urban_cybernetics.experiments.cork_city_scale import _build_engine
import cork_stress
from archive_audit import verify

def run():
 refuse_sealed()
 out=HERE/'evidence/cork100';out.mkdir(parents=True,exist_ok=True)
 before=protected();write(HERE/'protected_baseline.json',before)
 old=json.loads((retained_baseline('outputs/cork_fixed_horizon_v1/cork_fixed_horizon_rung_100_v1.json')).read_text())
 net=load_cork_canonical_network(Path(os.environ.get('UC_CORK_GRAPHML', ROOT/'external/pinned/cork_full_drive.graphml')));d=build_cork_synthetic_demand(net,packet_count=100);routes=resolve_cork_weighted_routes(net,d);requests=ScheduledDemandLoader(routes.resolved_manifest).scheduled_requests
 identities=dict(graph_sha256=net.topology.source_metadata.source_file_sha256,topology_hash=net.topology_hash,physical_profile_hash=net.physical_profile_hash,manifest_hash=d.manifest.manifest_hash,route_resolution_hash=routes.route_resolution_hash)
 assert identities['graph_sha256']==old['network']['source_file_sha256']
 assert identities['topology_hash']==old['network']['topology_hash']
 assert identities['physical_profile_hash']==old['network']['physical_profile_hash']
 assert identities['manifest_hash']==old['demand']['manifest_hash'] and identities['route_resolution_hash']==old['routing']['route_resolution_hash']
 specs=[DemandSpec(r.loading_demand_id,r.departure_tick,r.route_intent) for r in requests]
 e=_build_engine(net);n=SemanticCityRun(e,library=str(LIB),semantic_profile='ltm_corrected_v1');n.start();late=defaultdict(Counter);cursor=0;start=perf_counter()
 try:
  for tick in range(15000):
   assert n.tick==tick
   while cursor<len(specs) and specs[cursor].departure<=tick:
    r=specs[cursor];p=n.submit(r)
    if p is not None:late[r.route[0]][tick]+=1
    cursor+=1
   n.advance()
  elapsed=perf_counter()-start
  assert cursor==100
  # Reuse the separately written event/account fold, exporting only here.
  cork_stress.HERE=HERE
  audit=cork_stress.audit(n,e,late,out,120)
  events=event_dicts(n);state=n.snapshot();pmap={p:v['demand'] for p,v in state['packets'].items()}
  corrected=vehicle_rows(events,specs,pmap,15000)
  portable_audit=verify(events,specs,pmap,e.links,e._parity_receiving_capacity_rate_by_link_id,e._parity_receiving_capacity_carry_by_link_id,15000,nodes=tuple(e.nodes.values()),late=late)
  write(out/'packet_demands.json',pmap)
  archive(out/'native_events.jsonl.gz',events);write(out/'vehicles_corrected.json',corrected);write(out/'late_origins.json',late)
  archive(out/'inputs.jsonl.gz',[dict(record='identities',**identities),*[dict(record='link',link_id=l,parameters=cork_stress.plain(v),sending_rate=e._parity_sending_capacity_rate_by_link_id[l],receiving_rate=e._parity_receiving_capacity_rate_by_link_id[l]) for l,v in e.links.items()],*[dict(record='node',parameters=cork_stress.plain(v)) for v in e.nodes.values()],*[dict(record='demand',demand_id=x.demand_id,departure=x.departure,route=x.route) for x in specs]])
 finally:n.close()
 # Read-only fresh frozen execution to recover demand-level baseline not present in archived summaries.
 engines=[];original=frozen._build_engine
 def capture(network):
  instance=original(network);engines.append(instance);return instance
 with patch.object(frozen,'_build_engine',capture):base=frozen.run_cork_fixed_horizon_rung(100,graph_path=Path(os.environ.get('UC_CORK_GRAPHML', ROOT/'external/pinned/cork_full_drive.graphml')),run_replay=False)
 for key in ['event_stream_sha256','horizon_state_hash','admitted_by_horizon','completed_by_horizon','canonical_event_count']:assert base['primary'][key]==old['primary'][key],key
 b=engines[0];bev=python_events(b);pmap={p:v.demand_id for p,v in b.packets.items()};baseline=vehicle_rows(bev,specs,pmap,15000)
 archive(out/'frozen_regeneration_events.jsonl.gz',bev);write(out/'vehicles_frozen_regeneration.json',baseline)
 comparisons=[]
 for did in sorted(corrected):
  a=baseline[did];z=corrected[did];comparisons.append(dict(demand_id=did,baseline=a,corrected=z))
 write(out/'demand_comparison.json',comparisons)
 def metrics(rows):return dict(admitted=sum(r['admission'] is not None for r in rows.values()),completed=sum(r['completion'] is not None for r in rows.values()),pending=sum(r['admission'] is None for r in rows.values()),active=sum(r['admission'] is not None and r['completion'] is None for r in rows.values()),origin_wait_packet_ticks=sum(r['origin_wait_observed'] for r in rows.values()),queue_packet_ticks=sum(r['queue_ticks'] for r in rows.values()))
 report=dict(provenance=provenance(),identities=identities,horizon_ticks=15000,tick_seconds=.04,independent_audit=audit,portable_event_audit=portable_audit,baseline_regeneration_matches_archived=True,baseline=metrics(baseline),corrected=metrics(corrected),canonical_events=dict(baseline=len(bev),corrected=len(events)),demand_records_changed=sum(x['baseline']!=x['corrected'] for x in comparisons),native_execution_wall_seconds=elapsed,performance_claim='No paired speedup claim',all_protected_files_unchanged=before==protected())
 write(out/'report.json',report);print(json.dumps(report,indent=2))
if __name__=='__main__':run()
