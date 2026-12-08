# SPDX-License-Identifier: MPL-2.0
"""Audit original group declarations and allocation, never native decisions as oracle."""
from common import *
from collections import defaultdict,Counter
import math
from bisect import bisect_right
from independent import PhysicalAudit

class OriginalPhysicalAudit(PhysicalAudit):
 def __init__(self,n,reference,original_nodes,groups,mode):
  super().__init__(n,reference)
  self.original_mode=mode
  self.original_movements={(m.upstream_link_id,m.downstream_link_id):(node.node_id,m.movement_id) for node in original_nodes for m in node.junction_spec.movement_specs}
  self.original_groups={(g.node_id,m):g.lane_group_id for g in groups for m in g.allowed_movement_ids}
  self.group_nodes={g.node_id for g in groups}
 def coupled(self,up,a,b):
  if self.original_mode=='shared_link_fifo':return True
  if self.original_mode=='movement_partial_fifo':return a==b
  ka=self.original_movements.get((up,a));kb=self.original_movements.get((up,b))
  if ka is None or kb is None or ka[0] not in self.group_nodes:return True
  return self.original_groups[ka]==self.original_groups[kb]

class AllocationAudit:
 def __init__(self,n,reference,nodes,groups,mode,provider,demands):
  self.n=n;self.physical=OriginalPhysicalAudit(n,reference,nodes,groups,mode)
  self.nodes=sorted(nodes,key=lambda x:x.node_id);self.links=reference.links;self.mode=mode;self.provider=provider;self.demands=demands
  self.owners={u:node for node in nodes for u in node.incoming_link_ids};self.g={(g.node_id,m):g.lane_group_id for g in groups for m in g.allowed_movement_ids};self.group_nodes={g.node_id for g in groups}
  self.deficits={(node.node_id,m.movement_id):0. for node in nodes for m in node.junction_spec.movement_specs};self.entryseq={};self.event_offset=0;self.checks=Counter()
 def signals(self,tick):
  expected={}
  for c in self.provider.plan.controllers:
   phase=(tick-c.offset_ticks)%c.cycle_ticks;left=0;stage=None
   for s in c.stages:
    if left<=phase<left+s.duration_ticks:stage=s;break
    left+=s.duration_ticks
   assert stage is not None
   for m in c.controlled_movement_ids:
    v=self.provider.evaluate(m,tick);want=m in stage.permitted_movement_ids
    assert v.baseline_is_open==want and v.stage_id==stage.stage_id and v.cycle_position==phase
    expected[v.signal_group_id]=want;self.checks['signal_movement_ticks']+=1
  return expected
 def take_entries(self):
  for seq,p,k,l,t in self.n.events()[self.event_offset:]:
   if k=='link_entry':self.entryseq[p]=seq
  self.event_offset=len(self.n.events())
 def bootstrap(self):
  self.physical.consume();self.take_entries()
 def prepare(self):
  a=self.physical;t=a.tick+1
  self.signal_values=self.signals(t);a.signals={s for s,v in self.signal_values.items() if v};a.prepare_step()
  # Original source admission order, independently consuming the same entrance cut.
  admitted=set(a.demand_ids.values());used=Counter();self.expected_origins=[]
  for d in self.demands:
   if d.demand_id in admitted or d.departure>t:continue
   l=d.route[0];lag=max(1,math.ceil(self.links[l].length_m/self.links[l].backward_wave_speed_mps/self.links[l].tick_duration_seconds))
   vacancy=self.links[l].declared_storage_capacity_packets+bisect_right(a.outs[l],t-lag)-a.ins[l]-used[l]
   if used[l]<a.budget[l] and vacancy>0 and a.gates[l]:self.expected_origins.append(d.demand_id);used[l]+=1
  remaining={}
  for l,link in self.links.items():
   lag=max(1,math.ceil(link.length_m/link.backward_wave_speed_mps/link.tick_duration_seconds))
   vacancy=link.declared_storage_capacity_packets+bisect_right(a.outs[l],t-lag)-a.ins[l]-used[l]
   remaining[l]=max(0,min(a.budget[l]-used[l],vacancy)) if a.gates[l] else 0
  self.candidates={};self.completions=[]
  for l,ps in a.members.items():
   eligible=[p for p in ps if t-a.entered[p]>=self.links[l].free_flow_ticks]
   for p in eligible[:a.sbudget[l]]:
    down=a.downstream(p)
    if down is None:self.completions.append(p)
    else:
     node=self.owners[l];m=node.junction_spec.movement_by_id[f'movement:{l}->{down}'];self.candidates[p]=(node,m,l,down)
  self.by_node=defaultdict(list)
  for p,(node,m,u,d) in self.candidates.items():self.by_node[node.node_id].append(p)
  self.expected={};approved=set();group_use_by_node={}
  def fifo(p,node,m):
   u=self.candidates[p][2]
   for q in a.members[u][:a.members[u].index(p)]:
    if q in approved:continue
    if self.mode=='shared_link_fifo' or self.mode=='explicit_lane_group_fifo' and node.node_id not in self.group_nodes:return False
    if q not in self.candidates:return False
    qm=self.candidates[q][1]
    if self.mode=='movement_partial_fifo':
     if qm.downstream_link_id==m.downstream_link_id:return False
    elif self.g[node.node_id,qm.movement_id]==self.g[node.node_id,m.movement_id]:return False
   return True
  for node in self.nodes:
   ids=self.by_node.get(node.node_id,[])
   if not ids:continue
   j=node.junction_spec;order=[m.movement_id for m in j.movement_specs];rank={m:i for i,m in enumerate(order)}
   requests=defaultdict(list)
   for p in sorted(ids,key=lambda p:(a.entered[p]+self.links[self.candidates[p][2]].free_flow_ticks,self.entryseq[p],p)):requests[self.candidates[p][1].movement_id].append(p)
   for down in sorted(j.outgoing_link_ids):
    active=[m for m in j.movement_specs if m.downstream_link_id==down and requests[m.movement_id]]
    if active and remaining[down]>0:
     total=sum(m.priority_weight for m in active)
     for m in active:self.deficits[node.node_id,m.movement_id]+=(m.priority_weight/total)*remaining[down]
   group_used=Counter();chosen=[]
   while True:
    choices=[]
    for m in j.movement_specs:
     p=next((p for p in requests[m.movement_id] if p not in approved),None)
     if p is None or remaining[m.downstream_link_id]<=0:continue
     if m.signal_group_id is not None and not self.signal_values.get(m.signal_group_id,False):continue
     if not fifo(p,node,m):continue
     if self.mode=='explicit_lane_group_fifo' and node.node_id in self.group_nodes and group_used[self.g[node.node_id,m.movement_id]]>=1:continue
     choices.append((self.deficits[node.node_id,m.movement_id],-rank[m.movement_id],p,m))
    if not choices:break
    _,_,p,m=max(choices,key=lambda x:(x[0],x[1]));approved.add(p);chosen.append(p);remaining[m.downstream_link_id]-=1;self.deficits[node.node_id,m.movement_id]-=1
    if self.mode=='explicit_lane_group_fifo' and node.node_id in self.group_nodes:group_used[self.g[node.node_id,m.movement_id]]+=1
   self.expected[node.node_id]=chosen;group_use_by_node[node.node_id]=group_used
  self.approved=approved
  boundary_queued=Counter((u,a.downstream(p)) for u,ps in a.queues.items() for p in ps if p not in approved)
  self.expected_new_queue=set()
  for p,(node,m,u,down) in self.candidates.items():
   if p in approved or p in a.queues[u]:continue
   signal_red=m.signal_group_id is not None and not self.signal_values.get(m.signal_group_id,False)
   group_full=self.mode=='explicit_lane_group_fifo' and node.node_id in self.group_nodes and group_use_by_node[node.node_id][self.g[node.node_id,m.movement_id]]>=1
   # Preserve original queue annotation policy: a FIFO-only rejection with
   # residual supply and no existing boundary queue does not enrol the follower.
   if remaining[down]<=0 or boundary_queued[u,down] or signal_red or fifo(p,node,m) and group_full:
    self.expected_new_queue.add(p);boundary_queued[u,down]+=1
 def consume(self):
  a=self.physical;events=self.n.events()[self.event_offset:]
  origins=[self.n.demands[self.n.lib.np_packets(self.n._engine)[int(p[1:])-1].demand].demand_id for _,p,k,l,t in events if k=='instantiated']
  assert origins==self.expected_origins,('origin order',a.tick,origins,self.expected_origins)
  traces=self.n.traces();assert {v['node_id'] for v in traces}==set(self.expected),('candidate node set',a.tick)
  for tr in traces:
   node=tr['node_id'];assert tr['approved_packet_ids']==self.expected[node],('original allocation',a.tick,node,tr['approved_packet_ids'],self.expected[node])
   assert set(tr['candidate_packet_ids'])==set(self.by_node[node]),('candidate eligibility',a.tick,node)
   assert set(tr['open_signal_group_ids'])=={s for s,v in self.signal_values.items() if v}
   for m,h in tr['priority_deficit_by_movement_id']:assert float.fromhex(h)==self.deficits[node,m],('allocation deficit',a.tick,node,m)
   self.checks['node_allocation_ticks']+=1
  exits={p for _,p,k,l,t in events if k=='link_exit'};assert exits==self.approved|set(self.completions),('physical exit selection',a.tick)
  qentries={p for _,p,k,l,t in events if k=='queue_entry'};assert qentries==self.expected_new_queue,('queue episode definition',a.tick)
  # Queue exit is immediately paired with this packet's physical link exit.
  for i,(_,p,k,l,t) in enumerate(events):
   if k=='queue_exit':assert i+1<len(events) and events[i+1][1]==p and events[i+1][2]=='link_exit' and events[i+1][4]==t
  a.consume(step=True);self.take_entries();self.checks['physical_steps']+=1
 def result(self):return dict(status='passed',original_declaration_allocation_checks=dict(self.checks),physical_account_checks=self.physical.checks,oracle='original groups, routes, plan and declared allocation rule; native approval/credit outputs are checked, never used to choose expected transfers')
