# SPDX-License-Identifier: MPL-2.0
"""Portable event-only audit, independent of native caches and reconstruction."""
from collections import defaultdict,Counter
from bisect import bisect_right
import math

def verify(events,demands,packet_demands,links,rates,initial,horizon,mode='shared_link_fifo',nodes=(),groups=(),late=None):
 late=late or {};specs={d.demand_id:d for d in demands};members={l:[] for l in links};queues={l:[] for l in links};ins={l:[] for l in links};outs={l:[] for l in links};pos={};loc={};entry={};done=set();q=set();admitted=set();last_tick=0
 owner={u:n.node_id for n in nodes for u in n.incoming_link_ids};allowed={(m.upstream_link_id,m.downstream_link_id) for n in nodes for m in n.junction_spec.movement_specs};g={(x.node_id,m):x.lane_group_id for x in groups for m in x.allowed_movement_ids};groupnodes={x.node_id for x in groups};group_flow=Counter()
 def down(p):
  route=specs[packet_demands[p]].route;i=pos[p]+1;return route[i] if i<len(route) else None
 def coupled(u,p,a):
  if mode=='shared_link_fifo' or mode=='explicit_lane_group_fifo' and owner.get(u) not in groupnodes:return True
  if mode=='movement_partial_fifo':return down(p)==down(a)
  return g[owner[u],f'movement:{u}->{down(p)}']==g[owner[u],f'movement:{u}->{down(a)}']
 for i,x in enumerate(events):
  p=x['packet_id'];k=x['event_type'];l=x['entity_id'];t=x['physical_tick']
  assert x['sequence_number']==i and last_tick<=t<=horizon;last_tick=t
  assert p in packet_demands and packet_demands[p] in specs
  d=specs[packet_demands[p]]
  if k in ('instantiated','queue_exit','link_exit'):
   assert i+1<len(events);z=events[i+1];assert z['packet_id']==p and z['physical_tick']==t
   assert z['event_type'] in ({'link_entry'} if k=='instantiated' else {'link_exit'} if k=='queue_exit' else {'link_entry','completed'})
  if k=='instantiated':
   assert p not in pos and d.demand_id not in admitted and d.departure<=t and l==d.route[0];pos[p]=-1;loc[p]=None;admitted.add(d.demand_id)
  elif k=='link_entry':
   assert loc[p] is None and p not in done and pos[p]+1<len(d.route) and d.route[pos[p]+1]==l
   link=links[l];lag=max(1,math.ceil(link.length_m/link.backward_wave_speed_mps/link.tick_duration_seconds))
   assert len(ins[l])<link.declared_storage_capacity_packets+bisect_right(outs[l],t-lag),('lagged storage',l,t)
   pos[p]+=1;loc[p]=l;members[l].append(p);ins[l].append(t);entry[p]=t
  elif k=='link_exit':
   assert loc[p]==l and p not in q and t-entry[p]>=links[l].free_flow_ticks
   assert all(not coupled(l,p,a) for a in members[l][:members[l].index(p)]),('physical FIFO',p,l,t)
   nxt=down(p)
   if nxt is not None:
    assert (l,nxt) in allowed,('movement adjacency',l,nxt)
    if mode=='explicit_lane_group_fifo' and owner[l] in groupnodes:
     key=t,owner[l],g[owner[l],f'movement:{l}->{nxt}'];group_flow[key]+=1;assert group_flow[key]<=1
   members[l].remove(p);loc[p]=None;outs[l].append(t)
  elif k=='queue_entry':
   u=loc[p];assert u is not None and p not in q and l==f'boundary:{u}->{down(p)}';q.add(p);queues[u]=[a for a in members[u] if a in q]
  elif k=='queue_exit':
   u=loc[p];assert u is not None and p in q and l==f'boundary:{u}->{down(p)}'
   assert all(not coupled(u,p,a) for a in queues[u][:queues[u].index(p)]),('queue FIFO',p,t)
   q.remove(p);queues[u].remove(p)
  elif k=='completed':assert loc[p] is None and pos[p]==len(d.route)-1 and p not in done and l==d.route[-1] and events[i-1]['event_type']=='link_exit';done.add(p)
  else:raise AssertionError(('unsupported event',k))
 checks=0
 for l,link in links.items():
  counts=Counter(ins[l]);r=rates[l];cap=math.ceil(r)+1.;carry=initial[l];assert counts[0]<=math.floor(carry);carry-=counts[0];last=0
  def idle(c,start,end):
   for _ in range(start,end+1):
    c=min(c+r,cap)
    if c==cap:break
   return c
  for t,total in sorted(counts.items()):
   if t==0:continue
   carry=idle(carry,last+1,t-1);assert total<=math.floor(carry),('receiving budget',l,t,total,carry)
   late_count=late.get(l,{}).get(t,0);assert 0<=late_count<=total
   carry=min(carry+r-(total-late_count),cap)-late_count;assert 0<=carry<=cap;last=t;checks+=1
  carry=idle(carry,last+1,horizon)
 assert len(pos)==len(done)+sum(len(v) for v in members.values())
 assert q=={p for v in queues.values() for p in v}
 return dict(status='passed',events=len(events),receiving_inflow_tick_checks=checks,links=len(links),admitted=len(admitted),completed=len(done),active=len(pos)-len(done),pending=len(specs)-len(admitted),queue_members=len(q),method='original declared inputs and canonical events only; no native state or replay oracle')
