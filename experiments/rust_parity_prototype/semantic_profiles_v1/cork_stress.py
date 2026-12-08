# SPDX-License-Identifier: MPL-2.0
"""Bounded corrected stress, portable canonical archive and independent checks."""
from backend import *
from dataclasses import fields, is_dataclass
from collections.abc import Mapping


def plain(value):
    if is_dataclass(value):
        return {field.name: plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [plain(item) for item in sorted(value)]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(type(value))
from urban_cybernetics.topology.cork import load_cork_canonical_network
from urban_cybernetics.experiments.cork_city_scale import _build_engine
from urban_cybernetics.demand.cork_synthetic import build_cork_synthetic_demand,resolve_cork_weighted_routes
from urban_cybernetics.demand.scheduled_loading import ScheduledDemandLoader
from run import DemandSpec,digest
from collections import defaultdict,deque,Counter
from bisect import bisect_right
from time import perf_counter
import argparse,gzip,math,resource

def idle_credit(carry,rate,cap,start,end):
    opening=carry
    for tick in range(start,end+1):
        opening=carry;carry=min(carry+rate,cap)
        if carry==cap and tick<end:
            opening=cap;break # exact floating fixed point; remaining additions are no-ops
    return carry,opening

def audit(n,e,late,directory,guard):
    started=perf_counter();H=n.tick
    assert all(node.junction_spec.fifo_policy=='strict' for node in e.nodes.values()),'large checker supports declared strict Cork topology only'
    members={l:deque() for l in e.links};queued=set();entered={};positions={};demand_of={};terminal={}
    ins={l:[] for l in e.links};outs={l:[] for l in e.links}
    packet_ptr=n.lib.np_packets(n._engine);raw=n.lib.np_events(n._engine);count=n.lib.np_event_count(n._engine)
    index_to_link=[l.link_id for l in n.links]
    backward={l:max(1,math.ceil(link.length_m/link.backward_wave_speed_mps/link.tick_duration_seconds)) for l,link in e.links.items()}
    previous_tick=0;event_hash=hashlib.sha256();kinds=('instantiated','link_entry','link_exit','queue_entry','queue_exit','completed','cancelled')
    owners={up:node for node in e.nodes.values() for up in node.incoming_link_ids}
    allowed={(m.upstream_link_id,m.downstream_link_id) for node in e.nodes.values() for m in node.junction_spec.movement_specs}
    archive=directory/'events.jsonl.gz'
    with gzip.open(archive,'wt',encoding='utf-8') as f:
        for i in range(count):
            v=raw[i];p=f'P{v.packet+1}';l=index_to_link[v.link];t=int(v.tick);k=int(v.kind)
            assert v.sequence==i and t>=previous_tick and t<=H;previous_tick=t
            if k==0:
                assert p not in positions
                d=n.demands[packet_ptr[v.packet].demand];assert d.departure<=t
                demand_of[p]=d;positions[p]=-1
            elif k==1:
                positions[p]+=1;assert demand_of[p].route[positions[p]]==l
                assert len(ins[l])<e.links[l].declared_storage_capacity_packets+bisect_right(outs[l],t-backward[l]),('lagged storage',l,t)
                members[l].append(p);entered[p]=t;ins[l].append(t)
            elif k==2:
                assert members[l] and members[l][0]==p,('strict physical FIFO',l,p,t)
                assert t-entered[p]>=e.links[l].free_flow_ticks
                assert p not in queued
                if positions[p]+1<len(demand_of[p].route):
                    down=demand_of[p].route[positions[p]+1]
                    assert l not in owners or (l,down) in allowed
                members[l].popleft();outs[l].append(t)
            elif k==3:assert p in members[l] and p not in queued;queued.add(p)
            elif k==4:assert p in queued;queued.remove(p)
            elif k==5:assert positions[p]==len(demand_of[p].route)-1;terminal[p]='completed'
            else:raise AssertionError(('unexpected event for uncontrolled, uncancelled Cork protocol',k))
            entity=f'boundary:{l}->{index_to_link[v.downstream]}' if k in (3,4) else l
            value=dict(sequence_number=i,packet_id=p,event_type=kinds[k],entity_id=entity,physical_tick=t)
            line=json.dumps(value,sort_keys=True,separators=(',',':'))+'\n';f.write(line);event_hash.update(line.encode())
            if i%100000==0 and perf_counter()-started>guard:raise TimeoutError('independent event verification resource guard')
    physics=n.physics();R_checks=0;S_checks=0
    for l,link in e.links.items():
        r=e._parity_receiving_capacity_rate_by_link_id[l];cap=float(math.ceil(r)+1)
        initial=e._parity_receiving_capacity_carry_by_link_id[l];entries=Counter(ins[l]);exits=Counter(outs[l])
        assert entries[0]<=math.floor(initial)
        carry=initial-entries[0];last=0;opening=initial
        for t,total in sorted(entries.items()):
            if t==0:continue
            carry,_=idle_credit(carry,r,cap,last+1,t-1)
            opening=carry;assert total<=math.floor(opening),('receiving cut',l,t,total,opening)
            late_entries=late.get(l,{}).get(t,0);assert late_entries<=total
            carry=min(opening+r-(total-late_entries),cap)-late_entries
            assert 0<=carry<=cap;last=t;R_checks+=1
        if last<H:carry,opening=idle_credit(carry,r,cap,last+1,H)
        assert physics[l]['receiving_out']==carry.hex(),('receiving recurrence',l,H)
        assert physics[l]['receiving_integer']==math.floor(opening)
        assert physics[l]['entries']==len(ins[l]) and physics[l]['exits']==len(outs[l])
        assert physics[l]['raw_vacancy']==link.declared_storage_capacity_packets+bisect_right(outs[l],H-backward[l])-len(ins[l])
        rate=e._parity_sending_capacity_rate_by_link_id[l];scarry=0.;eligible=0
        due=Counter({})
        for t,v in entries.items():due[t+link.free_flow_ticks]+=v
        if due:
            for t in range(min(due),H+1):
                eligible+=due[t]-exits[t-1]
                if eligible>0:
                    available=scarry+rate;whole=math.floor(available);scarry=available-whole
                    assert exits[t]<=min(eligible,whole),('sending allowance',l,t)
                    S_checks+=1
                else:assert exits[t]==0
        assert physics[l]['sending_out']==scarry.hex(),('sending recurrence',l,H)
        if perf_counter()-started>guard:raise TimeoutError('independent account verification resource guard')
    state=n.snapshot()
    assert state['links']=={l:list(v) for l,v in members.items()}
    expected_up={l:[p for p in v if p in queued] for l,v in members.items()};expected_up={l:v for l,v in expected_up.items() if v}
    assert state['upstream_queues']==expected_up
    boundary={}
    for l,ps in expected_up.items():
        for p in ps:boundary.setdefault(f'boundary:{l}->{demand_of[p].route[positions[p]+1]}',[]).append(p)
    assert state['queues']==boundary
    assert state['packets']=={p:dict(demand=demand_of[p].demand_id,position=pos,state=terminal.get(p,'queued' if p in queued else 'in_transit')) for p,pos in positions.items()}
    admitted_ids={d.demand_id for d in demand_of.values()}
    assert state['pending']==[d.demand_id for d in n.demands if d.demand_id not in admitted_ids]
    assert len(positions)==sum(len(v) for v in members.values())+len(terminal)
    with n.reconstruct() as replay:assert replay.snapshot()==state
    with gzip.open(directory/'state.json.gz','wt',encoding='utf-8') as f:json.dump(state,f,separators=(',',':'),sort_keys=True)
    return dict(status='passed',events=count,event_stream_sha256=event_hash.hexdigest(),state_sha256=digest(state),
        per_link_final_accounts=len(physics),receiving_inflow_ticks=R_checks,sending_active_ticks=S_checks,
        admitted=len(positions),completed=len(terminal),active=len(positions)-len(terminal),pending=len(state['pending']),
        independent_event_and_physical_checks=True,native_readonly_reconstruction_matches=True,
        verification_seconds=perf_counter()-started,full_canonical_event_archive=str(archive.relative_to(HERE)))

def main():
    p=argparse.ArgumentParser();p.add_argument('--packets',type=int,default=100000);p.add_argument('--ticks',type=int,default=15000)
    p.add_argument('--guard',type=float,default=120);p.add_argument('--verification-guard',type=float,default=180)
    p.add_argument('--graph',required=True);args=p.parse_args()
    library=build();net=load_cork_canonical_network(Path(args.graph))
    d=build_cork_synthetic_demand(net,packet_count=args.packets);routes=resolve_cork_weighted_routes(net,d)
    requests=ScheduledDemandLoader(routes.resolved_manifest).scheduled_requests;e=_build_engine(net)
    directory=HERE/f'cork_{args.packets}';directory.mkdir(exist_ok=True)
    identities=dict(graph_sha256=net.topology.source_metadata.source_file_sha256,topology_hash=net.topology_hash,
        physical_profile_hash=net.physical_profile_hash,manifest_hash=d.manifest.manifest_hash,route_resolution_hash=routes.route_resolution_hash)
    original = None
    if original:
        assert identities['manifest_hash']==original['manifest_hash'] and identities['route_resolution_hash']==original['route_resolution_hash']
    with gzip.open(directory/'inputs.jsonl.gz','wt',encoding='utf-8') as f:
        def write(value):f.write(json.dumps(value,sort_keys=True,separators=(',',':'))+'\n')
        write(dict(record='identity',semantic_profile='ltm_corrected_v1',execution='city_v2_corrected_receiving',**identities))
        for l,link in e.links.items():write(dict(record='link',value=plain(link),sending_rate=e._parity_sending_capacity_rate_by_link_id[l],receiving_rate=e._parity_receiving_capacity_rate_by_link_id[l],initial_credit=e._parity_receiving_capacity_carry_by_link_id[l]))
        for node in e.nodes.values():write(dict(record='node',value=plain(node)))
        for r in requests:write(dict(record='scheduled_demand',value=plain(r)))
    n=SemanticCityRun(e,library=library,semantic_profile='ltm_corrected_v1');n.start();late=defaultdict(Counter)
    cursor=0;failure=None;status='horizon_reached';started=perf_counter()
    for tick in range(args.ticks):
        try:
            while cursor<len(requests) and requests[cursor].departure_tick<=tick:
                r=requests[cursor];pid=n.submit(DemandSpec(r.loading_demand_id,r.departure_tick,r.route_intent))
                if pid is not None:late[r.route_intent[0]][tick]+=1
                cursor+=1
            n.advance()
        except ValueError as error:failure=dict(tick=n.tick,error=str(error));status='rejected';break
        if (tick+1)%1000==0:
            print('corrected Cork',args.packets,'tick',n.tick,'seconds',round(perf_counter()-started,3),flush=True)
            if perf_counter()-started>args.guard or resource.getrusage(resource.RUSAGE_SELF).ru_maxrss>3*1024**3:
                status='resource_limit';break
    evolution=perf_counter()-started
    (directory/'late_origin_entries.json').write_text(json.dumps(dict(
        method='Observed successful runtime submission results, grouped by canonical tick and origin link.',
        counts={l:dict(v) for l,v in late.items()}),indent=2)+'\n')
    report=dict(schema='uc.corrected-cork-stress.v1',semantic_profile=n.semantic_profile,status=status,requested=args.packets,
        submitted=cursor,tick=n.tick,full_horizon_executed=n.tick==args.ticks and failure is None,failure=failure,
        identities=identities,loading_evolution_wall_seconds=evolution,
        performance_claim='Stress verification only; no paired speedup claim. Corrected semantics intentionally differ from the archived run.',
        synthetic_uncalibrated=True,all_journeys_completed=None)
    report['executed_library_sha256']=hashlib.sha256(Path(library).read_bytes()).hexdigest()
    try:
        report['validation']=audit(n,e,late,directory,args.verification_guard) if failure is None else dict(status='not_certified',reason='partly executed rejected tick is not a valid checkpoint')
        if report['validation']['status']=='passed':report['all_journeys_completed']=report['validation']['completed']==args.packets
    except (AssertionError,TimeoutError) as error:
        report['validation']=dict(status='failed' if isinstance(error,AssertionError) else 'resource_limit',error=str(error))
    finally:
        n.close();report['protection']=preserved()
        (directory/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report),flush=True)
    if report['validation']['status']=='failed':raise SystemExit(1)

if __name__=='__main__':main()
