# SPDX-License-Identifier: MPL-2.0
"""Independent event fold and LTM account recurrence; never invokes the engine.

Only immutable physical/routes configuration, actual input declarations and the
portable event archive derive expectations. Native terminal state is compared
afterward. No native credit/allocation/membership oracle supplies expectations.
"""
from support import *
from collections import deque,defaultdict
import argparse,mmap,struct,itertools,heapq,resource
from contextlib import nullcontext

def require(value,label,*details):
    if not value:raise AssertionError((label,*details))

def audit(directory,guard=240.):
    started=time.perf_counter();directory=Path(directory);report=json.loads((directory/'report.json').read_text())
    c,meta=read_case(report['case']);nl=len(c['links']);H=report['final']['tick'];start=report['window_start_tick']
    demands=np.fromfile(directory/'demands.bin',dtype=DEMAND_DTYPE);nd=len(demands)
    expected={n:np.zeros(nd,dtype=PACKET_DTYPE[n]) for n in PACKET_DTYPE.names}
    pos=np.full(nd,-1,dtype=np.int64);loc=np.full(nd,-1,dtype=np.int64)
    q=np.zeros(nd,dtype=bool);members=[deque() for _ in range(nl)];queue_heaps=[[] for _ in range(nl)]
    ins=np.zeros(nl,dtype=np.int64);outs=np.zeros(nl,dtype=np.int64);released=np.zeros(nl,dtype=np.int64)
    occupancy=np.zeros(nl,dtype=np.int64);eligible=np.zeros(nl,dtype=np.int64)
    due=defaultdict(list);release=defaultdict(list)
    sr=c['physics']['sending'];rr=c['physics']['receiving'];carry=c['physics']['initial'].copy();scarry=np.zeros(nl)
    cap=np.ceil(rr)+1;storage=c['links']['storage'];lags=c['links']['lag'];backward=c['physics']['lag']
    allowed={int(m['upstream'])<<32|int(m['downstream']) for m in c['movements']}
    require(np.all(c['movements']['priority']==1),'unsupported priority')
    require(np.all(c['movements']['signal']==NONE) and not np.any(c['movements']['conflict_mask']) and not np.any(c['movements']['lane_mask']),'unsupported controls/resources')
    rows=np.fromfile(directory/'ticks.bin',dtype=ROW_DTYPE);require(len(rows)==H,'tick rows')
    admitted=completed=queued=sequence=0;prev_tick=0;cohort=np.zeros(nd,dtype=bool)
    exited=np.zeros(nd,dtype=bool);transferred=np.zeros(nd,dtype=bool)
    if start==0:cohort[:]=False
    final_budget=np.floor(carry).astype(np.int64);opening=carry.copy();sb=np.zeros(nl,dtype=np.int64)
    replayed_tick_checks=0;receiving_entry_checks=0;fifo_checks=0;movement_checks=0
    with (directory/'events.bin').open('rb') as f:
        # Keep the mapping alive through the borrowed struct iterator. A NumPy
        # memmap releases it after outstanding views, including on rejection.
        with nullcontext(np.memmap(directory/'events.bin',mode='r',dtype='u1')) as raw:
            iterator=iter(itertools.groupby(struct.iter_unpack('<QQIIII',raw),key=lambda e:e[1]))
            group=next(iterator,None)
            for tick in range(H+1):
                if tick:
                    if tick in due:eligible+=np.bincount(due.pop(tick),minlength=nl)
                    if tick in release:released+=np.bincount(release.pop(tick),minlength=nl)
                    enabled=eligible>0
                    available=scarry[enabled]+sr[enabled];sb.fill(0);sb[enabled]=np.floor(available).astype(np.int64)
                    scarry[enabled]=available-np.floor(available)
                    opening=carry.copy();final_budget=np.floor(opening).astype(np.int64)
                rents=np.zeros(nl,dtype=np.int64);origin_entries=np.zeros(nl,dtype=np.int64);sexits=np.zeros(nl,dtype=np.int64)
                origins=events_this_tick=transfers_this_tick=exits_this_tick=0;flow_links=set();flow_nodes=set();open_exit=None
                require(group is None or group[0]>=tick,'event tick outside chronology',tick)
                if group is not None and group[0]==tick:
                    for seq,t,p,l,down,kind in group[1]:
                        require(seq==sequence and t>=prev_tick and t==tick,'event chronology',seq,t,tick)
                        sequence+=1;prev_tick=t;events_this_tick+=1
                        require(p<nd and l<nl,'event range',p,l)
                        if open_exit is not None:
                            oldp,up=open_exit;require(p==oldp and kind in (1,5),'unsealed departure',p,oldp,kind)
                            if kind==1:
                                require((up<<32|l) in allowed,'junction movement',up,l,t)
                                require(c['heads'][up]==c['tails'][l],'route continuity',up,l)
                                transfers_this_tick+=1;movement_checks+=1;flow_links.add(up);flow_nodes.add(int(c['heads'][up]))
                                if tick>start:transferred[p]=True
                            open_exit=None
                        if kind==0:
                            require(p==admitted and pos[p]==-1,'instantiation identity',p,admitted)
                            require(int(demands[p]['departure'])==tick,'demand release',p,tick)
                            expected['demand'][p]=p;expected['status'][p]=1;admitted+=1;origins+=1
                        elif kind==1:
                            require(p<admitted and expected['status'][p]<3 and loc[p]==-1,'duplicate/nonlive entry',p)
                            source=int(demands[p]['source']);a=int(c['route_offsets'][source]);b=int(c['route_offsets'][source+1])
                            pos[p]+=1;require(a+pos[p]<b and int(c['routes'][a+pos[p]])==l,'route position',p,l,pos[p])
                            require(rents[l]<final_budget[l],'receiving_budget',l,tick,int(rents[l]),int(final_budget[l]))
                            require(ins[l]<storage[l]+released[l],'backward_storage',l,tick,int(ins[l]),int(released[l]))
                            rents[l]+=1;ins[l]+=1;receiving_entry_checks+=1;occupancy[l]+=1
                            if pos[p]==0:origin_entries[l]+=1
                            members[l].append(p);loc[p]=l;expected['position'][p]=pos[p];expected['status'][p]=1
                            expected['entry_tick'][p]=tick;expected['entry_sequence'][p]=seq
                            due[tick+int(lags[l])].append(l)
                        elif kind==2:
                            require(loc[p]==l and len(members[l]) and members[l][0]==p,'strict_FIFO',p,l,tick)
                            require(not q[p],'exit remains queued',p,l)
                            require(tick-int(expected['entry_tick'][p])>=lags[l],'free_flow',p,l,tick)
                            require(sexits[l]<sb[l],'sending_budget',l,tick,int(sexits[l]),int(sb[l]))
                            members[l].popleft();loc[p]=-1;occupancy[l]-=1;eligible[l]-=1
                            sexits[l]+=1;outs[l]+=1;release[tick+int(backward[l])].append(l)
                            fifo_checks+=1;exits_this_tick+=1;open_exit=(p,l)
                            if tick>start:exited[p]=True
                        elif kind==3:
                            require(loc[p]==l and not q[p],'queue enrollment',p,l)
                            source=int(demands[p]['source']);a=int(c['route_offsets'][source]);b=int(c['route_offsets'][source+1])
                            require(a+pos[p]+1<b and int(c['routes'][a+pos[p]+1])==down,'queue boundary',p,down)
                            q[p]=True;queued+=1;expected['status'][p]=2;expected['queued'][p]=1
                            heapq.heappush(queue_heaps[l],(int(expected['entry_sequence'][p]),p))
                        elif kind==4:
                            require(loc[p]==l and q[p] and queue_heaps[l] and queue_heaps[l][0][1]==p,'strict_queue_FIFO',p,l)
                            source=int(demands[p]['source']);a=int(c['route_offsets'][source]);b=int(c['route_offsets'][source+1])
                            require(a+pos[p]+1<b and int(c['routes'][a+pos[p]+1])==down,'queue exit boundary',p,down)
                            heapq.heappop(queue_heaps[l]);q[p]=False;queued-=1;expected['queued'][p]=0;expected['status'][p]=1
                        elif kind==5:
                            source=int(demands[p]['source']);length=int(c['route_offsets'][source+1]-c['route_offsets'][source])
                            require(loc[p]==-1 and pos[p]==length-1 and expected['status'][p]<3,'completion',p)
                            expected['status'][p]=3;completed+=1
                        else:raise AssertionError(('unsupported event kind',kind))
                    require(open_exit is None,'unsealed final departure',tick)
                    group=next(iterator,None)
                require(np.all(rents<=final_budget),'receiving aggregate',tick)
                require(np.all(eligible>=0),'negative eligible population',tick)
                carry=np.minimum(opening+rr-(rents-origin_entries),cap)-origin_entries if tick else carry-origin_entries
                require(np.all(carry>=0) and np.all(carry<=cap),'receiving carry bounds',tick)
                require(int(occupancy.sum())==admitted-completed,'conservation',tick)
                if tick:
                    row=rows[tick-1]
                    truth=dict(tick=tick,active_before_refill=admitted-completed-origins,active=admitted-completed,admitted=admitted,completed=completed,pending=0,
                        queued=queued,transfers=transfers_this_tick,exits=exits_this_tick,origins=origins,events=events_this_tick,
                        occupied_links=int(np.count_nonzero(occupancy)),transfer_links=len(flow_links),transfer_nodes=len(flow_nodes))
                    for name,value in truth.items():require(int(row[name])==value,'native observation mismatch',name,tick,int(row[name]),value)
                    replayed_tick_checks+=1
                if tick==start:cohort=(expected['status']>0)&(expected['status']<3)
                if tick%256==0 and time.perf_counter()-started>guard:raise TimeoutError('independent verification guard')
            require(group is None,'events beyond final horizon')
    require(admitted==nd,'all released declarations accounted',admitted,nd)
    require((directory/'pending.bin').stat().st_size==0,'unexpected pending state')
    actual=np.fromfile(directory/'packets.bin',dtype=PACKET_DTYPE)
    require(len(actual)==nd,'packet ledger size')
    for key,values in expected.items():require(np.array_equal(actual[key],values),'native packet reconstruction',key)
    for name,expected_members in [('members.bin',members),('queues.bin',[[p for p in group if q[p]] for group in members])]:
        offsets=np.fromfile(directory/name,dtype='<u8',count=nl+1)
        ids=np.fromfile(directory/name,dtype='<u4',offset=8*(nl+1))
        require(len(ids)==int(offsets[-1]),'membership size',name)
        for link,ps in enumerate(expected_members):require(list(ids[offsets[link]:offsets[link+1]])==list(ps),'membership reconstruction',name,link)
    physics=np.fromfile(directory/'physics.bin',dtype=PHYSICS_DTYPE)
    require(len(physics)==nl,'physics ledger size')
    for name,values in [('entries',ins),('exits',outs),('raw_vacancy',storage.astype(np.int64)+released-ins),('receiving_integer',final_budget),
        ('receiving_in',opening),('receiving_out',carry),('sending_out',scarry),('backward_lag',backward)]:
        equal=np.array_equal(physics[name].view('<u8'),values.view('<u8')) if np.issubdtype(physics[name].dtype,np.floating) else np.array_equal(physics[name],values)
        if not equal:
            bad=np.flatnonzero(physics[name]!=values)
            raise AssertionError(('final independent physics account',name,bad[:5].tolist(),physics[name][bad[:5]].tolist(),values[bad[:5]].tolist()))
    vacancy=np.maximum(storage.astype(np.int64)+released-ins,0)
    require(np.array_equal(physics['receiving_slots'],np.minimum(vacancy,final_budget-rents)),'final receiving residual')
    cohort_count=int(cohort.sum());cohort_exited=int(np.count_nonzero(cohort&exited));cohort_transferred=int(np.count_nonzero(cohort&transferred))
    for key,value in [('events',sequence),('active',admitted-completed),('completed',completed),('cohort_count',cohort_count),
        ('cohort_exited',cohort_exited),('cohort_transferred',cohort_transferred),('unique_exited',int(exited.sum())),('unique_transferred',int(transferred.sum()))]:
        require(report['final'][key]==value,'final observer census',key,value)
    result=dict(schema='uc.high-occupancy-independent-audit.v1',status='passed',case=report['case'],target=report['target'],
        admitted=admitted,completed=completed,active=admitted-completed,pending=0,events=sequence,
        exact_receiving_entry_checks=receiving_entry_checks,strict_fifo_exit_checks=fifo_checks,admissible_junction_transfers=movement_checks,
        event_reconstructed_ticks=replayed_tick_checks,independent_final_physics_links=nl,
        cohort_count=cohort_count,cohort_exited=cohort_exited,cohort_transferred=cohort_transferred,
        native_packet_membership_queue_and_account_state_matches=True,
        receiving_spec='Opening frozen cut shared by junction entries and post-step origins; exact f64 closing recurrence including late debits. Every entry checks lagged storage.',
        verification_seconds=time.perf_counter()-started,peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return result

def main():
    p=argparse.ArgumentParser();p.add_argument('directory');p.add_argument('--guard',type=float,default=240.);a=p.parse_args()
    directory=Path(a.directory)
    try:result=audit(directory,a.guard)
    except (AssertionError,TimeoutError) as e:
        dump(directory/'verification.json',dict(status='failed',error=str(e)));raise
    dump(directory/'verification.json',result);print(json.dumps(result),flush=True)

if __name__=='__main__':main()
