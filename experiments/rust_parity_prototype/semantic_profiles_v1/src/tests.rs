// SPDX-License-Identifier: MPL-2.0
use super::*;

#[test]
fn city_origin_keeps_last_exposed_budget_until_a_junction_query() {
    let mut e = Engine::new(
        &[LinkConfig {
            lag: 200,
            sending: 1,
            receiving: 1,
            storage: 100,
        }],
        &[],
        &[],
        0,
    )
    .unwrap();
    let rate = 0.013333333333333334;
    e.configure_physics(0, 1, rate, rate, rate).unwrap();
    e.gate_aware_service = true;
    e.configure_city().unwrap();
    e.start().unwrap();
    e.advance(75).unwrap();
    e.submit_demand(75, &[0]).unwrap();
    assert_eq!(e.packet_count, 1);
    assert_eq!(e.events[0].tick, 75);
    assert_eq!(e.physics[0].receiving_out.to_bits(), rate.to_bits());
    assert_eq!(e.city.as_ref().unwrap().summary.receiving_domains, 0);
}

#[test]
fn city_lazy_receiving_uses_elapsed_multiplication_and_explicit_materialization() {
    let mut e = chain(0);
    let rate = 0.013333333333333334;
    e.configure_physics(1, 1, rate, rate, rate).unwrap();
    e.gate_aware_service = true;
    e.configure_city().unwrap();
    e.start().unwrap();
    e.advance(75).unwrap();
    e.prepare_city_receiving(1);
    assert_eq!(
        e.physics[1].receiving_in.to_bits(),
        (rate + 74. * rate).to_bits()
    );
    assert_eq!(e.physics[1].receiving_integer, 1);
    e.finish_city_receiving().unwrap();
    let closing = e.physics[1].receiving_out;
    e.advance(25).unwrap();
    e.materialize_city_receiving().unwrap();
    assert_eq!(
        e.physics[1].receiving_out.to_bits(),
        (closing + 25. * rate).min(2.).to_bits()
    );
}

#[test]
fn cached_runtime_routes_preserve_boundaries_and_rejected_submission_is_atomic() {
    let mut e = chain(0);
    e.start().unwrap();
    for _ in 0..1_000 {
        e.submit_demand(100, &[0, 1, 0, 1]).unwrap();
    }
    let route_len = e.routes.len();
    let boundaries = e.boundary_pairs.clone();
    let pools = e.route_index.len();
    for _ in 0..1_000 {
        e.submit_demand(100, &[0, 1, 0, 1]).unwrap();
    }
    assert_eq!(e.routes.len(), route_len);
    assert_eq!(e.boundary_pairs, boundaries);
    assert_eq!(e.route_index.len(), pools);
    assert!(e.submit_demand(0, &[0, 50, 1]).is_err());
    assert_eq!(e.demands.len(), 2_000);
    assert_eq!(e.routes.len(), route_len);
    assert!(e.events.is_empty());
}

#[test]
fn city_mode_rejects_base_readiness_and_started_engines() {
    let mut e = chain(0);
    assert!(e.configure_city().is_err());
    e.gate_aware_service = true;
    e.readiness_enabled = true;
    assert!(e.configure_city().is_err());
    e.readiness_enabled = false;
    e.start().unwrap();
    assert!(e.configure_city().is_err());
}

#[test]
fn terminal_and_source_nodes_do_not_require_transfer_movements() {
    let mut e = chain(0);
    e.add_node(&[], &[0], &[], &[], &[], false).unwrap();
    e.add_node(&[1], &[], &[], &[], &[], false).unwrap();
    e.gate_aware_service = true;
    e.configure_city().unwrap();
    e.start().unwrap();
    e.submit_demand(0, &[1]).unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.packets[0].status, COMPLETED);
    assert_eq!(e.city.as_ref().unwrap().summary.canonical_events, 2);
    assert!(e.service_records.is_empty());
    assert!(e.reconstruct(&e.events, e.tick).is_ok());
}

fn link(lag: u32, storage: u32) -> LinkConfig {
    LinkConfig {
        lag,
        sending: 20,
        receiving: 20,
        storage,
    }
}
fn chain(n: u32) -> Engine {
    let links = [link(1, 100), link(1, 100)];
    let demands: Vec<_> = (0..n)
        .map(|_| DemandConfig {
            departure: 0,
            offset: 0,
            length: 2,
        })
        .collect();
    let routes = [
        RouteStep {
            link: 0,
            boundary: 0,
        },
        RouteStep {
            link: 1,
            boundary: NONE,
        },
    ];
    Engine::new(&links, &demands, &routes, 1).unwrap()
}
#[test]
fn ffi_layouts() {
    assert_eq!(size_of::<LinkConfig>(), 16);
    assert_eq!(size_of::<DemandConfig>(), 16);
    assert_eq!(size_of::<PhysicalEvent>(), 32);
    assert_eq!(size_of::<PacketState>(), 48);
    assert_eq!(size_of::<MovementConfig>(), 40);
    assert_eq!(size_of::<TraceRecord>(), 24);
    assert_eq!(size_of::<PhysicsState>(), 72);
}
#[test]
fn fractional_sending_expires_whole_opportunities() {
    let mut e = chain(0);
    e.configure_physics(0, 1, 1.5, 20., 20.).unwrap();
    e.start().unwrap();
    let mut budgets = Vec::new();
    for _ in 0..6 {
        e.advance(1).unwrap();
        budgets.push(e.physics[0].sending_integer);
    }
    assert_eq!(budgets, [1, 2, 1, 2, 1, 2]);
    assert_eq!(e.physics[0].sending_out, 0.);
}
#[test]
fn fractional_receiving_retains_unused_whole_credit_but_bounds_it() {
    let mut e = chain(0);
    e.configure_physics(1, 1, 20., 0.5, 0.5).unwrap();
    e.start().unwrap();
    let mut budgets = Vec::new();
    for _ in 0..6 {
        e.advance(1).unwrap();
        budgets.push(e.physics[1].receiving_integer);
    }
    assert_eq!(budgets, [0, 1, 1, 2, 2, 2]);
    assert_eq!(e.physics[1].receiving_out, 2.);
}
#[test]
fn fractional_receiving_serves_one_then_two() {
    let mut e = chain(6);
    e.configure_physics(1, 1, 20., 1.5, 1.5).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[1].entries.total(), 1);
    assert_eq!(e.physics[1].receiving_out, 2.);
    e.advance(1).unwrap();
    assert_eq!(e.physics[1].entries.total(), 3);
    assert_eq!(e.physics[1].receiving_out, 1.5);
}
#[test]
fn backward_wave_vacancy_waits_for_the_lag() {
    let links = [link(1, 4), link(1, 1)];
    let routes = [
        RouteStep {
            link: 1,
            boundary: NONE,
        },
        RouteStep {
            link: 0,
            boundary: 0,
        },
        RouteStep {
            link: 1,
            boundary: NONE,
        },
    ];
    let demands = [
        DemandConfig {
            departure: 0,
            offset: 0,
            length: 1,
        },
        DemandConfig {
            departure: 0,
            offset: 1,
            length: 2,
        },
    ];
    let mut e = Engine::new(&links, &demands, &routes, 1).unwrap();
    e.configure_physics(1, 3, 20., 20., 20.).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.occupancy[1], 0);
    assert_eq!(e.receiving_slots(1), 0);
    e.advance(2).unwrap();
    assert_eq!(e.physics[0].exits.total(), 0);
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].exits.total(), 1);
    assert_eq!(e.physics[1].entries.total(), 2);
}
#[test]
fn tick_zero_integer_metadata_is_preserved() {
    let mut e = chain(6);
    e.configure_physics(0, 1, 0.5, 0.5, 0.).unwrap();
    e.start().unwrap();
    assert_eq!(e.packet_count, 6);
    assert_eq!(e.physics[0].receiving_integer, 20);
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].receiving_integer, 0);
}
#[test]
fn canonical_fold_ignores_live_link_and_credit_caches() {
    let mut e = chain(8);
    e.configure_physics(1, 2, 0.5, 1.5, 1.5).unwrap();
    e.start().unwrap();
    e.advance(4).unwrap();
    let expected = e.reconstruct(&e.events, e.tick).unwrap();
    e.heads.fill(NONE);
    e.tails.fill(NONE);
    e.occupancy.fill(999);
    e.physics[0].entries = Default::default();
    e.physics[0].sending_out = 0.123;
    let rebuilt = e.reconstruct(&e.events, e.tick).unwrap();
    assert_eq!(rebuilt.heads, expected.heads);
    assert_eq!(rebuilt.occupancy, expected.occupancy);
    assert_eq!(rebuilt.physics[0].entries.total(), 8);
    assert_eq!(rebuilt.events, expected.events);
}
#[test]
fn reject_tampered_event_sequence_route_tick_and_lifecycle() {
    let mut e = chain(4);
    e.start().unwrap();
    e.advance(4).unwrap();
    for mode in 0..7 {
        let mut events = e.events.clone();
        match mode {
            0 => events[0].sequence = 1,
            1 => events[1].link = 1,
            2 => events[0].tick = 99,
            3 => events[0].packet = 999,
            4 => events[1].downstream = 0,
            5 => events[0].kind = COMPLETE,
            _ => events[0].kind = 999,
        }
        assert!(
            e.reconstruct(&events, e.tick).is_err(),
            "tamper mode {mode}"
        );
    }
    assert!(e.reconstruct(&e.events[..1], e.tick).is_err());
}
#[test]
fn reconstructed_state_cannot_be_resumed_or_controlled() {
    let mut e = chain(4);
    e.start().unwrap();
    e.advance(1).unwrap();
    let mut r = e.reconstruct(&e.events, e.tick).unwrap();
    assert!(r.start().is_err());
    assert!(r.advance(1).is_err());
    assert!(r.gate(0, false).is_err());
    assert!(r.cancel(0).is_err());
}
#[test]
fn rejected_configuration_and_cancel_do_not_mutate_events() {
    let mut e = chain(4);
    assert!(e.configure_physics(0, 0, 1., 1., 1.).is_err());
    assert!(e.configure_physics(0, 1, f64::NAN, 1., 1.).is_err());
    assert!(e.configure_physics(0, 1, 1., 0.5, 3.).is_err());
    e.start().unwrap();
    assert!(e.cancel(50).is_err());
    assert_eq!(e.events.len(), 8);
    e.advance(1).unwrap();
}
#[test]
fn many_owned_runs_and_event_folds() {
    for _ in 0..1000 {
        let mut e = chain(8);
        e.configure_physics(1, 3, 1.5, 0.5, 0.5).unwrap();
        e.start().unwrap();
        e.advance(40).unwrap();
        assert!(e.packets.iter().all(|p| p.status == COMPLETED));
        let r = e.reconstruct(&e.events, e.tick).unwrap();
        assert_eq!(r.events, e.events);
        assert_eq!(r.occupancy, [0, 0]);
    }
}

fn merge() -> Engine {
    let links = [link(1, 100), link(1, 100), link(1, 100)];
    let routes = [
        RouteStep {
            link: 0,
            boundary: 0,
        },
        RouteStep {
            link: 2,
            boundary: NONE,
        },
        RouteStep {
            link: 1,
            boundary: 1,
        },
        RouteStep {
            link: 2,
            boundary: NONE,
        },
    ];
    let demands: Vec<_> = (0..20)
        .map(|i| DemandConfig {
            departure: 0,
            offset: if i < 10 { 0 } else { 2 },
            length: 2,
        })
        .collect();
    let mut e = Engine::new(&links, &demands, &routes, 2).unwrap();
    e.configure_physics(2, 1, 20., 1., 1.).unwrap();
    let a = MovementConfig {
        upstream: 0,
        downstream: 2,
        boundary: 0,
        priority: 3,
        signal: NONE,
        reserved: 0,
        conflict_mask: 0,
        lane_mask: 0,
    };
    let b = MovementConfig {
        upstream: 1,
        boundary: 1,
        priority: 1,
        ..a
    };
    e.add_node(&[0, 1], &[2], &[a, b], &[], &[], false).unwrap();
    e
}
#[test]
fn general_priority_merge_obeys_three_to_one_share() {
    let mut e = merge();
    e.start().unwrap();
    e.advance(8).unwrap();
    assert_eq!(e.physics[0].exits.total(), 6);
    assert_eq!(e.physics[1].exits.total(), 2);
}
#[test]
fn governance_closes_movements_without_losing_other_supply() {
    let mut e = merge();
    e.movement_open(0, false).unwrap();
    e.start().unwrap();
    e.advance(2).unwrap();
    assert_eq!(e.physics[0].exits.total(), 0);
    assert_eq!(e.physics[1].exits.total(), 2);
    e.movement_open(0, true).unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].exits.total(), 1);
}
#[test]
fn shared_conflict_and_lane_capacity_bound_general_allocation() {
    let mut e = chain(8);
    let m = MovementConfig {
        upstream: 0,
        downstream: 1,
        boundary: 0,
        priority: 1,
        signal: NONE,
        reserved: 0,
        conflict_mask: 1,
        lane_mask: 1,
    };
    e.add_node(&[0], &[1], &[m], &[3], &[2], false).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].exits.total(), 2);
    e.resource_capacity(0, 1, 0, 4).unwrap();
    e.resource_capacity(0, 0, 0, 0).unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].exits.total(), 2);
    e.resource_capacity(0, 0, 0, 3).unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].exits.total(), 5);
}
#[test]
fn partial_fifo_can_bypass_an_independent_blocked_movement() {
    let links = [link(1, 100); 3];
    let routes = [
        RouteStep {
            link: 0,
            boundary: 0,
        },
        RouteStep {
            link: 1,
            boundary: NONE,
        },
        RouteStep {
            link: 0,
            boundary: 1,
        },
        RouteStep {
            link: 2,
            boundary: NONE,
        },
    ];
    let demands = [
        DemandConfig {
            departure: 0,
            offset: 0,
            length: 2,
        },
        DemandConfig {
            departure: 0,
            offset: 2,
            length: 2,
        },
    ];
    for partial in [false, true] {
        let mut e = Engine::new(&links, &demands, &routes, 2).unwrap();
        let a = MovementConfig {
            upstream: 0,
            downstream: 1,
            boundary: 0,
            priority: 1,
            signal: NONE,
            reserved: 0,
            conflict_mask: 0,
            lane_mask: 0,
        };
        let b = MovementConfig {
            downstream: 2,
            boundary: 1,
            ..a
        };
        e.add_node(&[0], &[1, 2], &[a, b], &[], &[], partial)
            .unwrap();
        e.gate(1, false).unwrap();
        e.start().unwrap();
        e.advance(1).unwrap();
        assert_eq!(e.physics[2].entries.total(), u64::from(partial));
        assert!(e.reconstruct(&e.events, e.tick).is_ok());
    }
}

#[test]
fn runtime_demand_registers_unused_declared_movement_and_preserves_ids() {
    let mut e = chain(0);
    let m = MovementConfig {
        upstream: 0,
        downstream: 1,
        boundary: NONE,
        priority: 1,
        signal: NONE,
        reserved: 0,
        conflict_mask: 0,
        lane_mask: 0,
    };
    e.add_node(&[0], &[1], &[m], &[], &[], false).unwrap();
    e.start().unwrap();
    let id = e.submit_demand(0, &[0, 1]).unwrap();
    assert_eq!(id, 0);
    assert_eq!(e.packet_count, 1);
    assert_ne!(e.movement_by_boundary[0], NONE);
    e.advance(2).unwrap();
    assert_eq!(e.packets[0].status, COMPLETED);
    assert_eq!(e.reconstruct(&e.events, e.tick).unwrap().events, e.events);
}
#[test]
fn runtime_demand_defers_and_does_not_preempt_the_current_tick_budget() {
    let mut e = chain(0);
    e.start().unwrap();
    e.configure_physics(0, 1, 1., 1., 1.).unwrap_err();
    e.submit_demand(3, &[0, 1]).unwrap();
    e.submit_demand(0, &[0]).unwrap();
    assert_eq!(e.packet_count, 1);
    assert_eq!(e.packets[0].demand, 1);
    e.advance(3).unwrap();
    assert_eq!(e.packet_count, 2);
    assert_eq!(e.packets[1].demand, 0);
}
#[test]
fn runtime_submission_metadata_prefix_handles_same_tick_deferrals() {
    let mut e = chain(0);
    e.start().unwrap();
    e.submit_demand(5, &[0]).unwrap();
    e.submit_demand(6, &[1]).unwrap();
    let early = e.reconstruct_prefix(&[], 0, 1).unwrap();
    assert_eq!(early.pending, [0]);
    let before = e.reconstruct_prefix(&[], 0, 0).unwrap();
    assert!(before.pending.is_empty());
    e.advance(1).unwrap();
    e.submit_demand(8, &[0]).unwrap();
    assert!(e.reconstruct_prefix(&[], 0, 3).is_err());
}
#[test]
fn invalid_runtime_demand_is_atomic_and_readonly_snapshot_rejects_it() {
    let mut e = chain(0);
    e.start().unwrap();
    assert!(e.submit_demand(0, &[]).is_err());
    assert!(e.submit_demand(0, &[0, 999]).is_err());
    assert!(e.demands.is_empty());
    assert!(e.events.is_empty());
    assert_eq!(e.boundary_pairs, [(0, 1)]);
    let mut rebuilt = e.reconstruct(&e.events, 0).unwrap();
    assert!(rebuilt.submit_demand(0, &[0]).is_err());
}
#[test]
fn gate_aware_idle_and_red_preserve_fraction_without_adding_allowance() {
    let mut e = chain(0);
    e.configure_physics(0, 1, 0.5, 20., 20.).unwrap();
    e.gate_aware_service = true;
    let m = MovementConfig {
        upstream: 0,
        downstream: 1,
        boundary: NONE,
        priority: 1,
        signal: 0,
        reserved: 0,
        conflict_mask: 0,
        lane_mask: 0,
    };
    e.add_node(&[0], &[1], &[m], &[], &[], false).unwrap();
    e.start().unwrap();
    e.advance(3).unwrap();
    assert_eq!(e.physics[0].sending_out, 0.);
    e.submit_demand(0, &[0, 1]).unwrap();
    e.signal_open(0, true).unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].sending_out, 0.5);
    assert_eq!(e.physics[0].exits.total(), 0);
    e.signal_open(0, false).unwrap();
    e.advance(5).unwrap();
    assert_eq!(e.physics[0].sending_out, 0.5);
    e.signal_open(0, true).unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].exits.total(), 1);
    assert_eq!(e.physics[0].sending_out, 0.);
}
#[test]
fn gate_aware_control_is_distinct_from_governance_and_receiving_supply() {
    let mut e = chain(4);
    e.gate_aware_service = true;
    e.configure_physics(0, 1, 0.5, 20., 20.).unwrap();
    let m = MovementConfig {
        upstream: 0,
        downstream: 1,
        boundary: 0,
        priority: 1,
        signal: 0,
        reserved: 0,
        conflict_mask: 0,
        lane_mask: 0,
    };
    e.add_node(&[0], &[1], &[m], &[], &[], false).unwrap();
    e.signal_open(0, true).unwrap();
    e.movement_open(0, false).unwrap();
    e.gate(1, false).unwrap();
    e.start().unwrap();
    e.advance(3).unwrap();
    assert_eq!(e.physics[0].sending_out, 0.5);
    assert_eq!(e.physics[0].exits.total(), 0);
    let records: Vec<_> = e
        .service_records
        .iter()
        .filter(|r| r.link == 0 && r.kind == 0)
        .collect();
    assert_eq!(records.len(), 3);
    assert!(records.iter().all(|r| r.control == 1.));
    assert_eq!(records[1].expired, 1);
}
#[test]
fn service_ffi_layouts() {
    assert_eq!(size_of::<service::ServiceRecord>(), 112);
    assert_eq!(size_of::<service::ServiceMember>(), 16);
}

fn readiness_engine(controlled: bool, initial: f64, tr: f64) -> Engine {
    let mut e = chain(4);
    e.gate_aware_service = true;
    e.readiness_enabled = true;
    e.configure_readiness(0, 1., 2., tr, initial, controlled)
        .unwrap();
    e.configure_readiness(1, 1., 2., tr, 1., false).unwrap();
    e
}
#[test]
fn readiness_ffi_layouts() {
    assert_eq!(size_of::<readiness::ReadinessRecord>(), 64);
    assert_eq!(size_of::<readiness::ReadinessState>(), 96);
    assert_eq!(size_of::<readiness::ReadinessAggregate>(), 104);
}
#[test]
fn readiness_uses_interval_mean_and_exact_green_closing_state() {
    let mut e = readiness_engine(true, 0., 10.);
    e.configure_physics(0, 1, 1., 20., 20.).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    let state = e.readiness_state(0).unwrap();
    let decay = (-0.5_f64).exp();
    assert_eq!(state.closing, 1. - decay);
    assert_eq!(state.mean, 1. - 2. * (1. - decay));
    assert_eq!(e.service_records[0].effective, state.mean);
    assert!(state.mean < state.closing);
    assert_eq!(e.physics[0].exits.total(), 0);
}
#[test]
fn readiness_red_decays_without_service_and_infinite_memory_holds() {
    for tr in [10., -1.] {
        let mut e = readiness_engine(true, 0.5, tr);
        let m = MovementConfig {
            upstream: 0,
            downstream: 1,
            boundary: 0,
            priority: 1,
            signal: 0,
            reserved: 0,
            conflict_mask: 0,
            lane_mask: 0,
        };
        e.add_node(&[0], &[1], &[m], &[], &[], false).unwrap();
        e.start().unwrap();
        e.advance(1).unwrap();
        let s = e.readiness_state(0).unwrap();
        assert_eq!(s.mode, 1);
        assert_eq!(
            s.closing,
            if tr == -1. {
                0.5
            } else {
                0.5 * (-0.1_f64).exp()
            }
        );
        assert_eq!(e.service_records[0].effective, 0.);
        assert_eq!(e.physics[0].sending_out, 0.);
    }
}
#[test]
fn readiness_idle_resets_to_one_and_uncontrolled_domains_remain_one() {
    let mut e = chain(0);
    e.gate_aware_service = true;
    e.readiness_enabled = true;
    e.configure_readiness(0, 1., 2., 10., 0.2, true).unwrap();
    e.configure_readiness(1, 1., 2., 10., 0.1, false).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.readiness_state(0).unwrap().current, 1.);
    assert_eq!(e.readiness_state(0).unwrap().mode, 0);
    assert_eq!(e.readiness_state(1).unwrap().mode, 3);
}
#[test]
fn readiness_recording_modes_preserve_physics_and_change_retention_only() {
    let mut results = Vec::new();
    let mut counts = Vec::new();
    for mode in 0..3 {
        let mut e = readiness_engine(true, 0.1, 10.);
        e.readiness_recording_mode = mode;
        e.readiness_checkpoint = 5;
        e.configure_physics(0, 1, 0.5, 20., 20.).unwrap();
        e.start().unwrap();
        e.advance(30).unwrap();
        results.push(e.events.clone());
        counts.push(e.retained_record_count);
        assert_eq!(e.logical_record_count, 150);
    }
    assert_eq!(results[0], results[1]);
    assert_eq!(results[1], results[2]);
    assert!(counts[0] > counts[1] && counts[1] > counts[2]);
    assert_eq!(counts[2], 0);
}
#[test]
fn readiness_cannot_start_until_configured_or_modify_resumed_snapshots() {
    let mut e = chain(0);
    e.readiness_enabled = true;
    e.gate_aware_service = true;
    assert!(e.start().is_err());
    assert!(e.configure_readiness(0, 0., 2., 10., 1., true).is_err());
    assert!(e.configure_readiness(0, 1., 0., 10., 1., true).is_err());
    assert!(e.configure_readiness(0, 1., 2., 0., 1., true).is_err());
    assert!(
        e.configure_readiness(0, 1., 2., 10., f64::NAN, true)
            .is_err()
    );
    e.configure_readiness(0, 1., 2., 10., 1., true).unwrap();
    e.configure_readiness(1, 1., 2., 10., 1., false).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    let mut rebuilt = e.reconstruct(&e.events, e.tick).unwrap();
    assert!(
        rebuilt
            .configure_readiness(0, 1., 2., 10., 1., true)
            .is_err()
    );
    assert!(rebuilt.advance(1).is_err());
}
