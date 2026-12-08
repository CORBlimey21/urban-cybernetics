# SPDX-License-Identifier: MPL-2.0
from translation import *
from table3_audit import AllocationAudit
from urban_cybernetics.core import Link,Node,JunctionSpec,MovementSpec
from urban_cybernetics.loading.lane_group_extension import ExplicitLaneGroup,LaneGroupProvenance,LaneGroupExtensionConfig,LaneGroupExtensionAllocator
from urban_cybernetics.loading.transfer_policy import GeneralMovementAllocator,JunctionAllocationInput,TransferRequest
from urban_cybernetics.extensions.gate_aware_fractional_service import GateAwareFractionalServiceConfig
from urban_cybernetics.extensions.fixed_time_signals import FixedTimeSignalPlanEvaluator,ResolvedFixedTimeSignalPlan,FixedTimeControllerPlan,FixedTimeStage
from itertools import product

def fixture(weights=(1,1,1)):
 moves=tuple(MovementSpec('A',d,priority_weight=w,signal_group_id='signal:'+d) for d,w in zip('BCD',weights));node=Node('N',('A',),tuple('BCD'),junction_spec=JunctionSpec('N',('A',),tuple('BCD'),movement_specs=moves))
 provenance=LaneGroupProvenance(source='synthetic qualification',confidence=1.,status='declared')
 groups=(ExplicitLaneGroup('g1','N','A',tuple(m.movement_id for m in moves[:2]),1,provenance),ExplicitLaneGroup('g2','N','A',(moves[2].movement_id,),1,provenance))
 return node,groups

def allocation_checks():
 checks=0
 for weights in [(1,1,1),(3,1,2)]:
  node,groups=fixture(weights)
  for mode in MODES:
   translated,_=translate((node,),groups,[('A',x) for x in 'BCD'],mode)
   for length in (1,2,3):
    for destinations in product('BCD',repeat=length):
     ps=tuple(f'P{i+1}' for i in range(length));requests=tuple(TransferRequest(p,'A',d,'boundary:A->'+d,1,i,node_id='N') for i,(p,d) in enumerate(zip(ps,destinations)))
     for opened in product((False,True),repeat=3):
      for slots in product((0,1),repeat=3):
       source=LaneGroupExtensionAllocator((node,),LaneGroupExtensionConfig(mode,groups));target=GeneralMovementAllocator(translated)
       # Repeat to exercise carried priority deficits and retained unique assignments.
       for _ in range(2):
        common=dict(node_id='N',transfer_requests=requests,receiving_slots_by_downstream_link=dict(zip('BCD',slots)),packet_ids_by_upstream_link={'A':ps},queued_downstream_by_packet_id=dict(zip(ps,destinations)),open_signal_group_ids=frozenset('signal:'+d for d,o in zip('BCD',opened) if o))
        a=source.allocate(allocation_inputs=(JunctionAllocationInput(junction_spec=node.junction_spec,**common),));b=target.allocate(allocation_inputs=(JunctionAllocationInput(junction_spec=translated[0].junction_spec,**common),))
        assert [x.packet_id for x in a.approved_transfers]==[x.packet_id for x in b.approved_transfers],(mode,destinations,opened,slots)
        assert source._movement_deficit_by_node_movement==target._movement_deficit_by_node_movement
        checks+=1
 return checks

def native_checks():
 node,groups=fixture();links={l:Link(l,free_flow_ticks=1,declared_sending_capacity_per_tick=4,declared_receiving_capacity_per_tick=4,declared_storage_capacity_packets=20,length_m=10.,lane_count=1,free_flow_speed_mps=10.,backward_wave_speed_mps=5.,jam_density_veh_per_km_per_lane=2000.,capacity_veh_per_hour_per_lane=14400.,tick_duration_seconds=1.) for l in 'ABCD'}
 moves=node.junction_spec.movement_specs
 plan=ResolvedFixedTimeSignalPlan((FixedTimeControllerPlan('controller','N',4,0,(FixedTimeStage('B-red',2,tuple(m.movement_id for m in moves[1:])),FixedTimeStage('all-green',2,tuple(m.movement_id for m in moves))),tuple(m.movement_id for m in moves)),))
 provider=FixedTimeSignalPlanEvaluator(plan,(node,));cfg=GateAwareFractionalServiceConfig(tuple((l,4.) for l in links));rows=[]
 for mode in MODES:
  for late in (False,True):
   demands=tuple(DemandSpec(f'D{i}',2 if late and i==3 else 0,('A',d)) for i,d in enumerate('BCDD'))
   e,mapping,identity=reference(links,(node,),groups,demands,mode,cfg,'qualification')
   n=SemanticRun(e,demands,library=str(LIB),semantic_profile='ltm_corrected_v1');audit=AllocationAudit(n,e,(node,),groups,mode,provider,demands)
   try:
    n.start();audit.bootstrap()
    for tick in range(1,9):apply_signals(n,provider,(node,),tick);audit.prepare();n.advance();audit.consume()
    transfers=[(p,l,t) for _,p,k,l,t in n.events() if k=='link_entry' and l!='A']
    if mode=='explicit_lane_group_fifo':
     assert ('P3','D',1) in transfers
     assert not any(l=='C' and t<3 for p,l,t in transfers)
     assert sum(l=='D' and t==1 for p,l,t in transfers)==1
    if mode=='shared_link_fifo':assert not any(t==1 for p,l,t in transfers)
    if mode=='movement_partial_fifo':assert ('P2','C',1) in transfers
    if late:
     pid=next(p for p,v in n.snapshot()['packets'].items() if v['demand']=='D3');assert not any(p==pid and t<3 for p,l,t in transfers)
    rows.append(dict(mode=mode,late_departure=late,transfers=transfers,audit=audit.result()))
   finally:n.close()
 return rows

def refusals():
 node,groups=fixture();cases={
  'ambiguous':((node,),groups+(replace(groups[1],lane_group_id='g3'),),[('A','D')]),
  'capacity_two':((node,),(replace(groups[0],service_capacity_per_tick=2),groups[1]),[('A','B')]),
  'mixed_terminal':((node,),groups,[('A',),('A','B')]),
  'junction_revisit':((node,Node('M',('B',),('A',))),groups,[('A','B','A','D')]),
  'undeclared_movement':((node,),groups,[('A','Z')]),
  'incomplete_groups':((node,),(groups[0],),[('A','D')]),
  'conflict_resources':((replace(node,junction_spec=replace(node.junction_spec,conflict_resource_ids=('x',))),),groups,[('A','B')]),
 }
 results={}
 for label,(nodes,gs,routes) in cases.items():
  try:translate(nodes,gs,routes,'explicit_lane_group_fifo')
  except UnsupportedConfiguration as error:results[label]=str(error)
  else:raise AssertionError('unsupported configuration accepted: '+label)
 return results

def run():
 refuse_sealed()
 start=protected();result=dict(version=TRANSLATION,allocation_problems_checked=allocation_checks(),native_cases=native_checks(),unsupported_refusals=refusals(),provenance=provenance(),protected_unchanged=start==protected())
 write(HERE/'evidence/translation_qualification.json',result);print('translation qualified:',result['allocation_problems_checked'],'allocation checks;',len(result['native_cases']),'native cases;',len(result['unsupported_refusals']),'refusals')
if __name__=='__main__':run()
