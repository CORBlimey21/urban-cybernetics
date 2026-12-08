# SPDX-License-Identifier: MPL-2.0
"""Immutable Cork and explicitly synthetic periodic-grid workload inputs."""
from support import *
import argparse,random,resource,math

def write_case(name,arrays,meta,started):
    directory=OUTPUT/'cases';directory.mkdir(parents=True, exist_ok=True)
    path=case_path(name);assert not path.with_suffix('.npz').exists(),'retain existing inputs; choose a new name'
    # Validate route connectivity independently of the kernel's configuration.
    for source in range(len(arrays['links'])):
        route=arrays['routes'][arrays['route_offsets'][source]:arrays['route_offsets'][source+1]]
        assert route[0]==source and len(route)>0
        assert np.array_equal(arrays['heads'][route[:-1]],arrays['tails'][route[1:]])
    np.savez(path.with_suffix('.npz'),**arrays)
    links=arrays['links'];p=arrays['physics']
    meta.update(schema='uc.high-occupancy-input.v1',case=name,semantic_profile='ltm_corrected_v1',
        arrays_sha256=sha(path.with_suffix('.npz')),links=len(links),nodes=len(arrays['nodes']),
        total_storage=int(links['storage'].sum()),free_flow_population_at_link_capacity=float(np.sum(p['sending']*links['lag'])),
        aggregate_link_capacity_per_tick=float(p['sending'].sum()),tick_seconds=.04,
        route_link_count=dict(minimum=int(np.diff(arrays['route_offsets']).min()),maximum=int(np.diff(arrays['route_offsets']).max())),
        preparation_seconds=time.perf_counter()-started,preparation_peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        origin_protocol='Every eligible link is a possible external origin. Current-tick releases are shaped by observed vacancies, physical receiving allowance, a soft storage-proportional occupancy ceiling and the global active target. Every release passes unchanged admission. Finite journeys complete normally; replacement journeys have new IDs. No seeding/cancellation/pending-as-active.',
        random_seed=20261024,synthetic_uncalibrated=True,
        capabilities=dict(fifo='strict',junction='general allocator; all declared movements; equal priorities',signals=False,lane_or_conflict_resources=False,receiving='shared origin/junction cut; corrected temporal accounting',event_retention='full'))
    dump(path.with_suffix('.json'),meta);print(name,meta['links'],meta['total_storage'],meta['preparation_seconds'],flush=True)

def cork():
    started=time.perf_counter()
    from topology_fast import load_cork_canonical_network
    graph=Path(os.environ.get('UC_CORK_GRAPHML', ROOT/'external/pinned/cork_full_drive.graphml'))
    network=load_cork_canonical_network(graph);plan=abi.compile_plan(network)
    arrays={name:np.frombuffer(getattr(plan,name),dtype=np.dtype(typ)).copy() for name,typ in
        [('links',abi.shared.CLink),('physics',abi.PhysicsInit),('nodes',abi.NodeInit),('indices',ct.c_uint32),('movements',abi.MovementConfig)]}
    node_ids=sorted(n.node_id for n in network.topology.nodes);ni={n:i for i,n in enumerate(node_ids)}
    topology={l.link_id:l for l in network.topology.links};ids=plan.link_ids
    arrays['tails']=np.array([ni[topology[l].tail_node_id] for l in ids],dtype='<u4')
    arrays['heads']=np.array([ni[topology[l].head_node_id] for l in ids],dtype='<u4')
    outgoing=[[] for _ in node_ids]
    for i,node in enumerate(arrays['tails']):outgoing[node].append(i)
    rng=random.Random(20261024);flat=[];offsets=[0]
    for source in range(len(ids)):
        path=[source]
        for _ in range(3):
            last=path[-1];options=outgoing[arrays['heads'][last]]
            if not options:break
            forward=[l for l in options if arrays['heads'][l]!=arrays['tails'][last] and l not in path]
            choices=forward or options
            path.append(rng.choices(choices,weights=[float(arrays['physics']['receiving'][l]) for l in choices],k=1)[0])
        flat.extend(path);offsets.append(len(flat))
    arrays['routes']=np.array(flat,dtype='<u4');arrays['route_offsets']=np.array(offsets,dtype='<u4')
    order=list(range(len(ids)));rng.shuffle(order);arrays['order']=np.array(order,dtype='<u4')
    scc=set(network.largest_scc_node_ids)
    inside=np.array([topology[l].tail_node_id in scc and topology[l].head_node_id in scc for l in ids])
    write_case('cork',arrays,dict(kind='Cork unchanged engineering physical profile',source_graph_sha256=sha(graph),
        topology_hash=network.topology_hash,physical_profile_hash=network.physical_profile_hash,source_provenance_hash=network.source_provenance_hash,
        largest_scc_nodes=len(scc),largest_scc_links=int(inside.sum()),largest_scc_storage=int(arrays['links']['storage'][inside].sum()),
        largest_scc_free_flow_population_at_capacity=float(np.sum(arrays['physics']['sending'][inside]*arrays['links']['lag'][inside])),
        link_ids=ids,node_ids=node_ids,route_policy='Seeded capacity-weighted four-link finite walks; avoid immediate reversal/repeated links when another outgoing link exists. Shorten at dead ends. Engineered distributed local journeys, not calibrated OD.',
        physical_parameters='All Cork link lengths, lanes, speeds, tick size, sending/receiving rates, storage, backward lags, initial credits and junctions unchanged.'),started)

def grid(side,name):
    started=time.perf_counter();nn=side*side;nl=2*nn
    links=np.zeros(nl,dtype=np.dtype(abi.shared.CLink));links['lag']=300;links['sending']=links['receiving']=1;links['storage']=18
    physics=np.zeros(nl,dtype=np.dtype(abi.PhysicsInit));physics['lag']=600;physics['sending']=physics['receiving']=.02
    rng=np.random.default_rng(20261024);order=rng.permutation(nl).astype('<u4')
    phases=np.empty(nl,dtype=np.int64);phases[order]=np.arange(nl)%50
    physics['initial']=.02*(phases+1)
    tails=np.repeat(np.arange(nn,dtype='<u4'),2)
    nodespace=np.arange(nn);row=nodespace//side;col=nodespace%side
    heads=np.empty(nl,dtype='<u4');heads[0::2]=row*side+(col+1)%side;heads[1::2]=((row+1)%side)*side+col
    nodes=np.zeros(nn,dtype=np.dtype(abi.NodeInit));indices=np.empty(4*nn,dtype='<u4');movements=np.zeros(4*nn,dtype=np.dtype(abi.MovementConfig))
    for node in range(nn):
        r,c=divmod(node,side);incoming=[2*(r*side+(c-1)%side),2*(((r-1)%side)*side+c)+1];outgoing=[2*node,2*node+1]
        indices[4*node:4*node+4]=incoming+outgoing;nodes[node]=(4*node,2,4*node+2,2,4*node,4)
        for k,(a,b) in enumerate((a,b) for a in incoming for b in outgoing):
            movements[4*node+k]=(a,b,NONE,1,NONE,0,0,0)
    paths=np.empty((nl,8),dtype='<u4');paths[:,0]=np.arange(nl)
    for j in range(1,8):paths[:,j]=2*heads[paths[:,j-1]]+1-paths[:,j-1]%2
    arrays=dict(links=links,physics=physics,nodes=nodes,indices=indices,movements=movements,
        tails=tails,heads=heads,routes=paths.reshape(-1),route_offsets=np.arange(nl+1,dtype='<u4')*8,order=order)
    assert math.floor(120*.5*(1/10+1/5))==18
    write_case(name,arrays,dict(kind='Synthetic periodic directed urban grid; not Cork or Los Angeles',side=side,
        link_ids=None,node_ids=None,link_id_rule='L{zero-based index}',node_id_rule='N{zero-based index}',
        physical_parameters=dict(length_m=120.,lanes=1,free_flow_mps=10.,backward_mps=5.,capacity_veh_hour=1800.,jam_density_veh_km=150.,
            storage_equation='floor(q_veh_s * length_m * (1/v + 1/w)) = 18',initial_receiving='Deterministically staggered credits 0.02..1.00 within the permitted cap; empty physical initial state.'),
        route_policy='Eight contiguous alternating east/north links, with periodic boundaries; finite completion, then new external replacement demand. No packet is recycled or teleported.',
        representativeness='Uniform unsignalized geometry is a computational population/network-size stress case, not a metropolitan traffic calibration.'),started)

def main():
    p=argparse.ArgumentParser();p.add_argument('--case',choices=['cork','grid','metro','small'],required=True);a=p.parse_args()
    if a.case=='cork':cork()
    else:
        side,name={'grid':(100,'grid_100'),'metro':(250,'grid_250'),'small':(4,'grid_4')}[a.case];grid(side,name)
    protection()

if __name__=='__main__':main()
