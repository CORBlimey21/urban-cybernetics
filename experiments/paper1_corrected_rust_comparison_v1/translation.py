# SPDX-License-Identifier: MPL-2.0
"""Restricted declarative representation translation; no physical stepping."""
from common import *
from dataclasses import replace,asdict
from collections import defaultdict
from urban_cybernetics.extensions.gate_aware_fractional_service import GateAwareFractionalServiceLoadingEngine
MODES=('shared_link_fifo','movement_partial_fifo','explicit_lane_group_fifo')
TRANSLATION='uc.paper1-unique-group-translation.v1'
class UnsupportedConfiguration(ValueError):pass

def require(ok,reason):
 if not ok:raise UnsupportedConfiguration(reason)

def translate(nodes,groups,routes,mode):
 require(mode in MODES,'unsupported representation')
 by_node=defaultdict(list);mapping={};owners={u:n for n in nodes for u in n.incoming_link_ids}
 for g in groups:
  require(g.service_capacity_per_tick==1,'only capacity-one groups are certified')
  require(g.node_id in {n.node_id for n in nodes},'unknown group node')
  by_node[g.node_id].append(g)
  for m in g.allowed_movement_ids:
   key=g.node_id,m;require(key not in mapping,'ambiguous compatible group assignment');mapping[key]=g.lane_group_id
 require(all(len(v)<=64 for v in by_node.values()),'native resource count exceeded')
 for n in nodes:
  j=n.junction_spec
  require(n.node_model=='auto' and j is not None,'unsupported junction model')
  require(j.fifo_policy=='strict','input topology must retain original strict label')
  require(not j.conflict_resource_ids and not j.lane_group_ids,'pre-existing resource coupling is outside certified domain')
  require(tuple(j.outgoing_link_ids)==tuple(sorted(j.outgoing_link_ids)),'outgoing ordering outside certified domain')
  mids={m.movement_id:m for m in j.movement_specs}
  if n.node_id in by_node:
   require(all((n.node_id,m) in mapping for m in mids),'incomplete group coverage')
   for g in by_node[n.node_id]:
    require(g.incoming_link_id in n.incoming_link_ids,'invalid group approach')
    require(all(m in mids and mids[m].upstream_link_id==g.incoming_link_id for m in g.allowed_movement_ids),'invalid group movement locality')
  require(all(not m.conflict_resource_ids and not m.lane_group_ids for m in j.movement_specs),'movement resource coupling is outside certified domain')
  require(all(m.movement_id==f'movement:{m.upstream_link_id}->{m.downstream_link_id}' for m in j.movement_specs),'noncanonical movement')
 ends={r[-1] for r in routes};through={u for r in routes for u in r[:-1]}
 require(not ends&through,'mixed terminal and transfer traffic is not certified')
 for r in routes:
  ns=[owners[u].node_id for u in r[:-1] if u in owners]
  require(len(ns)==len(set(ns)),'revisited junction would require retained dynamic assignment')
  for u,d in zip(r,r[1:]):
   require(u in owners,'implicit transfer junction outside certified domain')
   require(any(m.upstream_link_id==u and m.downstream_link_id==d for m in owners[u].junction_spec.movement_specs),'undeclared route movement')
 result=[]
 for n in nodes:
  j=n.junction_spec
  if mode=='explicit_lane_group_fifo' and n.node_id in by_node:
   gs=by_node[n.node_id];ids=tuple(g.lane_group_id for g in gs)
   moves=tuple(replace(m,lane_group_ids=(mapping[n.node_id,m.movement_id],)) for m in j.movement_specs)
   j=replace(j,fifo_policy='partial_by_movement',movement_specs=moves,lane_group_ids=ids,lane_group_capacities=tuple((g.lane_group_id,1) for g in gs))
  elif mode=='movement_partial_fifo':j=replace(j,fifo_policy='partial_by_movement')
  result.append(replace(n,junction_spec=j))
 return tuple(result),dict(mapping)

def reference(links,nodes,groups,demands,mode,service_config,semantic_hash):
 translated,mapping=translate(nodes,groups,[d.route for d in demands],mode)
 e=GateAwareFractionalServiceLoadingEngine(links=links,nodes=translated,model_profile_id='parity_ltm_v1',gate_aware_fractional_service_config=service_config,executable_semantic_hash=semantic_hash)
 return e,mapping,dict(version=TRANSLATION,mode=mode,original_nodes_hash=digest([asdict(n) for n in nodes]),groups_hash=digest([asdict(g) for g in groups]),translated_nodes_hash=digest([asdict(n) for n in translated]),scope='unique compatible group; capacity one; no conflict resources; no junction revisits or mixed terminal/through links')

def apply_signals(n,provider,nodes,tick):
 values={};evidence=[]
 for node in nodes:
  for m in node.junction_spec.movement_specs:
   state=provider.evaluate(m.movement_id,tick)
   if state is None:continue
   if state.signal_group_id in values:assert values[state.signal_group_id]==state.baseline_is_open
   values[state.signal_group_id]=state.baseline_is_open
   evidence.append(dict(tick=tick,movement=m.movement_id,signal_group=state.signal_group_id,open=state.baseline_is_open,stage=state.stage_id,cycle_position=state.cycle_position))
 for name,opened in sorted(values.items()):n.signal(name,opened)
 return evidence
