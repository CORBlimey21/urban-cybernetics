# SPDX-License-Identifier: MPL-2.0
from setup import *
from dataclasses import asdict
from translation import translate,apply_signals,MODES,TRANSLATION
from table3 import metrics
from table3_audit import AllocationAudit
from archive_audit import verify
from urban_cybernetics.compiler.osm_experiment import compile_boreenmanna_experiment
from urban_cybernetics.experiments.boreenmanna import build_boreenmanna_demand_scenarios
from urban_cybernetics.experiments.boreenmanna_audit import DrainPolicy,shifted_signal_plan
from urban_cybernetics.experiments.boreenmanna_discharge_readiness_v3 import _parameter_cases
from urban_cybernetics.extensions.fixed_time_signals import FixedTimeSignalPlanEvaluator
from urban_cybernetics.extensions.discharge_readiness_fractional_service import DischargeReadinessFractionalServiceLoadingEngine,discharge_readiness_config_for_executable,FORENSIC_EVIDENCE,SUMMARY_EVIDENCE

def run():
 refuse_sealed();before=protected();source=retained_baseline('outputs/evidence/boreenmanna_discharge_readiness_v3_v1/boreenmanna_discharge_readiness_v3_v1.json');old=json.loads(source.read_text());comp=compile_boreenmanna_experiment(ROOT/'tests/fixtures/osm/boreenmanna_south_link_compact.osm');exe=comp.synthetic_result.require_executable();assert exe.executable_semantic_hash==old['executable_semantic_hash'];nodes=exe.topology.as_loading_nodes();groups=exe.lane_group_config.lane_groups;plan=shifted_signal_plan(exe.signal_plan,0);provider=FixedTimeSignalPlanEvaluator(plan,nodes);results=[]
 previous=json.loads((Path(os.environ['UC_PAPER1_V2_OUTPUT'])/'evidence/table3/summary.json').read_text())['cases']
 write(OUT/'evidence/v3/inputs_shared.json',dict(original_archive_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),executable_semantic_hash=exe.executable_semantic_hash,original_nodes=[asdict(x) for x in nodes],groups=[asdict(x) for x in groups],links=[asdict(x) for x in exe.loading_links().values()],signal_plan=plan.to_dict(),drain_policy=DrainPolicy().to_dict()))
 for label,tg,tr in _parameter_cases():
  baseline_case=tg==2. and tr==10.
  cfg=discharge_readiness_config_for_executable(exe,tau_green_seconds=tg,tau_red_seconds=tr,initial_readiness=1.,evidence_mode=FORENSIC_EVIDENCE if baseline_case else SUMMARY_EVIDENCE)
  for scenario in build_boreenmanna_demand_scenarios(comp):
   specs=tuple(DemandSpec(d.demand_id,d.departure_tick,d.route_intent) for d in scenario.demands)
   for mode in MODES:
    archived=next(x for x in old['sensitivity_results']['runs'] if x['parameter_case_id']==label and x['scenario_id']==scenario.scenario_id and x['representation_mode']==mode)
    if baseline_case:
     core=next(x['deterministic'] for x in old['v3_core_runs'] if x['deterministic']['scenario_id']==scenario.scenario_id and x['deterministic']['representation_mode']==mode);assert cfg.config_hash==core['readiness_physical_config_hash'];assert plan.semantic_hash==core['signal_plan_semantic_hash']
    translated,mapping=translate(nodes,groups,[d.route for d in specs],mode)
    ref=DischargeReadinessFractionalServiceLoadingEngine(links=exe.loading_links(),nodes=translated,model_profile_id='parity_ltm_v1',discharge_readiness_config=cfg,executable_semantic_hash=exe.executable_semantic_hash)
    n=SemanticRun(ref,specs,library=str(LIB),semantic_profile='ltm_corrected_v1');audit=AllocationAudit(n,ref,nodes,groups,mode,provider,specs);out=OUT/'evidence/v3'/label/(scenario.scenario_id+'-'+mode)
    try:
     n.start();audit.bootstrap()
     for t in range(1,scenario.horizon_ticks+DrainPolicy().maximum_drain_ticks+1):
      if t>scenario.horizon_ticks:
       state=n.snapshot()
       if not state['pending'] and all(x['state']=='completed' for x in state['packets'].values()):break
      apply_signals(n,provider,nodes,t);audit.prepare();n.advance();audit.consume()
     state=n.snapshot();assert not state['pending'] and all(x['state']=='completed' for x in state['packets'].values()),'original drain guard reached'
     events=event_dicts(n);pmap={p:x['demand'] for p,x in state['packets'].items()};m,vehicles=metrics(events,specs,pmap,scenario.horizon_ticks);m['clearance_tick']=max(x['physical_tick'] for x in events if x['event_type']=='completed');m['terminal_tick']=n.tick
     portable=verify(events,specs,pmap,ref.links,ref._parity_receiving_capacity_rate_by_link_id,ref._parity_receiving_capacity_carry_by_link_id,n.tick,mode=mode,nodes=nodes,groups=groups)
     checks=audit.result()
    except Exception as error:write(out/'BLOCKED.json',dict(tick=n.tick,error=repr(error)));raise
    finally:n.close()
    archive(out/'events.jsonl.gz',events);write(out/'vehicles.json',vehicles);write(out/'inputs.json',dict(translation=TRANSLATION,mode=mode,readiness_config=asdict(cfg),demands=[dict(demand_id=d.demand_id,departure=d.departure,route=d.route) for d in specs],evaluation_horizon=scenario.horizon_ticks))
    b=dict(completed=archived['completed_at_evaluation'],clearance_tick=archived['final_completion_tick'],mean_queue_delay=archived['mean_queue_delay_ticks'],canonical_events=archived['canonical_event_count'])
    v2=next(x['corrected'] for x in previous if x['scenario']==scenario.scenario_id and x['mode']==mode)
    r=dict(parameter_case=label,tau_green=tg,tau_red=tr,scenario=scenario.scenario_id,mode=mode,is_reported_baseline=baseline_case,baseline=b,corrected=m,delta={k:m[k]-b[k] for k in b},relative_to_corrected_v2={k:m[k]-v2[k] for k in ('completed','mean_queue_delay','clearance_tick')},independent_audit=checks,portable_audit=portable,readiness_config_hash=cfg.config_hash)
    write(out/'report.json',r);results.append(r);print('V3',label,scenario.scenario_id,mode,'completed',b['completed'],m['completed'],'clearance',b['clearance_tick'],m['clearance_tick'],'delay',round(b['mean_queue_delay'],6),round(m['mean_queue_delay'],6),flush=True)
 write(OUT/'evidence/v3/summary.json',dict(version=VERSION_REMAINING,case_count=len(results),cases=results,provenance=provenance(),protected_unchanged=before==protected()))
if __name__=='__main__':run()
