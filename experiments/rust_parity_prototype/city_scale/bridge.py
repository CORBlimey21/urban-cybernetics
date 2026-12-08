# SPDX-License-Identifier: MPL-2.0
"""Opt-in city bridge; uses the unchanged Python engine for configuration only."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import *
from adapter import ConstantServiceRateMultiplier
import ctypes as ct
from urban_cybernetics.extensions.city_scale_v2 import (
    CityScaleV2LoadingEngine, CityScaleSummaryMovementAllocator,
    CITY_SCALE_V2_EVIDENCE_MODE, CITY_SCALE_V2_EXECUTION_VERSION,
)
from urban_cybernetics.extensions.gate_aware_fractional_service import GateAwareFractionalServiceLoadingEngine
from urban_cybernetics.loading import GeneralMovementAllocator

HERE_CITY = Path(__file__).resolve().parent


class CitySummary(ct.Structure):
    _fields_ = [(key, ct.c_uint64) for key in (
        'ticks', 'sending_domains', 'receiving_domains', 'canonical_events',
        'max_sending', 'max_receiving', 'links')]


def build_city():
    import shutil
    cargo = shutil.which('cargo') or '/opt/homebrew/opt/rustup/bin/cargo'
    subprocess.run([cargo, 'build', '--release', '--offline', '--manifest-path', str(HERE_CITY/'Cargo.toml')], check=True)
    suffix = 'dylib' if platform.system() == 'Darwin' else 'so'
    lib = HERE_CITY/f'target/release/libuc_rust_parity_prototype.{suffix}'
    paths = [HERE_CITY/'Cargo.toml', HERE_CITY/'Cargo.lock', *sorted((HERE_CITY/'src').glob('*.rs')), HERE_CITY/'bridge.py']
    return dict(library=str(lib), library_sha256=hashlib.sha256(lib.read_bytes()).hexdigest(),
        source_sha256={str(p.relative_to(HERE_CITY)):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
        rustc=subprocess.check_output([str(Path(cargo).with_name('rustc')), '--version'], text=True).strip())


def protection():
    result = check_protected()
    files = json.loads((HERE_CITY/'baseline.json').read_text())['files']
    for name, expected in files.items():
        assert hashlib.sha256((ROOT/name).read_bytes()).hexdigest() == expected, name
    return dict(**result, parent_and_city_artifacts_checked=len(files))


class CityRun(ParityRun):
    def __init__(self, reference, *, library):
        self._engine = None
        if type(reference) is not CityScaleV2LoadingEngine or type(reference.movement_allocator) is not CityScaleSummaryMovementAllocator:
            raise ValueError('exact city V2 engine and summary allocator required')
        if reference.current_tick or reference.event_log or reference.pending_demands:
            raise ValueError('city configuration must be pristine')
        if not reference._use_active_work_frontier or type(reference.service_rate_multiplier_provider) is not ConstantServiceRateMultiplier:
            raise ValueError('default active frontier and constant-one V2 provider required')
        nodes = tuple(reference.nodes.values())
        config = GateAwareFractionalServiceLoadingEngine(
            links=dict(reference.links), nodes=nodes,
            node_transfer_policy=GeneralMovementAllocator(nodes),
            model_profile_id=reference.model_profile_id,
            gate_aware_fractional_service_config=reference.effective_rate_service_config,
            parity_initial_receiving_credit_by_link=dict(reference._parity_receiving_capacity_carry_by_link_id),
            executable_semantic_hash=reference.effective_rate_executable_semantic_hash)
        for link, opened in reference._receiving_open_by_link.items(): config.set_receiving_open(link, opened)
        for signal in reference._open_signal_group_ids: config.set_signal_group_open(signal, True)
        for node, closed in reference._closed_movement_ids_by_node_id.items():
            for movement in closed: config.set_movement_governance_open(node, movement, False)
        for node, capacities in reference._conflict_resource_capacity_by_node_id.items():
            for resource, value in capacities.items(): config.set_conflict_resource_capacity(node, resource, value)
        for node, capacities in reference._lane_group_capacity_by_node_id.items():
            for resource, value in capacities.items(): config.set_lane_group_capacity(node, resource, value)
        lib = load_library(library) if isinstance(library, (str, Path)) else library
        for name, args in {'pp_city_configure':[ct.c_void_p], 'pp_city_materialize':[ct.c_void_p],
                'pp_city_summary':[ct.c_void_p, ct.POINTER(CitySummary)]}.items():
            f=getattr(lib,name);f.argtypes=args;f.restype=ct.c_int
        super().__init__(config, (), library=lib)
        self._call('pp_city_configure')
        self.demands = list(self.demands)
        self._route_arrays = {}
        self._pair_set = set(self.pairs)

    def submit(self, demand):
        self.tick
        if not isinstance(demand, DemandSpec): raise TypeError('expected DemandSpec')
        if not isinstance(demand.demand_id,str) or not demand.demand_id: raise ValueError('nonempty demand ID required')
        if demand.demand_id in self._demand_ids: raise ValueError('runtime demand IDs must be unique')
        shared._uint(demand.departure,64,'departure')
        if not isinstance(demand.route,tuple) or not demand.route: raise ValueError('nonempty tuple route required')
        route = self._route_arrays.get(demand.route)
        if route is None:
            if not set(demand.route).issubset(self.link_index): raise ValueError('unknown route link')
            route=(ct.c_uint32*len(demand.route))(*(self.link_index[x] for x in demand.route))
        out=ct.c_uint32()
        self._call('pp_submit_demand',demand.departure,route,len(route),ct.byref(out))
        assert out.value == len(self.demands)
        self._route_arrays.setdefault(demand.route, route)
        self.demands.append(demand)
        self._demand_ids.add(demand.demand_id)
        for pair in zip(demand.route,demand.route[1:]):
            if pair not in self._pair_set:
                self.pairs.append(pair);self._pair_set.add(pair)
        packet=self.lib.np_demand_packet(self._engine,out.value)
        return None if packet==shared.NONE else f'P{packet+1}'

    def materialize_receiving(self): self._call('pp_city_materialize')

    def traces(self):
        rows=super().traces()
        for row in rows: row['allocator_id']=CityScaleSummaryMovementAllocator.allocator_id
        return rows

    def city_summary(self):
        row=CitySummary();self._call('pp_city_summary',ct.byref(row))
        return dict(ticks=row.ticks,sending_domains_prepared=row.sending_domains,
            receiving_domains_prepared=row.receiving_domains,canonical_events_observed=row.canonical_events,
            max_sending_domains_per_tick=row.max_sending,max_receiving_domains_per_tick=row.max_receiving,
            total_physical_links=row.links,evidence_mode=CITY_SCALE_V2_EVIDENCE_MODE,
            execution_version=CITY_SCALE_V2_EXECUTION_VERSION)

