# SPDX-License-Identifier: MPL-2.0
"""Physical regression checks for the opt-in uncontrolled discharge clock."""

import importlib.util
import math
import os
from pathlib import Path

import pytest

from urban_cybernetics.loading import GeneralMovementAllocator
from urban_cybernetics.core import DemandDeclaration, EventType, JunctionSpec, Link, MovementSpec, Node
from urban_cybernetics.extensions.bounded_open_sending import (
    BOUNDED_OPEN_SENDING_POLICY,
    BoundedOpenSendingCityEngine,
    BoundedOpenSendingLoadingEngine,
)
from urban_cybernetics.extensions.city_scale_v2 import CityScaleSummaryMovementAllocator, CityScaleV2LoadingEngine
from urban_cybernetics.extensions.fixed_time_signals import FixedTimeSignalControlMixin
from urban_cybernetics.extensions.gate_aware_fractional_service import (
    GATE_AWARE_FRACTIONAL_SERVICE_MODE,
    GateAwareFractionalServiceConfig,
    GateAwareFractionalServiceLoadingEngine,
)


def link(name, rate, *, dt=1, length=10, speed=10, wave=5, storage=500):
    return Link(
        name, length_m=length, lane_count=1, free_flow_speed_mps=speed,
        backward_wave_speed_mps=wave, jam_density_veh_per_km_per_lane=50_000,
        capacity_veh_per_hour_per_lane=max(rate,0.01) * 3600 / dt, tick_duration_seconds=dt,
        declared_storage_capacity_packets=storage,
    )


def config(links, rates, *, nodes=(), sparse=False, initial=None):
    kwargs = dict(links=links, nodes=nodes, model_profile_id="parity_ltm_v1",
                  gate_aware_fractional_service_config=GateAwareFractionalServiceConfig(tuple(rates.items())),
                  parity_initial_receiving_credit_by_link=initial)
    if sparse:
        kwargs["node_transfer_policy"] = CityScaleSummaryMovementAllocator(nodes)
    return kwargs


def ticks(engine, kind, entity=None):
    return tuple(e.physical_tick for e in engine.event_log
                 if e.event_type == kind and (entity is None or e.entity_id == entity))


def advance(engine, n):
    for _ in range(n):
        engine.step()


@pytest.mark.parametrize("cls", (BoundedOpenSendingLoadingEngine, BoundedOpenSendingCityEngine))
@pytest.mark.parametrize(("dt","rate"), ((0.25, 0.03), (0.5, 1/6), (1, 0.4), (2, 1.75), (1, 0)))
def test_first_packet_traverses_at_free_flow(cls, dt, rate):
    links = {"A":link("A", rate, dt=dt, length=20)}
    engine = cls(**config(links, {"A":rate}, sparse=cls is BoundedOpenSendingCityEngine, initial={"A":1.0}))
    engine.instantiate(DemandDeclaration("first", 0, ("A",)))
    advance(engine, links["A"].free_flow_ticks + 12)
    expected = () if rate == 0 else (links["A"].free_flow_ticks,)
    assert ticks(engine, EventType.LINK_EXIT) == expected
    assert engine.sending_policy_id == BOUNDED_OPEN_SENDING_POLICY


@pytest.mark.parametrize("total_length", (2000, 2040))
@pytest.mark.parametrize("parts", (1, 10, 100))
def test_segmentation_adds_only_ordinary_lag_rounding(parts, total_length):
    route = tuple(f"L{i:03}" for i in range(parts))
    length = total_length/parts
    links = {
        name: Link(name, length_m=length, lane_count=1, free_flow_speed_mps=10,
                   backward_wave_speed_mps=5, jam_density_veh_per_km_per_lane=75,
                   capacity_veh_per_hour_per_lane=900, tick_duration_seconds=1,
                   declared_storage_capacity_packets=math.floor(length*.075))
        for name in route
    }
    assert all(l.resolved_physical_parameters().parity_eligible for l in links.values())
    nodes = tuple(Node(f"N{i}",(a,),(b,)) for i,(a,b) in enumerate(zip(route,route[1:])))
    engine = BoundedOpenSendingCityEngine(**config(links, dict.fromkeys(route,.25), nodes=nodes, sparse=True))
    engine.instantiate(DemandDeclaration("only", 8, route))
    rounded = sum(l.free_flow_ticks for l in links.values())
    advance(engine, 8+rounded+2)
    assert ticks(engine, EventType.COMPLETED) == (8+rounded,)
    assert rounded-total_length/10 == pytest.approx(parts*math.ceil(total_length/parts/10)-total_length/10)


@pytest.mark.parametrize("rate", (.25, 1/6, .4, .75))
def test_sustained_rate_and_intermittent_recovery(rate):
    links = {"U":link("U",rate), "D":link("D",10)}
    cfg = config(links, {"U":rate,"D":10}, nodes=(Node("N",("U",),("D",)),), initial={"U":2.0})
    engine = BoundedOpenSendingLoadingEngine(**cfg)
    engine.set_receiving_open("D",False)
    for i in range(60):
        engine.instantiate(DemandDeclaration(str(i),0,("U","D")))
    advance(engine,40)
    assert ticks(engine,EventType.LINK_EXIT,"U")==()
    engine.set_receiving_open("D",True)
    advance(engine,40)
    sent = ticks(engine,EventType.LINK_EXIT,"U")
    assert sent[0]==41 and len(sent)==len(set(sent))
    assert math.floor(40*rate)<=len(sent)<=math.floor(40*rate)+1
    for first in range(len(sent)):
        for last in range(first,len(sent)):
            assert last-first+1 <= rate*(sent[last]-sent[first]+1)+1+1e-12
    advance(engine,math.ceil(100/rate))
    assert len(engine.completed_packet_ids)==60 and engine.check_conservation()
    depart = engine.current_tick+20
    engine.instantiate(DemandDeclaration("later",depart,("U","D")))
    advance(engine,25)
    assert ticks(engine,EventType.LINK_EXIT,"U")[-1] == depart+1


def test_receiving_vacancy_obeys_the_backward_wave_and_fifo():
    links = {"U":link("U",.5), "D":link("D",1, wave=2, storage=1)}
    engine = BoundedOpenSendingLoadingEngine(**config(links,{"U":.5,"D":1},nodes=(Node("N",("U",),("D",)),)))
    for i in range(3):
        engine.instantiate(DemandDeclaration(str(i),0,("U","D")))
    advance(engine,25)
    entries = ticks(engine,EventType.LINK_ENTRY,"D")
    exits = ticks(engine,EventType.LINK_EXIT,"D")
    assert len(entries)==3 and entries[1:]==tuple(t+5 for t in exits[:-1])
    assert [e.packet_id for e in engine.event_log if e.event_type==EventType.LINK_ENTRY and e.entity_id=="D"] == ["P1","P2","P3"]
    assert engine.check_conservation()


def test_closed_governance_cannot_refill_the_open_clock():
    links = {"U":link("U",.25),"D":link("D",10)}
    node = Node("N",("U",),("D",))
    engine = BoundedOpenSendingLoadingEngine(**config(links,{"U":.25,"D":10},nodes=(node,)))
    movement = "movement:U->D"
    engine.set_movement_governance_open("N",movement,False)
    engine.instantiate(DemandDeclaration("held",0,("U","D")))
    advance(engine,50)
    assert ticks(engine,EventType.LINK_EXIT,"U")==()
    engine.set_movement_governance_open("N",movement,True)
    advance(engine,10)
    assert ticks(engine,EventType.LINK_EXIT,"U")== (54,)


def signal_fixture(*, sparse=False):
    links = {"U":link("U",.25,wave=10), "D":link("D",10,wave=10)}
    junction = JunctionSpec("N",("U",),("D",),movement_specs=(MovementSpec("U","D",signal_group_id="ggrr"),))
    return config(links,{"U":.25,"D":10},nodes=(Node("N",("U",),("D",),junction_spec=junction),),sparse=sparse)


@pytest.mark.parametrize("offset",(0,1,2,3,5,10))
def test_original_paper_i_ggrr_has_no_phase_alias(offset):
    engine = BoundedOpenSendingLoadingEngine(**signal_fixture())
    prior = GateAwareFractionalServiceLoadingEngine(**signal_fixture())
    for run in (engine,prior):
        for i in range(200):
            run.instantiate(DemandDeclaration(str(i),0,("U","D")))
    for t in range(1,161):
        green = (t+offset)%4 < 2
        for run in (engine,prior):
            run.set_signal_group_open("ggrr",green)
            run.step()
    actual = ticks(engine,EventType.LINK_ENTRY,"D")
    assert actual == ticks(prior,EventType.LINK_ENTRY,"D")
    assert len(actual)==20 and all((tick+offset)%4<2 for tick in actual)


def test_fixed_time_driver_reuses_the_paper_i_experiment():
    from urban_cybernetics.experiments.boreenmanna_audit import _periodic_fixture_engine

    class FixedBoundedEngine(FixedTimeSignalControlMixin, BoundedOpenSendingLoadingEngine):
        pass

    for offset in (0,1,2,3,5,10):
        old, _, provider = _periodic_fixture_engine(
            rate=.25, cycle_ticks=4, green_ticks=2, offset_ticks=offset,
            service_mode=GATE_AWARE_FRACTIONAL_SERVICE_MODE,
        )
        new = FixedBoundedEngine(
            links=old.links, nodes=tuple(old.nodes.values()), fixed_time_signal_provider=provider,
            node_transfer_policy=GeneralMovementAllocator(tuple(old.nodes.values())),
            gate_aware_fractional_service_config=old.gate_aware_fractional_service_config,
        )
        for engine in (old,new):
            for i in range(200):
                engine.instantiate(DemandDeclaration(str(i),0,("U","D")))
            advance(engine,160)
        actual = ticks(new,EventType.LINK_ENTRY,"D")
        assert actual == ticks(old,EventType.LINK_ENTRY,"D")
        assert len(actual)==20
        assert new.event_log==old.event_log


def test_zero_lane_group_capacity_preserves_the_controlled_fraction():
    links = {"U":link("U",.25),"D":link("D",10)}
    movement = MovementSpec("U","D",lane_group_ids=("meter",))
    junction = JunctionSpec("N",("U",),("D",),movement_specs=(movement,),lane_group_ids=("meter",))
    node = Node("N",("U",),("D",),junction_spec=junction)
    engine = BoundedOpenSendingLoadingEngine(**config(links,{"U":.25,"D":10},nodes=(node,)))
    engine.set_lane_group_capacity("N","meter",0)
    engine.instantiate(DemandDeclaration("held",0,("U","D")))
    advance(engine,40)
    assert ticks(engine,EventType.LINK_EXIT,"U")==()
    engine.set_lane_group_capacity("N","meter",1)
    advance(engine,5)
    assert ticks(engine,EventType.LINK_EXIT,"U") == (44,)


def test_city_idle_links_do_not_materialize_their_clocks():
    links = {f"L{i}":link(f"L{i}",.2) for i in range(200)}
    engine = BoundedOpenSendingCityEngine(**config(links,dict.fromkeys(links,.2),sparse=True))
    advance(engine,100)
    assert engine.city_scale_v2_summary.sending_domains_prepared==0
    assert set(engine._open_clock.values())=={(0,1.0)}
    engine.instantiate(DemandDeclaration("first",101,("L0",)))
    advance(engine,3)
    assert ticks(engine,EventType.LINK_EXIT)==(102,)
    assert engine.city_scale_v2_summary.sending_domains_prepared==1
    assert engine._open_clock["L1"]==(0,1.0)


@pytest.fixture(scope="module")
def native_bridge():
    name = os.environ.get("UC_BOUNDED_OPEN_SENDING_LIBRARY")
    if not name:
        pytest.skip("set UC_BOUNDED_OPEN_SENDING_LIBRARY to the opt-in native build")
    path = Path(__file__).resolve().parents[1]/"experiments/bounded_open_sending_v1/sending_bridge.py"
    spec=importlib.util.spec_from_file_location("uc_bounded_sending_tests",path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module,name


@pytest.mark.parametrize("sparse",(False,True))
@pytest.mark.parametrize("controlled",(False,True))
def test_python_rust_exact_events(native_bridge, sparse, controlled):
    bridge, library = native_bridge
    py_class = BoundedOpenSendingCityEngine if sparse else BoundedOpenSendingLoadingEngine
    old_class = CityScaleV2LoadingEngine if sparse else GateAwareFractionalServiceLoadingEngine
    if controlled:
        kwargs = signal_fixture(sparse=sparse)
    else:
        links={name:link(name,rate,wave=10) for name,rate in (("U",.4),("D",.5))}
        kwargs=config(links,{"U":.4,"D":.5},nodes=(Node("N",("U",),("D",)),),sparse=sparse)
    engine=py_class(**kwargs)
    reference=old_class(**kwargs)
    demands=tuple(bridge.DemandSpec(str(i),i//3+1,("U","D")) for i in range(22))
    run_class=bridge.BoundedOpenSendingCityRun if sparse else bridge.BoundedOpenSendingRun
    native_args=(reference,) if sparse else (reference,demands)
    with run_class(*native_args,library=library,semantic_profile="python_v1_compat") as run:
        run.start()
        for tick in range(1,100):
            if controlled:
                green=tick%4<2
                engine.set_signal_group_open("ggrr",green)
                run.signal("ggrr",green)
            else:
                if tick in (10,18):
                    engine.set_receiving_open("D",tick==18)
                    run.gate("D",tick==18)
                if tick in (25,41):
                    engine.set_movement_governance_open("N","movement:U->D",tick==41)
                    run.movement("N","movement:U->D",tick==41)
            for demand in demands:
                if demand.departure==tick:
                    engine.instantiate(DemandDeclaration(demand.demand_id,demand.departure,demand.route))
                    if sparse:
                        run.submit(demand)
            engine.step()
            run.advance()
        assert run.sending_policy_id == BOUNDED_OPEN_SENDING_POLICY
        expected = [(e.sequence_number, e.packet_id, e.event_type.value, e.entity_id, e.physical_tick)
                    for e in engine.event_log]
        assert run.events() == expected
        assert run.lib.pp_service_record_count(run._engine) == 0
        with run.reconstruct() as replay:
            assert replay.events() == expected
            assert replay.snapshot() == run.snapshot()
        assert engine.check_conservation()
