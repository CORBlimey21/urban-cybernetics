# SPDX-License-Identifier: MPL-2.0
"""Specification checks from exogenous configuration and canonical events.

No Python physical step, native reconstruction, native credit calculation,
allocator decision or native physical membership is used to derive expectations.
Packet-to-demand identity is explicit replay metadata read at instantiation.
"""
import math
from bisect import bisect_right

class PhysicalAudit:
    def __init__(self,n,reference,city=False):
        self.n=n;self.city=city;self.tick=0;self.offset=0;self.checks=0
        self.links=dict(reference.links);self.nodes=tuple(reference.nodes.values())
        self.srate=dict(reference._parity_sending_capacity_rate_by_link_id)
        self.rrate=dict(reference._parity_receiving_capacity_rate_by_link_id)
        self.carry=dict(reference._parity_receiving_capacity_carry_by_link_id)
        self.opening=dict(self.carry);self.budget={l:math.floor(v) for l,v in self.carry.items()}
        self.scarry={l:0. for l in self.links};self.sbudget={l:0 for l in self.links}
        self.members={l:[] for l in self.links};self.queues={l:[] for l in self.links}
        self.ins={l:0 for l in self.links};self.outs={l:[] for l in self.links}
        self.entered={};self.routes={};self.positions={};self.states={};self.demand_ids={};self.counts={l:0 for l in self.links}
        self.signals=set(reference._open_signal_group_ids);self.closed=set()
        self.gates=dict(reference._receiving_open_by_link)
        self.movements={};self.owners={};self.resources={}
        for node in self.nodes:
            self.resources[node.node_id,0]=dict(node.junction_spec.conflict_resource_capacity_by_id)
            self.resources[node.node_id,1]=dict(node.junction_spec.lane_group_capacity_by_id)
            for up in node.incoming_link_ids:self.owners[up]=node
            for m in node.junction_spec.movement_specs:self.movements[m.upstream_link_id,m.downstream_link_id]=m
        cfg=n.service_config if n.readiness_enabled else None
        self.ready={l:cfg.initial_readiness.get(l,1.) for l in self.links} if cfg else {}

    def control(self,kind,args):
        if kind=='signal':
            name,opened=args
            if opened:self.signals.add(name)
            else:self.signals.discard(name)
        elif kind=='gate':self.gates[args[0]]=args[1]
        elif kind=='movement':
            node,movement,opened=args
            if opened:self.closed.discard((node,movement))
            else:self.closed.add((node,movement))
        elif kind=='capacity':
            node,which,name,value=args;self.resources[node,which][name]=value

    def coupled(self,up,a,b):
        if a==b:return True
        ma=self.movements.get((up,a));mb=self.movements.get((up,b))
        if ma is None or mb is None:return True
        return bool(set(ma.conflict_resource_ids)&set(mb.conflict_resource_ids) or
                    set(ma.lane_group_ids)&set(mb.lane_group_ids))

    def downstream(self,p):
        pos=self.positions[p]+1;route=self.routes[p]
        return route[pos] if pos<len(route) else None

    def prepare_step(self):
        self.tick+=1;self.opening=dict(self.carry)
        self.budget={l:math.floor(v) for l,v in self.carry.items()}
        self.counts={l:0 for l in self.links};self.consumed_s={l:0 for l in self.links};self.used_resources={}
        for l,link in self.links.items():
            eligible=[]
            for p in self.members[l]:
                if self.tick-self.entered[p]<link.free_flow_ticks:break
                eligible.append(p)
            enabled=not self.n.gate_aware
            for p in eligible:
                m=self.movements.get((l,self.downstream(p)))
                if m is None or m.signal_group_id is None or m.signal_group_id in self.signals:enabled=True
            control=float(enabled);mean=1.
            if self.n.readiness_enabled:
                cfg=self.n.service_config;old=self.ready[l]
                if l not in cfg.controlled_readiness_link_ids or not eligible:mean=closing=1.
                else:
                    dt=cfg.tick_duration_by_link[l];tau=cfg.tau_green_seconds if enabled else cfg.tau_red_seconds
                    decay=1. if tau is None else math.exp(-dt/tau)
                    integral=1. if tau is None else tau/dt*(1.-decay)
                    mean=1.-(1.-old)*integral if enabled else old*integral
                    closing=1.-(1.-old)*decay if enabled else old*decay
                self.ready[l]=min(1.,max(0.,closing));mean=min(1.,max(0.,mean))
            available=self.scarry[l]+(self.srate[l]*control)*mean
            self.sbudget[l]=math.floor(available) if eligible or not self.city else 0
            self.scarry[l]=available-math.floor(available)

    def consume(self,*,step=False,assert_snapshot=True):
        n=self.n;count=n.lib.np_event_count(n._engine);raw=n.lib.np_events(n._engine)
        # A positive cancellation annotation following exit distinguishes it
        # from a sending-service consumption or transfer.
        for index in range(self.offset,count):
            e=raw[index];p=f'P{e.packet+1}';l=n.links[e.link].link_id;k=int(e.kind);t=int(e.tick)
            assert e.sequence==index and t==self.tick,('event chronology',index,t,self.tick)
            if k==0: # instantiated
                assert p not in self.routes
                demand=n.demands[n.lib.np_packets(n._engine)[e.packet].demand]
                assert demand.departure<=t
                self.routes[p]=demand.route;self.positions[p]=-1;self.states[p]='in_transit';self.demand_ids[p]=demand.demand_id
            elif k==1: # link_entry
                self.positions[p]+=1;assert self.routes[p][self.positions[p]]==l
                assert self.gates.get(l,True),('closed receiving gate',l,t)
                assert self.counts[l]<self.budget[l],('receiving budget',l,t,self.counts[l],self.budget[l])
                link=self.links[l];lag=max(1,math.ceil(link.length_m/link.backward_wave_speed_mps/link.tick_duration_seconds))
                assert self.ins[l]<link.declared_storage_capacity_packets+bisect_right(self.outs[l],t-lag),('backward storage',l,t)
                self.counts[l]+=1;self.ins[l]+=1;self.members[l].append(p);self.entered[p]=t;self.states[p]='in_transit'
                if not step:self.carry[l]-=1.
            elif k==2: # link_exit
                assert p in self.members[l]
                cancelling=index+1<count and raw[index+1].kind==6 and raw[index+1].packet==e.packet
                if not cancelling:
                    assert step and t-self.entered[p]>=self.links[l].free_flow_ticks,('freeflow',p,l,t)
                    ahead=self.members[l][:self.members[l].index(p)];node=self.owners.get(l);down=self.downstream(p)
                    if ahead:
                        assert node and node.junction_spec.fifo_policy=='partial_by_movement'
                        assert down is not None and all(self.downstream(a) is not None and not self.coupled(l,down,self.downstream(a)) for a in ahead),('physical FIFO coupling',p,l,t)
                    self.consumed_s[l]+=1;assert self.consumed_s[l]<=self.sbudget[l],('sending budget',l,t)
                    if down is not None and node:
                        m=self.movements[l,down]
                        assert (node.node_id,m.movement_id) not in self.closed
                        assert m.signal_group_id is None or m.signal_group_id in self.signals
                        for which,resources in ((0,m.conflict_resource_ids),(1,m.lane_group_ids)):
                            for resource in resources:
                                key=node.node_id,which,resource
                                self.used_resources[key]=self.used_resources.get(key,0)+1
                                assert self.used_resources[key]<=self.resources[node.node_id,which][resource],('junction resource',key,t)
                self.members[l].remove(p);self.outs[l].append(t)
            elif k==3: # queue_entry
                assert p in self.members[l] and p not in self.queues[l]
                self.queues[l].append(p);self.queues[l].sort(key=self.members[l].index);self.states[p]='queued'
            elif k==4: # queue_exit
                assert p in self.queues[l]
                ahead=self.queues[l][:self.queues[l].index(p)];node=self.owners.get(l)
                if ahead:
                    assert node and node.junction_spec.fifo_policy=='partial_by_movement'
                    assert all(not self.coupled(l,self.downstream(p),self.downstream(a)) for a in ahead)
                self.queues[l].remove(p);self.states[p]='in_transit'
            elif k in (5,6):self.states[p]='completed' if k==5 else 'cancelled'
            else:raise AssertionError(('unknown event',k))
        self.offset=count
        if step:
            for l in self.links:self.carry[l]=min(self.opening[l]+self.rrate[l]-self.counts[l],math.ceil(self.rrate[l])+1.)
        physics=n.physics()
        for l,p in physics.items():
            assert p['receiving_out']==self.carry[l].hex(),('R closing',l,self.tick,p['receiving_out'],self.carry[l].hex())
            assert p['receiving_integer']==self.budget[l],('R allowance',l,self.tick)
            assert 0<=self.carry[l]<=math.ceil(self.rrate[l])+1
            assert p['entries']==self.ins[l] and p['exits']==len(self.outs[l])
            if step:
                assert p['sending_out']==self.scarry[l].hex(),('S closing',l,self.tick)
                if not self.city or self.sbudget[l]:assert p['sending_integer']==self.sbudget[l],('S allowance',l,self.tick)
            self.checks+=1
        if self.n.readiness_enabled and step:
            assert {l:p['current'] for l,p in n.readiness_state().items()}=={l:v.hex() for l,v in self.ready.items()}
        if assert_snapshot:
            state=n.snapshot()
            assert state['links']==self.members
            assert state['upstream_queues']=={l:q for l,q in self.queues.items() if q}
            expected_queues={}
            for l,queue in self.queues.items():
                for p in queue:expected_queues.setdefault(f'boundary:{l}->{self.downstream(p)}',[]).append(p)
            assert state['queues']==expected_queues
            assert state['packets']=={p:dict(demand=self.demand_ids[p],position=self.positions[p],state=self.states[p]) for p in self.states}
            assert state['pending']==[d.demand_id for d in n.demands if d.demand_id not in set(self.demand_ids.values())]
        return self.checks
