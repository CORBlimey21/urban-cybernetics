# SPDX-License-Identifier: MPL-2.0
from translation import *
from table3_audit import AllocationAudit
from archive_audit import verify
from dataclasses import asdict
from unittest.mock import patch
from urban_cybernetics.compiler.osm_experiment import compile_boreenmanna_experiment
from urban_cybernetics.experiments.boreenmanna import build_boreenmanna_demand_scenarios
from urban_cybernetics.experiments.boreenmanna_audit import _execute_audited_case,_service_config_for_mode,DrainPolicy,shifted_signal_plan
from urban_cybernetics.extensions.fixed_time_signals import FixedTimeSignalPlanEvaluator
from urban_cybernetics.extensions.gate_aware_fractional_service import GATE_AWARE_FRACTIONAL_SERVICE_MODE as SERVICE
from urban_cybernetics.loading import LoadingEngine
from urban_cybernetics.compiler.model import stable_hash

def metrics(events,specs,pmap,horizon):
 events=[v for v in events if v['physical_tick']<=horizon]
 rows=vehicle_rows(events,specs,pmap,horizon);episodes=sum(r['queue_episodes'] for r in rows.values());q=sum(r['queue_ticks'] for r in rows.values())
 return dict(completed=sum(r['completion'] is not None for r in rows.values()),admitted=sum(r['admission'] is not None for r in rows.values()),pending=sum(r['admission'] is None for r in rows.values()),queue_delay_total=q,queue_episode_count=episodes,mean_queue_delay=q/episodes if episodes else 0.,origin_wait_total=sum(r['origin_wait_observed'] for r in rows.values()),origin_wait_censored=sum(r['origin_wait_censored'] for r in rows.values()),canonical_events=len(events)),rows

def baseline(compilation,scenario,mode,specs,archived):
 instances=[];old=LoadingEngine.__init__
 def capture(e,*a,**kw):old(e,*a,**kw);instances.append(e)
 with patch.object(LoadingEngine,'__init__',capture):r=_execute_audited_case(compilation,scenario,mode,SERVICE,offset_ticks=0,drain_policy=DrainPolicy())
 data=r['summary'];assert data['physical_event_log_hash']==archived['physical_event_log_hash'];assert data['drain_outcome']==archived['drain_outcome']
 for k,v in archived['evaluation_metrics'].items():assert json.loads(json.dumps(data['evaluation_metrics'][k]))==v,k
 engine=instances[0];events=python_events(engine);pmap={p:v.demand_id for p,v in engine.packets.items()};m,rows=metrics(events,specs,pmap,scenario.horizon_ticks)
 assert m['completed']==archived['evaluation_metrics']['completed_throughput'] and m['mean_queue_delay']==archived['evaluation_metrics']['mean_queue_delay_ticks']
 m['clearance_tick']=archived['drain_outcome']['final_completion_tick'];m['terminal_tick']=engine.current_tick
 return m,rows,events,pmap

def run():
 refuse_sealed()
 before=protected();qualification=json.loads((HERE/'evidence/translation_qualification.json').read_text());assert qualification['protected_unchanged'] and qualification['allocation_problems_checked']==29952
 compilation=compile_boreenmanna_experiment(ROOT/'tests/fixtures/osm/boreenmanna_south_link_compact.osm');exe=compilation.synthetic_result.require_executable();nodes=exe.topology.as_loading_nodes();groups=exe.lane_group_config.lane_groups
 archive_path=retained_baseline('outputs/evidence/boreenmanna_gate_aware_v2_comparison_v1/boreenmanna_gate_aware_v2_comparison_v1.json');archived=json.loads(archive_path.read_text());assert archived['executable_semantic_hash']==exe.executable_semantic_hash
 reports=[]
 for scenario in build_boreenmanna_demand_scenarios(compilation):
  specs=tuple(DemandSpec(d.demand_id,d.departure_tick,d.route_intent) for d in scenario.demands)
  for mode in MODES:
   name=scenario.scenario_id+'-'+mode;out=HERE/'evidence/table3'/name;out.mkdir(parents=True,exist_ok=True)
   old=next(x['deterministic'] for x in archived['v2_core_runs'] if x['deterministic']['scenario_id']==scenario.scenario_id and x['deterministic']['representation_mode']==mode)
   cfg=_service_config_for_mode(exe,SERVICE);assert cfg.config_hash==old['service_credit_configuration_hash']
   plan=shifted_signal_plan(exe.signal_plan,0);assert plan.semantic_hash==old['signal_plan_semantic_hash'];provider=FixedTimeSignalPlanEvaluator(plan,nodes)
   e,mapping,identity=reference(exe.loading_links(),nodes,groups,specs,mode,cfg,exe.executable_semantic_hash)
   write(out/'inputs.json',dict(identity=identity,physical_links=[asdict(l) for l in exe.loading_links().values()],original_nodes=[asdict(x) for x in nodes],native_nodes=[asdict(x) for x in e.nodes.values()],groups=[asdict(g) for g in groups],demands=[dict(demand_id=d.demand_id,departure=d.departure,route=d.route) for d in specs],signal_plan=plan.to_dict(),service_configuration=asdict(cfg),evaluation_horizon=scenario.horizon_ticks,drain_policy=DrainPolicy().to_dict()))
   n=SemanticRun(e,specs,library=str(LIB),semantic_profile='ltm_corrected_v1');audit=AllocationAudit(n,e,nodes,groups,mode,provider,specs);signal_rows=[];trace_rows=[]
   try:
    n.start();audit.bootstrap()
    for t in range(1,scenario.horizon_ticks+DrainPolicy().maximum_drain_ticks+1):
     if t>scenario.horizon_ticks:
      s=n.snapshot()
      if not s['pending'] and all(v['state']=='completed' for v in s['packets'].values()):break
     signal_rows.extend(apply_signals(n,provider,nodes,t));audit.prepare();n.advance();audit.consume();trace_rows.append(dict(tick=t,traces=n.traces()))
    state=n.snapshot();assert not state['pending'] and all(v['state']=='completed' for v in state['packets'].values()),'drain cap reached'
    with n.reconstruct() as replay:assert replay.snapshot()==state
    events=event_dicts(n);pmap={p:v['demand'] for p,v in state['packets'].items()};corrected,rows=metrics(events,specs,pmap,scenario.horizon_ticks)
    corrected['clearance_tick']=max(v['physical_tick'] for v in events if v['event_type']=='completed');corrected['terminal_tick']=n.tick
    check=audit.result()
    portable=verify(events,specs,pmap,e.links,e._parity_receiving_capacity_rate_by_link_id,e._parity_receiving_capacity_carry_by_link_id,n.tick,mode=mode,nodes=nodes,groups=groups)
    write(out/'packet_demands.json',pmap)
   except Exception as error:
    write(out/'BLOCKED.json',dict(tick=n.tick,error=repr(error),certified=False));raise
   finally:n.close()
   base,brows,bevents,bmap=baseline(compilation,scenario,mode,specs,old)
   changes=[dict(demand_id=d,baseline=brows[d],corrected=rows[d]) for d in sorted(rows)]
   archive(out/'corrected_events.jsonl.gz',events);archive(out/'frozen_regeneration_events.jsonl.gz',bevents);archive(out/'signals.jsonl.gz',signal_rows);archive(out/'native_traces.jsonl.gz',trace_rows)
   write(out/'demand_comparison.json',changes)
   # Completion and origin waiting also retained through the drain, by stable demand ID.
   final=vehicle_rows(events,specs,pmap,corrected['terminal_tick']);bfinal=vehicle_rows(bevents,specs,bmap,base['terminal_tick']);write(out/'eventual_demand_comparison.json',[dict(demand_id=d,baseline=bfinal[d],corrected=final[d]) for d in sorted(final)])
   report=dict(version=VERSION,scenario=scenario.scenario_id,mode=mode,evaluation_horizon=scenario.horizon_ticks,baseline=base,corrected=corrected,delta={k:corrected[k]-base[k] for k in corrected},independent_audit=check,portable_event_audit=portable,translation=identity,provenance=provenance(),baseline_regeneration_matches_archived=True,corrected_events_hash=stable_hash('boreenmanna-audited-events',events),demand_rows_changed=sum(x['baseline']!=x['corrected'] for x in changes))
   write(out/'report.json',report);reports.append(report);print(name,dict(baseline=base,corrected=corrected),flush=True)
 write(HERE/'evidence/table3/summary.json',dict(cases=reports,protected_unchanged=before==protected(),provenance=provenance()))
if __name__=='__main__':run()
