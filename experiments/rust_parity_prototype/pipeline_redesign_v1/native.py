# SPDX-License-Identifier: MPL-2.0
"""Bulk immutable config, exact indexed routing, declarative runtime schedule and output."""
from common import *
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from math import floor
from adapter import shared,MovementConfig
from urban_cybernetics.demand.cork_synthetic import CorkRouteResolution,CORK_WEIGHTED_ROUTING_POLICY_VERSION,_stable_hash
from urban_cybernetics.demand.resolution import ResolvedDemandManifest,ResolvedDemandRoute
from urban_cybernetics.topology.routes import CanonicalRoute

class Edge(ct.Structure):_fields_=[('tail',ct.c_uint32),('head',ct.c_uint32),('link',ct.c_uint32),('weight',ct.c_double)]
class Declaration(ct.Structure):_fields_=[('offset',ct.c_uint32),('length',ct.c_uint32),('quantity',ct.c_uint64)]
class Progress(ct.Structure):_fields_=[('submitted',ct.c_uint64),('tick',ct.c_uint64)]
class PhysicsInit(ct.Structure):_fields_=[('lag',ct.c_uint32)]+[(n,ct.c_double) for n in ('sending','receiving','initial')]
class NodeInit(ct.Structure):_fields_=[(n,ct.c_uint32) for n in ('incoming','ni','outgoing','no','movement','nm')]
class Stats(ct.Structure):_fields_=[('digest',ct.c_uint8*32)]+[(n,ct.c_uint64) for n in ('events','admitted','completed','cancelled','active','travel','minimum','maximum','exposure','bytes')]

def library(path):
    lib=load_library(path);ptr,u,z=ct.c_void_p,ct.c_uint32,ct.c_uint64
    signatures={
        'xp_graph_create':([u,ct.POINTER(Edge),u],ptr),'xp_route':([ptr,u,u],ct.c_int),
        'xp_route_len':([ptr],ct.c_size_t),'xp_route_data':([ptr],ct.POINTER(u)),'xp_graph_destroy':([ptr],None),
        'xp_create_city':([ct.POINTER(shared.CLink),ct.POINTER(PhysicsInit),u,ct.POINTER(NodeInit),u,ct.POINTER(u),u,ct.POINTER(MovementConfig),u,u],ptr),
        'xp_run_program':([ptr,ct.POINTER(Declaration),u,ct.POINTER(u),u,z,z,z,ct.POINTER(Progress)],ct.c_int),
        'xp_export_events':([ptr,ct.POINTER(ct.c_char_p),u,ct.c_char_p,ct.POINTER(Stats)],ct.c_int)}
    for name,(args,ret) in signatures.items():getattr(lib,name).argtypes=args;getattr(lib,name).restype=ret
    return lib

class IndexedRouter:
    def __init__(self,network,lib):
        self.lib=lib;self.network=network
        self.node_ids=sorted(n.node_id for n in network.topology.nodes);self.node_index={n:i for i,n in enumerate(self.node_ids)}
        self.link_ids=sorted(l.link_id for l in network.topology.links);self.link_index={l:i for i,l in enumerate(self.link_ids)}
        self.links={l.link_id:l for l in network.topology.links};self.physical={l.link_id:l for l in network.physical_links}
        edges=(Edge*len(self.links))(*(Edge(self.node_index[l.tail_node_id],self.node_index[l.head_node_id],self.link_index[l.link_id],self.physical[l.link_id].free_flow_travel_time_seconds) for l in network.topology.links))
        self.handle=lib.xp_graph_create(len(self.node_ids),edges,len(edges))
        if not self.handle:raise ValueError('indexed router requires finite positive weights')
    def close(self):
        if self.handle:self.lib.xp_graph_destroy(self.handle);self.handle=None
    def route(self,origin,destination):
        if self.lib.xp_route(self.handle,self.node_index[origin],self.node_index[destination]):raise ValueError('no finite directed route')
        pointer=self.lib.xp_route_data(self.handle);path=tuple(self.link_ids[pointer[i]] for i in range(self.lib.xp_route_len(self.handle)))
        if not path or self.links[path[0]].tail_node_id!=origin or self.links[path[-1]].head_node_id!=destination:raise ValueError('invalid native route endpoints')
        if any(self.links[a].head_node_id!=self.links[b].tail_node_id for a,b in zip(path,path[1:])):raise ValueError('invalid native route continuity')
        identity=hashlib.sha256('|'.join((self.network.topology_hash,origin,destination,*path)).encode()).hexdigest()[:12]
        return CanonicalRoute(f'route:{origin}->{destination}:{identity}',origin,destination,path)

def resolve_routes(network,demand,lib,cache=None,identity=None):
    from time import perf_counter
    started=perf_counter();pairs=[(d.origin_node_id,d.destination_node_id) for d in demand.manifest.declarations]
    def build():
        router=IndexedRouter(network,lib)
        try:return tuple(router.route(*pair) for pair in pairs)
        finally:router.close()
    catalog=build() if cache is None else cache.get('routes',dict(network=network.topology_hash,physical=network.physical_profile_hash,policy=CORK_WEIGHTED_ROUTING_POLICY_VERSION,pairs=pairs,implementation=identity),build)
    resolved=tuple(ResolvedDemandRoute(d.demand_id,r) for d,r in zip(demand.manifest.declarations,catalog))
    result=ResolvedDemandManifest(demand.manifest,resolved,CORK_WEIGHTED_ROUTING_POLICY_VERSION)
    route_hash=_stable_hash('cork-route-resolution',dict(policy=CORK_WEIGHTED_ROUTING_POLICY_VERSION,resolved_manifest_hash=result.resolved_manifest_hash,routes=[r.hash_payload() for r in resolved]))
    physical={l.link_id:l for l in network.physical_links}
    return CorkRouteResolution(result,perf_counter()-started,route_hash,tuple(len(r.route.ordered_link_ids) for r in resolved),
        tuple(sum(physical[l].free_flow_travel_time_seconds for l in r.route.ordered_link_ids) for r in resolved),0)

class CompactDemands(Sequence):
    def __init__(self,resolved):
        self.declarations=tuple(sorted(resolved.demand_manifest.declarations,key=lambda d:d.demand_id))
        self.routes=resolved.route_by_demand_id;self.ends=[];total=0;self.submitted=0
        schedules={d.departure_schedule for d in self.declarations}
        from urban_cybernetics.demand.cork_synthetic import EvenlySpacedGlobalDepartureSchedule
        if len(schedules)!=1 or type(next(iter(schedules))) is not EvenlySpacedGlobalDepartureSchedule:raise ValueError('compact program requires a shared evenly spaced global schedule')
        schedule=next(iter(schedules));self.start= schedule.start_tick;self.end=schedule.end_tick
        for d in self.declarations:
            if d.quantity_packets>999999:raise ValueError('unit-ID lexical order beyond six digits is outside compact schedule domain')
            total+=d.quantity_packets;self.ends.append(total)
        self.total=total
    def __len__(self):return self.submitted
    def __getitem__(self,index):
        if isinstance(index,slice):return tuple(self[i] for i in range(*index.indices(len(self))))
        if index<0:index+=len(self)
        if index<0 or index>=len(self):raise IndexError(index)
        di=bisect_right(self.ends,index);d=self.declarations[di];unit=index-(self.ends[di-1] if di else 0)+1
        tick=self.start if self.total==1 else self.start+index*(self.end-self.start)//(self.total-1)
        return DemandSpec(f'{d.demand_id}:unit:{unit:06d}',tick,self.routes[d.demand_id].ordered_link_ids)
    def arrays(self,link_index):
        routes=[];decl=[]
        for d in self.declarations:
            path=self.routes[d.demand_id].ordered_link_ids;decl.append(Declaration(len(routes),len(path),d.quantity_packets));routes.extend(link_index[l] for l in path)
        return (Declaration*len(decl))(*decl),(ct.c_uint32*len(routes))(*routes)

@dataclass
class ConfigPlan:
    link_ids:tuple
    links:bytes
    physics:bytes
    nodes:bytes
    indices:bytes
    movements:bytes
    physical_links:dict
    loading_nodes:tuple

def compile_plan(network):
    physical_links=network.as_loading_links();ids=tuple(sorted(physical_links));index={l:i for i,l in enumerate(ids)}
    links=(shared.CLink*len(ids))(*(shared.CLink(physical_links[l].free_flow_ticks,physical_links[l].declared_sending_capacity_per_tick,
        physical_links[l].declared_receiving_capacity_per_tick,physical_links[l].declared_storage_capacity_packets) for l in ids))
    physical={l.link_id:l for l in network.physical_links};rates=network.capacity_rates_by_link()
    physics=(PhysicsInit*len(ids))(*(PhysicsInit(physical[l].backward_wave_lag_ticks,rates[l],rates[l],rates[l]) for l in ids))
    indices=[];movements=[];nodes=[];loading_nodes=network.topology.as_loading_nodes()
    for node in sorted(loading_nodes,key=lambda n:n.node_id):
        j=node.junction_spec
        if j.fifo_policy!='strict' or j.lane_group_ids or j.conflict_resource_ids:raise ValueError('fast Cork config refuses non-default resources/FIFO')
        if any(m.priority_weight!=1 or m.signal_group_id is not None or m.lane_group_ids or m.conflict_resource_ids for m in j.movement_specs):raise ValueError('fast Cork config refuses signal/priority/resource overrides')
        a=len(indices);indices.extend(index[l] for l in node.incoming_link_ids);b=len(indices);indices.extend(index[l] for l in node.outgoing_link_ids)
        c=len(movements)
        for m in j.movement_specs:movements.append(MovementConfig(index[m.upstream_link_id],index[m.downstream_link_id],shared.NONE,1,shared.NONE,0,0,0))
        nodes.append(NodeInit(a,len(node.incoming_link_ids),b,len(node.outgoing_link_ids),c,len(movements)-c))
    return ConfigPlan(ids,bytes(links),bytes(physics),bytes((NodeInit*len(nodes))(*nodes)),bytes((ct.c_uint32*len(indices))(*indices)),
        bytes((MovementConfig*len(movements))(*movements)),physical_links,tuple(sorted(loading_nodes,key=lambda n:n.node_id)))

def start_plan(plan,resolved,lib,profile):
    links=(shared.CLink*(len(plan.links)//ct.sizeof(shared.CLink))).from_buffer_copy(plan.links)
    physics=(PhysicsInit*len(links)).from_buffer_copy(plan.physics)
    nodes=(NodeInit*(len(plan.nodes)//ct.sizeof(NodeInit))).from_buffer_copy(plan.nodes)
    indices=(ct.c_uint32*(len(plan.indices)//4)).from_buffer_copy(plan.indices)
    movements=(MovementConfig*(len(plan.movements)//ct.sizeof(MovementConfig))).from_buffer_copy(plan.movements)
    handle=lib.xp_create_city(links,physics,len(links),nodes,len(nodes),indices,len(indices),movements,len(movements),PROFILES[profile])
    if not handle:raise ValueError('invalid packed city plan')
    # Reuse the existing read-only formatters, not any Python physical execution.
    n=SemanticCityRun.__new__(SemanticCityRun);n._engine=handle;n.lib=lib
    n.links=tuple(shared.LinkSpec(l,plan.physical_links[l].free_flow_ticks,plan.physical_links[l].declared_sending_capacity_per_tick,
        plan.physical_links[l].declared_receiving_capacity_per_tick,plan.physical_links[l].declared_storage_capacity_packets) for l in plan.link_ids)
    n.link_index={l:i for i,l in enumerate(plan.link_ids)};n.physical_links=plan.physical_links;n.nodes=plan.loading_nodes
    n.demands=CompactDemands(resolved);n._initial_demand_count=0;n.readiness_enabled=False;n.gate_aware=True
    n.pairs=[];seen=set()
    for d in n.demands.declarations:
        route=n.demands.routes[d.demand_id].ordered_link_ids
        for pair in zip(route,route[1:]):
            if pair not in seen:n.pairs.append(pair);seen.add(pair)
    # Bind the city/read-only and immutable-profile ABI used by the preserved bridge.
    from bridge import CitySummary
    lib.pp_city_materialize.argtypes=[ct.c_void_p];lib.pp_city_materialize.restype=ct.c_int
    lib.pp_city_summary.argtypes=[ct.c_void_p,ct.POINTER(CitySummary)];lib.pp_city_summary.restype=ct.c_int
    lib.pp_semantic_profile_id.argtypes=[ct.c_void_p];lib.pp_semantic_profile_id.restype=ct.c_char_p
    n.start();return n

def run_program(n,horizon):
    declarations,routes=n.demands.arrays(n.link_index);progress=Progress()
    result=n.lib.xp_run_program(n._engine,declarations,len(declarations),routes,len(routes),n.demands.start,n.demands.end,horizon,ct.byref(progress))
    n.demands.submitted=progress.submitted
    if result:raise ValueError(n.lib.np_error(n._engine).decode())
    return progress.submitted

def export_events(n,path):
    if any('\0' in l.link_id for l in n.links):raise ValueError('NUL link IDs cannot cross the C-string export ABI')
    names=(ct.c_char_p*len(n.links))(*(l.link_id.encode() for l in n.links));stats=Stats()
    n._call('xp_export_events',names,len(names),str(path).encode(),ct.byref(stats))
    return dict(event_stream_sha256=bytes(stats.digest).hex(),events=stats.events,admitted=stats.admitted,
        completed=stats.completed,cancelled=stats.cancelled,active=stats.active,completed_travel_ticks=stats.travel,
        completed_min_ticks=stats.minimum if stats.completed else None,completed_max_ticks=stats.maximum if stats.completed else None,
        right_censored_exposure_ticks=stats.exposure,bytes=stats.bytes,
        full_system_travel_ticks=stats.travel if not stats.active and not stats.cancelled and stats.admitted==getattr(n.demands,'total',len(n.demands)) else None)
