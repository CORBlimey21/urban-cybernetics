# SPDX-License-Identifier: MPL-2.0
"""Experimental parity bridge; the reference engine remains read-only."""
from __future__ import annotations
import ctypes as ct
import hashlib
import importlib.util
import math
from pathlib import Path
import platform
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# Resolve supported types during module import, outside per-run construction.
from urban_cybernetics.loading import LoadingEngine
from urban_cybernetics.loading.transfer_policy import GeneralMovementAllocator
from urban_cybernetics.extensions.gate_aware_fractional_service import (
    GateAwareFractionalServiceLoadingEngine, ConstantServiceRateMultiplier, CONSTANT_ONE_MULTIPLIER_ID,
)
from urban_cybernetics.extensions.discharge_readiness_fractional_service import (
    DischargeReadinessFractionalServiceLoadingEngine, ExponentialDischargeReadinessProvider,
)
from readiness_adapter import ReadinessCodec, ReadinessState, ReadinessRecord, ReadinessAggregate
spec = importlib.util.spec_from_file_location("shared_native_adapter", HERE.parent / "native_loading_prototype/adapter.py")
shared = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = shared
spec.loader.exec_module(shared)
DemandSpec, LinkSpec, NONE = shared.DemandSpec, shared.LinkSpec, shared.NONE

class MovementConfig(ct.Structure):
    _fields_ = [(n, ct.c_uint32) for n in ("upstream", "downstream", "boundary", "priority", "signal", "reserved")] + [("conflict_mask", ct.c_uint64), ("lane_mask", ct.c_uint64)]

class PhysicsState(ct.Structure):
    _fields_ = [(n, ct.c_double) for n in ("sending_in", "sending_out", "receiving_in", "receiving_out")] + [("entries", ct.c_uint64), ("exits", ct.c_uint64), ("raw_vacancy", ct.c_int64)] + [(n, ct.c_uint32) for n in ("sending_integer", "receiving_integer", "receiving_slots", "backward_lag")]

class TraceRecord(ct.Structure):
    _fields_ = [(n, ct.c_uint32) for n in ("node", "kind", "first", "second")] + [("number", ct.c_double)]

class ServiceRecord(ct.Structure):
    _fields_ = [("tick",ct.c_uint64)] + [(n,ct.c_uint32) for n in ("link","kind","gate","whole","consumed","expired")] + [(n,ct.c_double) for n in ("base","control","multiplier","effective","opening","opening_fraction","closing","closing_fraction","cap","retained")]

class ServiceMember(ct.Structure):
    _fields_ = [(n,ct.c_uint32) for n in ("record","kind","id","downstream")]

GATE_STATES = ("no_eligible_demand","enabled_mixed_controlled_and_uncontrolled","enabled_at_least_one_green","enabled_uncontrolled","disabled_all_relevant_movements_red","not_signal_gated")

REASONS = ("", "downstream_supply_unavailable", "upstream_fifo_blocked", "movement_not_declared", "not_selected_this_tick", "conflict_resource_capacity_unavailable", "lane_group_capacity_unavailable", "signal_gate_closed", "governance_gate_closed")

def build():
    cargo = shutil.which('cargo') or '/opt/homebrew/opt/rustup/bin/cargo'
    subprocess.run([cargo, "build", "--offline", "--release", "--manifest-path", str(HERE / 'Cargo.toml')], check=True)
    suffix = 'dylib' if platform.system() == 'Darwin' else 'so'
    paths = [HERE / 'Cargo.toml', HERE / 'Cargo.lock', *sorted((HERE / 'src').glob('*.rs'))]
    return {"library": str(HERE / f'target/release/libuc_rust_parity_prototype.{suffix}'), "rustc": subprocess.check_output([str(Path(cargo).with_name('rustc')), '--version'], text=True).strip(), "source_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}, "profile": "release opt-level=3 thin-lto codegen-units=1; no fast-math; std only"}

def load_library(path):
    lib = shared.load_library(path)
    ptr, u, d = ct.c_void_p, ct.c_uint32, ct.c_double
    signatures = {
        'pp_configure_link': ([ptr,u,u,d,d,d],ct.c_int),
        'pp_add_node': ([ptr,ct.POINTER(u),u,ct.POINTER(u),u,ct.POINTER(MovementConfig),u,ct.POINTER(u),u,ct.POINTER(u),u,ct.c_int],ct.c_int),
        'pp_movement': ([ptr,u,ct.c_int],ct.c_int), 'pp_signal': ([ptr,u,ct.c_int],ct.c_int),
        'pp_capacity': ([ptr,u,u,u,u],ct.c_int),
        'pp_link_state': ([ptr,u,ct.POINTER(PhysicsState)],ct.c_int),
        'pp_count_at': ([ptr,u,u,ct.c_int64],ct.c_uint64), 'pp_deficit': ([ptr,u],d),
        'pp_trace_count': ([ptr],ct.c_size_t), 'pp_traces': ([ptr],ct.POINTER(TraceRecord)),
        'pp_submit_demand': ([ptr,ct.c_uint64,ct.POINTER(u),u,ct.POINTER(u)],ct.c_int),
        'pp_readiness_configure': ([ptr,u,d,d,d,d,u],ct.c_int),
        'pp_readiness_recording': ([ptr,u,ct.c_uint64],ct.c_int),
        'pp_readiness_state': ([ptr,u,ct.POINTER(ReadinessState)],ct.c_int),
        'pp_readiness_aggregate': ([ptr,u,ct.POINTER(ReadinessAggregate)],ct.c_int),
        'pp_readiness_restarts': ([ptr,u],ct.POINTER(d)),
        'pp_readiness_restart_count': ([ptr,u],ct.c_size_t),
        'pp_service_retained': ([ptr,u],ct.c_int),
        'pp_readiness_record_count': ([ptr],ct.c_size_t),
        'pp_readiness_records': ([ptr],ct.POINTER(ReadinessRecord)),
        'pp_logical_record_count': ([ptr],ct.c_uint64),
        'pp_retained_record_count': ([ptr],ct.c_uint64),
        'pp_service_mode': ([ptr,u],ct.c_int),
        'pp_service_record_count': ([ptr],ct.c_size_t), 'pp_service_records': ([ptr],ct.POINTER(ServiceRecord)),
        'pp_service_member_count': ([ptr],ct.c_size_t), 'pp_service_members': ([ptr],ct.POINTER(ServiceMember)),
        'pp_reconstruct_prefix': ([ptr,ct.POINTER(shared.CEvent),u,ct.c_uint64,u],ptr),
        'pp_reconstruct': ([ptr,ct.POINTER(shared.CEvent),u,ct.c_uint64],ptr),
    }
    for name,(args,result) in signatures.items():
        f=getattr(lib,name);f.argtypes=args;f.restype=result
    return lib

class ParityRun(shared.NativeRun):
    """Static demands/routes, base academic parity and general movement junctions."""
    def __init__(self, reference, demands, *, library):
        self._engine = None
        demands=tuple(demands)
        self.readiness_enabled = type(reference) is DischargeReadinessFractionalServiceLoadingEngine
        self.gate_aware = type(reference) in (GateAwareFractionalServiceLoadingEngine,DischargeReadinessFractionalServiceLoadingEngine)
        if type(reference) not in (LoadingEngine, GateAwareFractionalServiceLoadingEngine, DischargeReadinessFractionalServiceLoadingEngine) or type(reference.movement_allocator) is not GeneralMovementAllocator:
            raise ValueError('prototype supports exact base, V2 or V3 engines with the general allocator')
        if not reference._use_active_work_frontier:
            raise ValueError('prototype supports the default active-frontier trace scope only')
        if reference.current_tick != 0 or reference.event_log or reference.pending_demands:
            raise ValueError('configuration must come from an unstarted reference')
        expected_provider=ExponentialDischargeReadinessProvider if self.readiness_enabled else ConstantServiceRateMultiplier
        if self.gate_aware and type(reference.service_rate_multiplier_provider) is not expected_provider:
            raise ValueError('service multiplier provider does not match the supported engine mode')
        if not self.gate_aware and reference.model_profile_id != 'parity_ltm_v1':
            raise ValueError('academic_ltm_parity profile required')
        self.service_config = reference.effective_rate_service_config if self.gate_aware else None
        self.service_provider = reference.service_rate_multiplier_provider if self.gate_aware else None
        self._service_configuration_hash = self.service_config.config_hash if self.gate_aware else None
        self._service_provider_hash = self.service_provider.configuration_hash if self.gate_aware else None
        self._service_evidence_cache=[]
        self._service_evidence_groups={}
        self._service_member_offset=0
        self.executable_semantic_hash = reference.effective_rate_executable_semantic_hash if self.gate_aware else None
        self.physical_links = dict(reference.links)
        self._initial_demand_count = len(demands)
        self.nodes = tuple(sorted(reference.nodes.values(),key=lambda n:n.node_id))
        self.movements=[];self.movement_index={};self.node_index={n.node_id:i for i,n in enumerate(self.nodes)}
        self.signals=sorted({m.signal_group_id for n in self.nodes for m in n.junction_spec.movement_specs if m.signal_group_id is not None})
        self.signal_index={s:i for i,s in enumerate(self.signals)}
        links=[LinkSpec(l.link_id,l.free_flow_ticks,l.declared_sending_capacity_per_tick,l.declared_receiving_capacity_per_tick,l.declared_storage_capacity_packets) for l in reference.links.values()]
        super().__init__(links,demands,library=library)
        self._demand_ids={d.demand_id for d in self.demands}
        try:
            self._call('pp_service_mode',2 if self.readiness_enabled else int(self.gate_aware))
            if self.readiness_enabled:
                cfg=self.service_config
                if reference.discharge_readiness_provider.readiness_by_domain!=cfg.initial_readiness or reference.discharge_readiness_provider._transition_by_domain:
                    raise ValueError('readiness provider must be pristine')
                mode=('forensic','compact','summary').index(cfg.evidence_mode)
                self._call('pp_readiness_recording',mode,cfg.compact_checkpoint_interval_ticks)
                for i,link in enumerate(self.links):
                    self._call('pp_readiness_configure',i,cfg.tick_duration_by_link[link.link_id],cfg.tau_green_seconds,
                        -1.0 if cfg.tau_red_seconds is None else cfg.tau_red_seconds,cfg.initial_readiness.get(link.link_id,1.0),
                        link.link_id in cfg.controlled_readiness_link_ids)
                self._readiness_codec=ReadinessCodec(self)
            for i,l in enumerate(self.links):
                physical=reference.links[l.link_id]
                if physical.length_m is None or physical.backward_wave_speed_mps is None:
                    raise ValueError('physical length and backward-wave speed required')
                bw=max(1,math.ceil((physical.length_m/physical.backward_wave_speed_mps)/physical.tick_duration_seconds))
                shared._uint(bw,32,'backward lag',1)
                self._call('pp_configure_link',i,bw,reference._parity_sending_capacity_rate_by_link_id[l.link_id],reference._parity_receiving_capacity_rate_by_link_id[l.link_id],reference._parity_receiving_capacity_carry_by_link_id[l.link_id])
            self.pairs=sorted({pair for d in self.demands for pair in zip(d.route,d.route[1:])})
            pair_index={pair:i for i,pair in enumerate(self.pairs)}
            array=lambda values:(ct.c_uint32*len(values))(*values)
            for node in self.nodes:
                if node.node_model!='auto':raise ValueError('legacy node policies excluded')
                j=node.junction_spec
                if len(j.conflict_resource_ids)>64 or len(j.lane_group_ids)>64:raise ValueError('prototype supports at most 64 resources of each kind per node')
                configs=[]
                for m in j.movement_specs:
                    if m.movement_id!=f'movement:{m.upstream_link_id}->{m.downstream_link_id}':raise ValueError('prototype requires canonical movement IDs')
                    shared._uint(m.priority_weight,32,'priority',1)
                    idx=len(self.movements);self.movements.append(m);self.movement_index[node.node_id,m.movement_id]=idx
                    mask=lambda ids,declared:sum(1<<declared.index(x) for x in ids)
                    configs.append(MovementConfig(self.link_index[m.upstream_link_id],self.link_index[m.downstream_link_id],pair_index.get((m.upstream_link_id,m.downstream_link_id),NONE),m.priority_weight,self.signal_index.get(m.signal_group_id,NONE),0,mask(m.conflict_resource_ids,j.conflict_resource_ids),mask(j.lane_group_ids_by_movement_id[m.movement_id],j.lane_group_ids)))
                incoming=array([self.link_index[x] for x in j.incoming_link_ids]);outgoing=array([self.link_index[x] for x in j.outgoing_link_ids])
                for value in (*j.conflict_resource_capacity_by_id.values(),*j.lane_group_capacity_by_id.values()):shared._uint(value,32,'resource capacity',1)
                conflict=array(list(j.conflict_resource_capacity_by_id.values()));lanes=array(list(j.lane_group_capacity_by_id.values()))
                self._call('pp_add_node',incoming,len(incoming),outgoing,len(outgoing),(MovementConfig*len(configs))(*configs),len(configs),conflict,len(conflict),lanes,len(lanes),j.fifo_policy=='partial_by_movement')
            for link,opened in reference._receiving_open_by_link.items():self.gate(link,opened)
            for signal in sorted(reference._open_signal_group_ids):self.signal(signal,True)
            for node,movements in reference._closed_movement_ids_by_node_id.items():
                for movement in sorted(movements):self.movement(node,movement,False)
            for kind,overrides in enumerate((reference._conflict_resource_capacity_by_node_id,reference._lane_group_capacity_by_node_id)):
                for node,resources in overrides.items():
                    for resource,value in resources.items():self.capacity(node,kind,resource,value)
        except BaseException:
            self.close();raise

    def movement(self,node,movement,opened):self._call('pp_movement',self.movement_index[node,movement],bool(opened))
    def signal(self,signal,opened):
        if not isinstance(signal,str) or not signal:raise ValueError('signal ID must be nonempty')
        if signal not in self.signal_index:
            self.signal_index[signal]=len(self.signals);self.signals.append(signal)
        self._call('pp_signal',self.signal_index[signal],bool(opened))
    def capacity(self,node,kind,resource,value):
        shared._uint(value,32,'capacity')
        j=self.nodes[self.node_index[node]].junction_spec
        ids=j.conflict_resource_ids if kind==0 else j.lane_group_ids
        self._call('pp_capacity',self.node_index[node],kind,ids.index(resource),value)

    def physics(self):
        result={}
        for i,l in enumerate(self.links):
            state=PhysicsState();self._call('pp_link_state',i,ct.byref(state))
            result[l.link_id]={n:getattr(state,n).hex() if t is ct.c_double else getattr(state,n) for n,t in state._fields_}
        return result

    def traces(self):
        self.tick
        records=self.lib.pp_traces(self._engine);groups={}
        for i in range(self.lib.pp_trace_count(self._engine)):
            r=records[i];groups.setdefault(r.node,[]).append((r.kind,r.first,r.second,r.number))
        result=[]
        for node,rows in groups.items():
            explicit=node!=NONE
            j=self.nodes[node].junction_spec if explicit else None
            pick=lambda k:[(a,b,v) for kind,a,b,v in rows if kind==k]
            flows=[]
            for pair,requested,approved in pick(9):
                up,down=self.pairs[pair];approved=int(approved)
                flows.append(dict(movement_id=f'movement:{up}->{down}',upstream_link_id=up,downstream_link_id=down,requested_count=requested,approved_count=approved,rejected_count=requested-approved))
            result.append(dict(node_id=self.nodes[node].node_id if explicit else '__implicit_junction__',allocator_id='uc_movement_allocator_stage2_v1',candidate_packet_ids=[f'P{a+1}' for a,_,_ in pick(0)],approved_packet_ids=[f'P{a+1}' for a,_,_ in pick(1)],rejected_transfer_reasons=[[f'P{a+1}',REASONS[b]] for a,b,_ in pick(2)],receiving_slots_by_downstream_link=[[self.links[a].link_id,b] for a,b,_ in pick(3)],movement_flow_summaries=sorted(flows,key=lambda f:f['movement_id']),conflict_resource_capacity_by_id=sorted([[j.conflict_resource_ids[a],b] for a,b,_ in pick(5)]),lane_group_capacity_by_id=sorted([[j.lane_group_ids[a],b] for a,b,_ in pick(6)]),open_signal_group_ids=sorted([self.signals[a] for a,_,_ in pick(7)]),closed_movement_ids=sorted([self.movements[a].movement_id for a,_,_ in pick(8)]),priority_deficit_by_movement_id=[[self.movements[a].movement_id,v.hex()] for a,_,v in pick(4)]))
        return result

    def encode_events(self,events):
        values=[]
        for sequence,pid,kind,entity,tick in events:
            downstream=NONE
            if kind in ('queue_entry','queue_exit'):
                up,down=entity.removeprefix('boundary:').split('->')
                link=self.link_index[up];downstream=self.link_index[down]
            else:link=self.link_index[entity]
            values.append(shared.CEvent(sequence,tick,int(pid[1:])-1,link,downstream,shared.KINDS.index(kind)))
        return (shared.CEvent*len(values))(*values)

    def raw_events(self):
        self.tick
        count=self.lib.np_event_count(self._engine)
        return (shared.CEvent*count).from_buffer_copy(ct.string_at(self.lib.np_events(self._engine),count*ct.sizeof(shared.CEvent)))

    def submit(self,demand):
        """Submit a unique unit demand now, with immediate or deferred admission."""
        self.tick
        if not isinstance(demand,DemandSpec):raise TypeError('expected DemandSpec')
        if not isinstance(demand.demand_id,str) or not demand.demand_id:raise ValueError('demand ID must be nonempty')
        if demand.demand_id in self._demand_ids:raise ValueError('runtime demand IDs must be unique, including pending declarations')
        shared._uint(demand.departure,64,'departure')
        if not demand.route or not set(demand.route).issubset(self.link_index):raise ValueError('route must reference known links')
        route=(ct.c_uint32*len(demand.route))(*(self.link_index[x] for x in demand.route))
        out=ct.c_uint32()
        self._call('pp_submit_demand',demand.departure,route,len(route),ct.byref(out))
        assert out.value==len(self.demands)
        self.demands=(*self.demands,demand)
        self._demand_ids.add(demand.demand_id)
        for pair in zip(demand.route,demand.route[1:]):
            if pair not in self.pairs:self.pairs.append(pair)
        packet=self.lib.np_demand_packet(self._engine,out.value)
        return None if packet==NONE else f'P{packet+1}'

    def _all_service_evidence(self,*,encode=True):
        """Format Rust-computed effective-rate records using the existing canonical codec."""
        self.tick
        if not self.gate_aware:return []
        from urban_cybernetics.extensions.gate_aware_fractional_service import EffectiveRateFractionalServiceEvidence
        records=self.lib.pp_service_records(self._engine)
        members=self.lib.pp_service_members(self._engine)
        groups=self._service_evidence_groups
        member_count=self.lib.pp_service_member_count(self._engine)
        for i in range(self._service_member_offset,member_count):
            m=members[i];groups.setdefault((m.record,m.kind),[]).append((m.id,m.downstream))
        self._service_member_offset=member_count
        for i in range(len(self._service_evidence_cache),self.lib.pp_service_record_count(self._engine)):
            r=records[i];link=self.links[r.link].link_id;sending=r.kind==0
            moves=[]
            for up,down in groups.get((i,1),[]):
                moves.append(f'completion:{self.links[up].link_id}' if down==NONE else f'movement:{self.links[up].link_id}->{self.links[down].link_id}')
            value=EffectiveRateFractionalServiceEvidence(
                tick=r.tick,service_account_id=f'effective-rate:{"sending" if sending else "receiving"}:{link}',
                service_domain_id=link,service_domain_type='link_sending' if sending else 'link_receiving',
                base_continuous_rate_packets_per_tick=r.base,tick_duration_seconds=self.physical_links[link].tick_duration_seconds,
                base_continuous_allowance=r.base,control_gate_state=GATE_STATES[r.gate],control_availability_factor=r.control,
                dynamic_rate_multiplier=r.multiplier,effective_continuous_allowance=r.effective,
                opening_credit=r.opening,opening_fractional_credit=r.opening_fraction,whole_service_exposed=r.whole,
                physically_consumed_service=r.consumed,expired_unconsumed_whole_opportunity=r.expired,
                retained_unused_whole_credit=r.retained if sending else int(r.retained),closing_credit=r.closing,closing_fractional_credit=r.closing_fraction,
                credit_cap=r.cap,relevant_movement_ids=tuple(sorted(moves)),
                relevant_packet_ids=tuple(f'P{pid+1}' for pid,_ in groups.get((i,0),[])),
                consumed_packet_ids=tuple(f'P{pid+1}' for pid,_ in groups.get((i,2),[])),
                retention_policy=self.service_config.enabled_unused_whole_policy if sending else self.service_config.receiving_policy,
                multiplier_provider_id=self.service_provider.provider_id if sending else CONSTANT_ONE_MULTIPLIER_ID,
                multiplier_configuration_hash=self._service_provider_hash,
                configuration_hash=self._service_configuration_hash,executable_semantic_hash=self.executable_semantic_hash,
                policy_id=self.service_config.version)
            self._service_evidence_cache.append(value)
        # Frozen codec objects are cached; callers always receive fresh dicts/lists.
        return [value.to_dict() for value in self._service_evidence_cache] if encode else None

    def service_evidence(self):
        return self._readiness_codec.service_evidence() if self.readiness_enabled else self._all_service_evidence()

    def readiness_evidence(self):
        if not self.readiness_enabled:raise ValueError('V3 readiness mode required')
        return self._readiness_codec.readiness_evidence()

    def readiness_state(self):
        if not self.readiness_enabled:raise ValueError('V3 readiness mode required')
        return self._readiness_codec.states()

    def logical_evidence_digest(self):
        if not self.readiness_enabled:raise ValueError('V3 readiness mode required')
        return self._readiness_codec.digest()

    def readiness_summary(self):
        if not self.readiness_enabled:raise ValueError('V3 readiness mode required')
        return self._readiness_codec.summary()

    def recorded_evidence_hash(self):
        if not self.readiness_enabled:raise ValueError('V3 readiness mode required')
        return self._readiness_codec.recorded_hash()

    def service_evidence_hash(self):
        if not self.gate_aware:raise ValueError('no effective-rate service evidence in base mode')
        from urban_cybernetics.compiler.model import stable_hash
        return stable_hash('effective-rate-fractional-service-run-evidence',dict(
            configuration_hash=self._service_configuration_hash,
            multiplier_configuration_hash=self._service_provider_hash,
            executable_semantic_hash=self.executable_semantic_hash,
            records=self.service_evidence()))

    def reconstruct(self,events=None,tick=None,*,submitted_demands=None):
        events=self.raw_events() if events is None else events
        target=self.tick if tick is None else tick
        if submitted_demands is None:
            if target<self.tick and len(self.demands)!=self._initial_demand_count:
                raise ValueError('historical dynamic-demand snapshots require submitted_demands metadata prefix')
            submitted_demands=len(self.demands)
        shared._uint(submitted_demands,32,'submission metadata prefix')
        handle=self.lib.pp_reconstruct_prefix(self._engine,events,len(events),target,submitted_demands)
        if not handle:raise ValueError(self.lib.np_error(self._engine).decode())
        snapshot=shared.NativeRun.__new__(shared.NativeRun)
        snapshot._engine=handle;snapshot.lib=self.lib;snapshot.links=self.links;snapshot.demands=self.demands[:submitted_demands];snapshot.link_index=self.link_index
        return snapshot
