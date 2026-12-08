// SPDX-License-Identifier: MPL-2.0
use super::*;

fn diverge(shared: bool, partial: bool) -> Engine {
    let links = [
        LinkConfig {
            lag: 1,
            sending: 3,
            receiving: 3,
            storage: 20,
        },
        LinkConfig {
            lag: 1,
            sending: 1,
            receiving: 1,
            storage: 20,
        },
        LinkConfig {
            lag: 1,
            sending: 1,
            receiving: 1,
            storage: 20,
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
    let mut e = Engine::new(&links, &demands, &routes, 2).unwrap();
    let movement = |downstream, boundary, lane_mask| MovementConfig {
        upstream: 0,
        downstream,
        boundary,
        priority: 1,
        signal: NONE,
        reserved: 0,
        conflict_mask: 0,
        lane_mask,
    };
    e.add_node(
        &[0],
        &[1, 2],
        &[
            movement(1, 0, 1),
            movement(2, 1, if shared { 1 } else { 2 }),
        ],
        &[],
        &[2, 2],
        partial,
    )
    .unwrap();
    e.select_semantics(1).unwrap();
    e.gate(1, false).unwrap();
    e.gate(2, false).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    e
}

#[test]
fn corrected_partial_bypass_and_coupled_replay_refusal() {
    let mut uncoupled = diverge(false, true);
    uncoupled.gate(2, true).unwrap();
    uncoupled.advance(1).unwrap();
    assert_eq!(uncoupled.packets[1].position, 1);
    assert_eq!(uncoupled.packets[0].position, 0);
    assert!(uncoupled.reconstruct(&uncoupled.events, 2).is_ok());
    let mut coupled = diverge(true, true);
    coupled.gate(2, true).unwrap();
    coupled.advance(1).unwrap();
    assert_eq!(coupled.packets[1].position, 0);
    assert!(coupled.reconstruct(&uncoupled.events, 2).is_err());
    let mut strict = diverge(false, false);
    strict.gate(2, true).unwrap();
    strict.advance(1).unwrap();
    assert_eq!(strict.packets[1].position, 0);
    assert!(strict.reconstruct(&uncoupled.events, 2).is_err());
}

#[test]
fn semantic_identity_is_one_shot_and_replay_inherits_it() {
    let e = diverge(false, true);
    let mut replay = e.reconstruct(&e.events, e.tick).unwrap();
    assert!(replay.corrected());
    assert_eq!(
        unsafe { std::ffi::CStr::from_ptr(semantics::pp_semantic_profile_id(&replay)) }.to_bytes(),
        b"ltm_corrected_v1"
    );
    assert!(replay.select_semantics(0).is_err());
    assert!(unsafe { pp_deficit(&replay, 0) }.is_nan());
    assert!(replay.deficit(0).is_none());
    assert!(e.deficit(0).is_some());
}

#[test]
fn semantic_selection_rejects_unknown_without_committing_selection() {
    let links = [LinkConfig {
        lag: 1,
        sending: 1,
        receiving: 1,
        storage: 5,
    }];
    let mut e = Engine::new(&links, &[], &[], 0).unwrap();
    assert!(e.select_semantics(999).is_err());
    assert!(e.select_semantics(1).is_ok());
    assert!(e.select_semantics(0).is_err());
    assert!(e.corrected());
    e.start().unwrap();
    assert!(e.select_semantics(1).is_err());
}

#[test]
fn corrected_bootstrap_fraction_and_late_admission_debit() {
    let links = [LinkConfig {
        lag: 1,
        sending: 1,
        receiving: 2,
        storage: 5,
    }];
    let mut e = Engine::new(&links, &[], &[], 0).unwrap();
    e.configure_physics(0, 1, 1., 1.5, 1.5).unwrap();
    e.select_semantics(1).unwrap();
    e.start().unwrap();
    e.advance(1).unwrap();
    assert_eq!(e.physics[0].receiving_out, 3.);
    e.submit_demand(1, &[0]).unwrap();
    assert_eq!(e.physics[0].receiving_out, 2.);
    e.submit_demand(1, &[0]).unwrap();
    assert_eq!(e.packet_count, 1);
    e.advance(1).unwrap();
    assert_eq!(e.packet_count, 2);
    assert_eq!(e.physics[0].receiving_out, 2.5);
}

#[test]
fn corrected_quarter_rate_admission_is_four_eight_twelve() {
    let links = [LinkConfig {
        lag: 1,
        sending: 1,
        receiving: 1,
        storage: 5,
    }];
    let mut e = Engine::new(&links, &[], &[], 0).unwrap();
    e.configure_physics(0, 1, 1., 0.25, 0.25).unwrap();
    e.select_semantics(1).unwrap();
    e.start().unwrap();
    for _ in 0..3 {
        e.submit_demand(0, &[0]).unwrap();
    }
    e.advance(12).unwrap();
    assert_eq!(
        e.events
            .iter()
            .filter(|e| e.kind == INSTANTIATED)
            .map(|e| e.tick)
            .collect::<Vec<_>>(),
        vec![4, 8, 12]
    );
}
