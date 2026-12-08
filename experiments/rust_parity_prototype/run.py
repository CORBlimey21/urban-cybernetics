# SPDX-License-Identifier: MPL-2.0
"""Bounded differential, event-reconstruction and performance experiment."""
from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT/'src'))
from adapter import ParityRun, DemandSpec, build, load_library, shared
from urban_cybernetics.config import ACADEMIC_LTM_PARITY_PROFILE_ID
from urban_cybernetics.core import DemandDeclaration, Link, Node, JunctionSpec, MovementSpec
from urban_cybernetics.loading import LoadingEngine
from urban_cybernetics.loading.engine import EventCacheConsistencyError

LIBRARY=HERE/('target/release/libuc_rust_parity_prototype.'+('dylib' if platform.system()=='Darwin' else 'so'))

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def normalized(value):return json.loads(json.dumps(value))
def equal(a,b,label):
    if a!=b:
        if isinstance(a,list) and isinstance(b,list):
            for i,(x,y) in enumerate(zip(a,b)):
                if x!=y:raise AssertionError(f'{label} at {i}: Rust={x!r}, Python={y!r}')
        raise AssertionError(f'{label}: Rust={a!r}, Python={b!r}')
def python_events(e):return [(x.sequence_number,x.packet_id,x.event_type.value,x.entity_id,x.physical_tick) for x in e.event_log]
def python_snapshot(e):
    return dict(tick=e.current_tick,packets={pid:dict(demand=p.demand_id,position=e._packet_route_index[pid],state=p.lifecycle_state.value) for pid,p in e.packets.items()},links={l:list(e.packet_ids_on_link(l)) for l in sorted(e.links)},pending=[d.demand_id for d in e.pending_demands],queues={k:list(v) for k,v in e._queues.items() if v},upstream_queues={k:list(v) for k,v in e._queued_packet_ids_by_upstream_link.items() if v})
def python_physics(e):
    result={}
    for l in sorted(e.links):
        p=e.links[l];v=e._current_parity_link_receiving_view(l,already_accepted_count=0)
        from math import ceil
        lag=max(1,ceil((p.length_m/p.backward_wave_speed_mps)/p.tick_duration_seconds))
        result[l]=dict(sending_in=e._parity_sending_capacity_carry_in_by_link_id[l].hex(),sending_out=e._parity_sending_capacity_carry_by_link_id[l].hex(),receiving_in=e._parity_receiving_capacity_carry_in_by_link_id[l].hex(),receiving_out=e._parity_receiving_capacity_carry_by_link_id[l].hex(),entries=e._cumulative_link_entries(l,e.current_tick),exits=e._cumulative_link_exits(l,e.current_tick),raw_vacancy=p.declared_storage_capacity_packets+e._cumulative_link_exits(l,e.current_tick-lag)-e._cumulative_link_entries(l,e.current_tick),sending_integer=e._parity_sending_integer_capacity_by_link_id[l],receiving_integer=e._parity_receiving_integer_capacity_by_link_id[l],receiving_slots=v.available_receiving_slots,backward_lag=lag)
    return result

def python_traces(e):
    result=[]
    for trace in e.node_transfer_traces():
        row=asdict(trace)
        row['priority_deficit_by_movement_id']=[[m,v.hex()] for m,v in trace.priority_deficit_by_movement_id]
        result.append(row)
    return normalized(result)

@dataclass
class Case:
    name:str
    kwargs:dict
    demands:tuple[DemandSpec,...]
    horizon:int
    actions:tuple=()

class Recorder(LoadingEngine):
    instances=[]
    def __init__(self,*a,**kw):
        super().__init__(*a,**kw)
        self.record_kwargs=dict(kw)
        if a:self.record_kwargs['links']=a[0]
        self.record_demands=[];self.actions=[];Recorder.instances.append(self)
    def instantiate(self,d,*a,**kw):
        if self.current_tick:raise ValueError('capture requires all demand declarations at tick zero')
        self.record_demands.append(DemandSpec(d.demand_id,d.departure_tick,d.route_intent))
        return super().instantiate(d,*a,**kw)
    def set_receiving_open(self,*args):
        self.actions.append((self.current_tick,'gate',*args));return super().set_receiving_open(*args)

def captured_cases():
    from urban_cybernetics.canonical_validation import analytical_ltm,composition,desouza_figure9
    Recorder.instances=[]
    results=[]
    for module,func in ((analytical_ltm,analytical_ltm.analytical_validation_results),(composition,composition.run_composition_validation_case),(desouza_figure9,desouza_figure9.run_figure9_equal_priority),(desouza_figure9,desouza_figure9.run_figure9_asymmetric_priority)):
        with patch.object(module,'LoadingEngine',Recorder):result=func()
        if module is analytical_ltm:
            results.extend([dict(name=r.scenario_id,status=r.status,comparisons=len(r.comparisons)) for r in result])
            assert all(r.is_pass for r in result)
    cases=[]
    names=[x['name'] for x in results]+['M8-COMP-NET-01','desouza_figure9_equal','desouza_figure9_equal_repeat','desouza_figure9_asymmetric','desouza_figure9_asymmetric_repeat']
    assert len(names)==len(Recorder.instances)
    for name,e in zip(names,Recorder.instances):cases.append(Case(name,e.record_kwargs,tuple(e.record_demands),e.current_tick,tuple(e.actions)))
    return cases,results

def physical(link,*,s=4,r=4,storage=30,ff=1,bw=2):
    # Resolved metadata are intentionally independent in stress cases; not calibrated.
    return Link(link,free_flow_ticks=ff,declared_sending_capacity_per_tick=s,declared_receiving_capacity_per_tick=r,declared_storage_capacity_packets=storage,length_m=10.,lane_count=1,free_flow_speed_mps=10./ff,backward_wave_speed_mps=10./bw,jam_density_veh_per_km_per_lane=100.,capacity_veh_per_hour_per_lane=1200.)
def kwargs(links,nodes=(),sending=None,receiving=None,initial=None):
    return dict(links={l.link_id:l for l in links},nodes=tuple(nodes),model_profile_id=ACADEMIC_LTM_PARITY_PROFILE_ID,parity_sending_capacity_vehicles_per_tick_by_link=sending,parity_receiving_capacity_vehicles_per_tick_by_link=receiving,parity_initial_receiving_credit_by_link=initial)
def demands(routes,departures=None):return tuple(DemandSpec(f'D{i}',0 if departures is None else departures[i],tuple(r)) for i,r in enumerate(routes))
def cases_extra():
    cases=[]
    for rate in (0.,.1,.3,.5,1.5,2.75):
        for initial in dict.fromkeys((0.,rate,min(rate+1.,__import__('math').ceil(rate)+1.))):
            cases.append(Case(f'fraction-{rate}-initial-{initial}',kwargs([physical('A',s=20,r=20),physical('B',s=20,r=20)],sending={'A':rate,'B':rate},receiving={'A':rate,'B':rate},initial={'B':initial}),demands([('A','B')]*12),75))
    for lag in (1,2,3,7):
        cases.append(Case(f'backward-lag-{lag}',kwargs([physical('A'),physical('B',storage=1,bw=lag)]),demands([('B',),('A','B'),('A','B')]),20))
    for fifo in ('strict','partial_by_movement'):
        spec=JunctionSpec('N',('A','B'),('C','D'),movement_specs=(MovementSpec('B','D',priority_weight=3,conflict_resource_ids=('cross',)),MovementSpec('A','C',priority_weight=2,lane_group_ids=('lane',),signal_group_id='green'),MovementSpec('A','D',lane_group_ids=('lane2',)),MovementSpec('B','C',conflict_resource_ids=('cross',))),lane_group_ids=('lane','lane2'),conflict_resource_ids=('cross','spare'),fifo_policy=fifo)
        node=Node('N',spec.incoming_link_ids,spec.outgoing_link_ids,junction_spec=spec)
        actions=((0,'gate','C',False),(0,'signal','green',True),(3,'gate','C',True),(4,'capacity','N',0,'cross',0),(7,'capacity','N',0,'cross',2),(8,'signal','green',False),(12,'signal','green',True),(13,'movement','N','movement:A->D',False),(16,'movement','N','movement:A->D',True),(17,'capacity','N',1,'lane2',0),(20,'capacity','N',1,'lane2',3),(22,'cancel','P1'))
        cases.append(Case('general-MIMO-'+fifo,kwargs([physical(x,s=6,r=6) for x in 'ABCD'],(node,),sending={'A':2.5,'B':1.5},receiving={'C':1.5,'D':.5}),demands([('A','C'),('A','D'),('B','D'),('B','C')]*12),90,actions[:-1]))
    # Undeclared movement, disconnected implicit fallback, unused declarations.
    spec=JunctionSpec('N',('A',),('B','C'),movement_specs=(MovementSpec('A','C'),))
    cases.append(Case('undeclared-movement',kwargs([physical(x) for x in 'ABCDE'],(Node('N',('A',),('B','C'),junction_spec=spec),)),demands([('A','B'),('A','C'),('D','E')]),12))
    cases.append(Case('cancel-queued-and-ineligible',kwargs([physical('A',ff=4),physical('B',storage=1)]),demands([('A','B')]*9),30,((0,'gate','B',False),(1,'cancel','P2'),(5,'cancel','P1'),(7,'gate','B',True))))
    # Terminal head consumes service opportunities and can block a transfer this tick.
    cases.append(Case('terminal-head-prefix',kwargs([physical('A'),physical('B')]),demands([('A',),('A','B'),('A',),('A','B')]),15))
    for route in (('A','A'),('A','B','A','B')):
        cases.append(Case('cycle-'+''.join(route),kwargs([physical('A'),physical('B')]),demands([route]*8),45))
    cases.append(Case('no-demand',kwargs([physical('A')]),(),15))
    return cases

def random_case(seed):
    rng=random.Random(seed)
    names='ABCDEF';links=[physical(x,s=rng.randrange(1,7),r=rng.randrange(1,7),storage=rng.randrange(2,18),ff=rng.randrange(1,4),bw=rng.randrange(1,6)) for x in names]
    movements=[MovementSpec(a,b,priority_weight=rng.randrange(1,5),lane_group_ids=(('lane',) if rng.random()<.3 else ()),conflict_resource_ids=(('cross',) if rng.random()<.3 else ()),signal_group_id='green' if rng.random()<.2 else None) for a in 'AB' for b in 'CD']
    rng.shuffle(movements)
    spec=JunctionSpec('N',('B','A'),('D','C'),movement_specs=tuple(movements),lane_group_ids=('lane',),conflict_resource_ids=('cross',),fifo_policy=rng.choice(('strict','partial_by_movement')))
    node=Node('N',spec.incoming_link_ids,spec.outgoing_link_ids,junction_spec=spec)
    node2=Node('Z',('C','D'),('E',))
    rates=(0.,.1,.3,.5,1.,1.5,2.75,4.)
    routes=[];deps=[]
    for i in range(35):
        route=[rng.choice('AB'),rng.choice('CD'),'E']
        if rng.random()<.15:route=[rng.choice('EF')]
        routes.append(tuple(route));deps.append(rng.randrange(12))
    actions=[(0,'signal','green',True),(3,'gate','C',False),(8,'gate','C',True),(9,'capacity','N',0,'cross',0),(14,'capacity','N',0,'cross',2),(18,'capacity','N',1,'lane',2),(21,'signal','green',False),(25,'signal','green',True)]
    return Case(f'random-{seed}',kwargs(links,(node2,node),sending={x:rng.choice(rates) for x in names},receiving={x:rng.choice(rates) for x in names}),demands(routes,deps),65,tuple(actions))

def apply(e,n,action):
    kind,*args=action
    if kind=='gate':e.set_receiving_open(*args);n.gate(*args)
    elif kind=='cancel':e.cancel_packet(*args);n.cancel(*args)
    elif kind=='signal':e.set_signal_group_open(*args);n.signal(*args)
    elif kind=='movement':e.set_movement_governance_open(*args);n.movement(*args)
    elif kind=='capacity':
        node,kind,resource,value=args
        (e.set_conflict_resource_capacity if kind==0 else e.set_lane_group_capacity)(node,resource,value)
        n.capacity(*args)
    else:raise ValueError(kind)

def reconstruct_check(e,n,label):
    with n.reconstruct(n.encode_events(python_events(e))) as rebuilt:
        equal(rebuilt.events(),python_events(e),label+' replay events')
        equal(rebuilt.snapshot(),python_snapshot(e),label+' event-derived state')
        for link,i in n.link_index.items():
            for tick in range(e.current_tick+1):
                for kind in (0,1):
                    source=e._cumulative_link_entries if kind==0 else e._cumulative_link_exits
                    equal(rebuilt.lib.pp_count_at(rebuilt._engine,i,kind,tick),source(link,tick),label+' event-derived counts')
        if rebuilt.lib.np_advance(rebuilt._engine,1)==0:raise AssertionError('reconstructed snapshot was mutable')

def verify_case(case,lib):
    e=LoadingEngine(**case.kwargs)
    with ParityRun(e,case.demands,library=lib) as n:
        # Tick-zero controls precede initial admission for captured fixtures.
        for action in case.actions:
            if action[0]==0:apply(e,n,action[1:])
        for d in case.demands:e.instantiate(DemandDeclaration(d.demand_id,d.departure,d.route))
        n.start()
        history=[];checks=0;replays=0;status='pass';failure=None
        for tick in range(case.horizon+1):
            label=f'{case.name} t={tick}'
            equal(n.events(),python_events(e),label+' events')
            equal(n.snapshot(),python_snapshot(e),label+' state')
            equal(n.physics(),python_physics(e),label+' physics')
            equal(n.traces(),python_traces(e),label+' junction traces')
            history.append(digest([n.physics(),n.traces()]));checks+=1
            if case.horizon<100 or tick in (0,case.horizon//2,case.horizon):
                reconstruct_check(e,n,label);replays+=1
            for action in case.actions:
                if action[0]==tick and tick:apply(e,n,action[1:])
            equal(n.events(),python_events(e),label+' action events')
            equal(n.snapshot(),python_snapshot(e),label+' action state')
            if tick==case.horizon:break
            try:e.step()
            except EventCacheConsistencyError as error:
                try:n.advance()
                except ValueError as native_error:
                    equal(n.events(),python_events(e),label+' failure events')
                    equal(n.snapshot(),python_snapshot(e),label+' failure state')
                    equal(n.physics(),python_physics(e),label+' failure physics')
                    equal(n.traces(),python_traces(e),label+' failure traces')
                    status='matched_reference_failure';failure=dict(tick=e.current_tick,python=str(error),rust=str(native_error));break
                raise AssertionError(label+' Rust did not reject the reference queue-order failure')
            n.advance()
        if status=='pass':assert e.check_conservation()
        return dict(name=case.name,status=status,failure=failure,ticks_checked=checks,event_reconstructions=replays,event_count=len(n.events()),event_sha256=digest(n.events()),state_sha256=digest(n.snapshot()),physics_trace_sha256=digest(history),instantiated=len(e.packets),completed=sum(p.lifecycle_state.value=='completed' for p in e.packets.values()),pending=len(e.pending_demands))

def check_protected():
    base=json.loads((HERE/'protected_baseline.json').read_text())
    changed=[p for p,h in base['files'].items() if not (ROOT/p).is_file() or hashlib.sha256((ROOT/p).read_bytes()).hexdigest()!=h]
    assert not changed,changed
    assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()==base['git_head']
    status=subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],cwd=ROOT,text=True)
    status=''.join(l+'\n' for l in status.splitlines() if not l[3:].startswith('experiments/rust_parity_prototype/'))
    assert status==base['initial_status'], 'pre-existing Git status changed'
    archived={}
    if (HERE/'continuation_baseline.json').exists():
        archived=json.loads((HERE/'continuation_baseline.json').read_text())['archived_files']
        for path,expected in archived.items():
            assert hashlib.sha256((HERE/path).read_bytes()).hexdigest()==expected,path
    readiness_archive={}
    if (HERE/'readiness_baseline.json').exists():
        readiness_archive=json.loads((HERE/'readiness_baseline.json').read_text())['archived_files']
        for path,expected in readiness_archive.items():
            assert hashlib.sha256((HERE/path).read_bytes()).hexdigest()==expected,path
    return dict(files_checked=len(base['files']),archived_files_checked=len(archived)+len(readiness_archive),unchanged=True,git_head=base['git_head'])

def main():
    p=argparse.ArgumentParser();p.add_argument('--verify',action='store_true');p.add_argument('--random-cases',type=int,default=100);p.add_argument('--one',default=None)
    args=p.parse_args()
    metadata=build();lib=load_library(metadata['library'])
    canonical,analytical=captured_cases();cases=canonical+cases_extra()+[random_case(i) for i in range(args.random_cases)]
    if args.one:cases=[c for c in cases if args.one in c.name]
    results=[]
    for c in cases:
        r=verify_case(c,lib);results.append(r);print(c.name,r['status'],r['ticks_checked'],flush=True)
    report=dict(created_utc=datetime.now(timezone.utc).isoformat(),build=metadata,analytical_reference_checks=analytical,cases=results,totals=dict(cases=len(results),passed=sum(r['status']=='pass' for r in results),matched_reference_failures=sum(r['status']!='pass' for r in results),ticks_checked=sum(r['ticks_checked'] for r in results),event_reconstructions=sum(r['event_reconstructions'] for r in results)),protection=check_protected())
    if not args.one:(HERE/'scenarios.json').write_text(json.dumps([asdict(c) for c in cases],indent=2)+'\n')
    (HERE/('verification.json' if not args.one else 'selected_verification.json')).write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report['totals']))

if __name__=='__main__':main()
