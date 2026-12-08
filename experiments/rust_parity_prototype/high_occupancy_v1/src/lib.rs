// SPDX-License-Identifier: MPL-2.0
//! Isolated parity-LTM prototype: fractional service, lagged receiving, general
//! junction allocation and event-derived reconstruction. The existing engine
//! and prior prototypes remain unchanged. Unsafe code is confined to FFI.

use std::collections::HashMap;
use std::ffi::c_char;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr;
use std::slice;

mod city;
mod demand;
mod junction;
mod physics;
mod high_occupancy;
mod pipeline;
mod readiness;
mod semantics;
use semantics::SemanticProfile;
mod replay;
mod service;
use junction::{Junction, MovementConfig, TraceRecord};
use physics::{LinkPhysics, PhysicsState};

const NONE: u32 = u32::MAX;
const IN_TRANSIT: u32 = 1;
const QUEUED: u32 = 2;
const COMPLETED: u32 = 3;
const CANCELLED: u32 = 4;
const INSTANTIATED: u32 = 0;
const LINK_ENTRY: u32 = 1;
const LINK_EXIT: u32 = 2;
const QUEUE_ENTRY: u32 = 3;
const QUEUE_EXIT: u32 = 4;
const COMPLETE: u32 = 5;
const CANCEL: u32 = 6;

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct LinkConfig {
    pub lag: u32,
    pub sending: u32,
    pub receiving: u32,
    pub storage: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct DemandConfig {
    pub departure: u64,
    pub offset: u32,
    pub length: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct RouteStep {
    pub link: u32,
    pub boundary: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PhysicalEvent {
    pub sequence: u64,
    pub tick: u64,
    pub packet: u32,
    pub link: u32,
    pub downstream: u32,
    pub kind: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct PacketState {
    pub entry_tick: u64,
    pub entry_sequence: u64,
    pub demand: u32,
    pub position: u32,
    pub previous: u32,
    pub next: u32,
    pub status: u32,
    pub queued: u32,
    pub queue_previous: u32,
    pub queue_next: u32,
}

#[derive(Clone, Copy, Debug)]
struct Candidate {
    eligibility: u64,
    entry_sequence: u64,
    packet: u32,
    upstream: u32,
    downstream: u32,
    boundary: u32,
    queued: bool,
    approved: bool,
    node: u32,
    movement: u32,
    reason: u32,
}

pub struct Engine {
    links: Vec<LinkConfig>,
    demands: Vec<DemandConfig>,
    routes: Vec<RouteStep>,
    packets: Vec<PacketState>,
    packet_count: u32,
    pending: Vec<u32>,
    demand_packet: Vec<u32>,
    heads: Vec<u32>,
    tails: Vec<u32>,
    queue_heads: Vec<u32>,
    queue_tails: Vec<u32>,
    occupancy: Vec<u32>,
    accepted: Vec<u32>,
    remaining: Vec<u32>,
    boundary_queued: Vec<u32>,
    initial_complete: Vec<u32>,
    initial_front: Vec<u32>,
    decision: Vec<u8>,
    open: Vec<bool>,
    blocked: Vec<bool>,
    candidates: Vec<Candidate>,
    events: Vec<PhysicalEvent>,
    tick: u64,
    started: bool,
    failed: bool,
    error: [u8; 160],
    physics: Vec<LinkPhysics>,
    nodes: Vec<Junction>,
    node_by_upstream: Vec<u32>,
    movement_by_boundary: Vec<u32>,
    movement_owner: Vec<(usize, usize)>,
    signals: Vec<bool>,
    traces: Vec<TraceRecord>,
    candidate_by_packet: Vec<u32>,
    query_targets: Vec<u32>,
    read_only: bool,
    semantic_profile: SemanticProfile,
    semantic_locked: bool,
    executing_tick: bool,
    boundary_pairs: Vec<(u32, u32)>,
    demand_submission_tick: Vec<u64>,
    gate_aware_service: bool,
    service_prepared: Vec<service::PreparedService>,
    service_records: Vec<service::ServiceRecord>,
    service_members: Vec<service::ServiceMember>,
    service_retained: Vec<bool>,
    readiness_enabled: bool,
    readiness: Vec<Option<readiness::ReadinessLink>>,
    readiness_records: Vec<readiness::ReadinessRecord>,
    readiness_recording_mode: u32,
    readiness_checkpoint: u64,
    logical_record_count: u64,
    retained_record_count: u64,
    boundary_index: HashMap<(u32, u32), u32>,
    route_index: HashMap<Vec<u32>, (u32, u32)>,
    city: Option<city::CityState>,
}

impl Engine {
    fn new(
        links: &[LinkConfig],
        demands: &[DemandConfig],
        routes: &[RouteStep],
        nb: u32,
    ) -> Option<Self> {
        let nl = links.len();
        let nd = demands.len();
        if nl == 0
            || links.iter().any(|link| link.lag == 0)
            || routes.iter().any(|step| {
                step.link as usize >= nl || (step.boundary != NONE && step.boundary >= nb)
            })
        {
            return None;
        }
        for demand in demands {
            let end = demand.offset as u64 + demand.length as u64;
            if demand.length == 0 || end > routes.len() as u64 {
                return None;
            }
            for position in 0..demand.length {
                let boundary = routes[(demand.offset + position) as usize].boundary;
                if (position + 1 < demand.length && boundary == NONE)
                    || (position + 1 == demand.length && boundary != NONE)
                {
                    return None;
                }
            }
        }
        let mut boundary_pairs = vec![(NONE, NONE); nb as usize];
        for (i, step) in routes.iter().enumerate() {
            if step.boundary != NONE {
                let pair = (step.link, routes.get(i + 1)?.link);
                let slot = &mut boundary_pairs[step.boundary as usize];
                if *slot != (NONE, NONE) && *slot != pair {
                    return None;
                }
                *slot = pair;
            }
        }
        let boundary_index = boundary_pairs
            .iter()
            .enumerate()
            .filter(|(_, pair)| **pair != (NONE, NONE))
            .map(|(i, pair)| (*pair, i as u32))
            .collect();
        let mut route_index = HashMap::new();
        for d in demands {
            let route = routes[d.offset as usize..(d.offset + d.length) as usize]
                .iter()
                .map(|r| r.link)
                .collect::<Vec<_>>();
            route_index.entry(route).or_insert((d.offset, d.length));
        }
        Some(Self {
            links: links.to_vec(),
            demands: demands.to_vec(),
            routes: routes.to_vec(),
            packets: vec![PacketState::default(); nd],
            packet_count: 0,
            pending: (0..nd as u32).collect(),
            demand_packet: vec![NONE; nd],
            heads: vec![NONE; nl],
            tails: vec![NONE; nl],
            queue_heads: vec![NONE; nl],
            queue_tails: vec![NONE; nl],
            occupancy: vec![0; nl],
            accepted: vec![0; nl],
            remaining: vec![0; nl],
            boundary_queued: vec![0; nb as usize],
            initial_complete: vec![0; nl],
            initial_front: vec![NONE; nl],
            decision: vec![0; nd],
            open: vec![true; nl],
            blocked: vec![false; nl],
            candidates: Vec::with_capacity(nd),
            events: Vec::with_capacity(1024),
            tick: 0,
            started: false,
            failed: false,
            error: [0; 160],
            physics: links.iter().map(LinkPhysics::from_declared).collect(),
            nodes: Vec::new(),
            node_by_upstream: vec![NONE; nl],
            movement_by_boundary: vec![NONE; nb as usize],
            movement_owner: Vec::new(),
            signals: Vec::new(),
            traces: Vec::new(),
            candidate_by_packet: vec![NONE; nd],
            query_targets: Vec::new(),
            read_only: false,
            semantic_profile: SemanticProfile::PythonV1Compat,
            semantic_locked: false,
            executing_tick: false,
            boundary_pairs,
            demand_submission_tick: vec![0; nd],
            gate_aware_service: false,
            service_prepared: Vec::new(),
            service_records: Vec::new(),
            service_members: Vec::new(),
            service_retained: Vec::new(),
            readiness_enabled: false,
            readiness: (0..nl).map(|_| None).collect(),
            readiness_records: Vec::new(),
            readiness_recording_mode: 0,
            readiness_checkpoint: 20,
            logical_record_count: 0,
            retained_record_count: 0,
            boundary_index,
            route_index,
            city: None,
        })
    }

    fn route_at(&self, p: u32) -> RouteStep {
        let packet = self.packets[p as usize];
        self.routes[(self.demands[packet.demand as usize].offset + packet.position) as usize]
    }

    fn downstream(&self, p: u32) -> u32 {
        let packet = self.packets[p as usize];
        let demand = self.demands[packet.demand as usize];
        if packet.position + 1 == demand.length {
            NONE
        } else {
            self.routes[(demand.offset + packet.position + 1) as usize].link
        }
    }

    fn emit(&mut self, p: u32, link: u32, downstream: u32, kind: u32) {
        self.events.push(PhysicalEvent {
            sequence: self.events.len() as u64,
            tick: self.tick,
            packet: p,
            link,
            downstream,
            kind,
        });
    }

    fn enter(&mut self, p: u32, link: u32) {
        let i = link as usize;
        let previous = self.tails[i];
        self.packets[p as usize].previous = previous;
        self.packets[p as usize].next = NONE;
        if previous == NONE {
            self.heads[i] = p;
        } else {
            self.packets[previous as usize].next = p;
        }
        self.tails[i] = p;
        self.occupancy[i] += 1;
        self.physics[i].entries.add(self.tick);
        self.accepted[i] += 1;
        self.packets[p as usize].entry_tick = self.tick;
        self.packets[p as usize].entry_sequence = self.events.len() as u64;
        self.emit(p, link, NONE, LINK_ENTRY);
        if let Some(city) = &mut self.city {
            city.due
                .entry(self.tick + self.links[i].lag as u64)
                .or_default()
                .push(link);
        }
    }

    fn leave(&mut self, p: u32, link: u32) {
        let packet = self.packets[p as usize];
        if packet.previous == NONE {
            self.heads[link as usize] = packet.next;
        } else {
            self.packets[packet.previous as usize].next = packet.next;
        }
        if packet.next == NONE {
            self.tails[link as usize] = packet.previous;
        } else {
            self.packets[packet.next as usize].previous = packet.previous;
        }
        self.packets[p as usize].previous = NONE;
        self.packets[p as usize].next = NONE;
        self.occupancy[link as usize] -= 1;
        self.physics[link as usize].exits.add(self.tick);
        self.emit(p, link, NONE, LINK_EXIT);
        if let Some(city) = &mut self.city {
            let head = self.heads[link as usize];
            if head == NONE {
                city.work.remove(&link);
            } else {
                let due =
                    self.packets[head as usize].entry_tick + self.links[link as usize].lag as u64;
                if due > self.tick {
                    city.work.remove(&link);
                    city.due.entry(due).or_default().push(link);
                }
            }
        }
    }

    fn admit(&mut self, demand: u32) {
        let p = self.packet_count;
        self.packet_count += 1;
        let link = self.routes[self.demands[demand as usize].offset as usize].link;
        self.packets[p as usize] = PacketState {
            demand,
            previous: NONE,
            next: NONE,
            status: IN_TRANSIT,
            queue_previous: NONE,
            queue_next: NONE,
            ..PacketState::default()
        };
        self.demand_packet[demand as usize] = p;
        self.emit(p, link, NONE, INSTANTIATED);
        self.enter(p, link);
        if self.corrected() && !self.executing_tick {
            // Bootstrap and submissions after a finalized tick debit its carry
            // immediately; the frozen integer allowance is never refreshed here.
            self.physics[link as usize].receiving_out -= 1.0;
        }
    }

    fn submit_pending(&mut self) {
        let mut remaining = 0;
        for i in 0..self.pending.len() {
            let d = self.pending[i];
            let demand = self.demands[d as usize];
            let link = self.routes[demand.offset as usize].link as usize;
            // Origin demand consumes the same lagged vacancy and receiving budget.
            if demand.departure <= self.tick && self.receiving_slots(link) > 0 {
                self.admit(d);
            } else {
                self.pending[remaining] = d;
                remaining += 1;
            }
        }
        self.pending.truncate(remaining);
    }

    fn eligible(&self, p: u32, link: usize) -> bool {
        self.tick - self.packets[p as usize].entry_tick >= self.links[link].lag as u64
    }

    fn remove_queue_head(&mut self, p: u32, link: usize) -> Result<(), &'static str> {
        if self.corrected() {
            return self.remove_corrected_queue_member(p, link);
        }
        if self.queue_heads[link] != p {
            return Err("queued transfer is not first in upstream queue");
        }
        let next = self.packets[p as usize].queue_next;
        self.queue_heads[link] = next;
        if next == NONE {
            self.queue_tails[link] = NONE;
        } else {
            self.packets[next as usize].queue_previous = NONE;
        }
        self.packets[p as usize].queue_next = NONE;
        self.packets[p as usize].queue_previous = NONE;
        let boundary = self.route_at(p).boundary as usize;
        self.boundary_queued[boundary] -= 1;
        self.packets[p as usize].queued = 0;
        Ok(())
    }

    fn one_tick(&mut self) -> Result<(), &'static str> {
        self.parity_tick()
    }

    fn start(&mut self) -> Result<(), &'static str> {
        if self.started || self.failed || self.read_only {
            return Err("start rejected");
        }
        if self.readiness_enabled && self.readiness.iter().any(Option::is_none) {
            return Err("readiness domains are not configured");
        }
        self.semantic_locked = true;
        self.started = true;
        if self.corrected() {
            for p in &mut self.physics {
                p.receiving_integer = p.receiving_out.floor() as u32;
            }
        }
        self.submit_pending();
        Ok(())
    }

    fn advance(&mut self, ticks: u64) -> Result<(), &'static str> {
        if !self.started || self.failed || self.read_only || self.tick.checked_add(ticks).is_none()
        {
            return Err("advance rejected");
        }
        for _ in 0..ticks {
            if let Err(error) = self.one_tick() {
                self.failed = true;
                return Err(error);
            }
        }
        Ok(())
    }

    fn gate(&mut self, link: u32, open: bool) -> Result<(), &'static str> {
        if self.failed || self.read_only || link as usize >= self.links.len() {
            return Err("gate rejected");
        }
        self.open[link as usize] = open;
        Ok(())
    }

    fn cancel(&mut self, p: u32) -> Result<(), &'static str> {
        if self.failed
            || self.read_only
            || p >= self.packet_count
            || self.packets[p as usize].status >= COMPLETED
        {
            return Err("cancellation rejected");
        }
        let link = self.route_at(p).link;
        if self.packets[p as usize].queued != 0 {
            // A rejected queued cancellation must not modify any state.
            self.remove_queue_head(p, link as usize)?;
            self.emit(p, link, self.downstream(p), QUEUE_EXIT);
        }
        self.leave(p, link);
        self.packets[p as usize].status = CANCELLED;
        self.emit(p, link, NONE, CANCEL);
        Ok(())
    }

    fn set_error(&mut self, error: &str) {
        self.error.fill(0);
        let bytes = error.as_bytes();
        let n = bytes.len().min(self.error.len() - 1);
        self.error[..n].copy_from_slice(&bytes[..n]);
    }
}

// The FFI matches the C prototype's read-only snapshot ABI so the identical
// Python adapter and evidence conversion can be reused without source edits.
// Pointers returned by getters remain valid only until mutation or destruction.
unsafe fn input<'a, T>(pointer: *const T, len: u32) -> Option<&'a [T]> {
    if len == 0 {
        Some(&[])
    } else if pointer.is_null() {
        None
    } else {
        Some(unsafe { slice::from_raw_parts(pointer, len as usize) })
    }
}

/// # Safety
/// Non-null arrays must be valid, aligned and readable for their declared lengths.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn np_create(
    links: *const LinkConfig,
    nl: u32,
    demands: *const DemandConfig,
    nd: u32,
    routes: *const RouteStep,
    nr: u32,
    nb: u32,
) -> *mut Engine {
    catch_unwind(|| {
        let Some(links) = (unsafe { input(links, nl) }) else {
            return ptr::null_mut();
        };
        let Some(demands) = (unsafe { input(demands, nd) }) else {
            return ptr::null_mut();
        };
        let Some(routes) = (unsafe { input(routes, nr) }) else {
            return ptr::null_mut();
        };
        Engine::new(links, demands, routes, nb)
            .map_or(ptr::null_mut(), |engine| Box::into_raw(Box::new(engine)))
    })
    .unwrap_or(ptr::null_mut())
}

/// # Safety
/// Pointer must be null or a live uniquely owned handle from `np_create`; destroy once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn np_destroy(engine: *mut Engine) {
    if !engine.is_null() {
        drop(unsafe { Box::from_raw(engine) });
    }
}

unsafe fn mutate(
    engine: *mut Engine,
    action: impl FnOnce(&mut Engine) -> Result<(), &'static str>,
) -> i32 {
    let Some(engine) = (unsafe { engine.as_mut() }) else {
        return -1;
    };
    match catch_unwind(AssertUnwindSafe(|| action(engine))) {
        Ok(Ok(())) => 0,
        Ok(Err(error)) => {
            engine.set_error(error);
            -1
        }
        Err(_) => {
            engine.failed = true;
            engine.set_error("native panic; run failed");
            -1
        }
    }
}

/// # Safety
/// Handle must be live and uniquely accessible for the duration of this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn np_start(e: *mut Engine) -> i32 {
    unsafe { mutate(e, Engine::start) }
}
/// # Safety
/// Handle must be live and uniquely accessible for the duration of this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn np_advance(e: *mut Engine, ticks: u64) -> i32 {
    unsafe { mutate(e, |engine| engine.advance(ticks)) }
}
/// # Safety
/// Handle must be live and uniquely accessible for the duration of this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn np_gate(e: *mut Engine, link: u32, open: i32) -> i32 {
    unsafe { mutate(e, |engine| engine.gate(link, open != 0)) }
}
/// # Safety
/// Handle must be live and uniquely accessible for the duration of this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn np_cancel(e: *mut Engine, p: u32) -> i32 {
    unsafe { mutate(e, |engine| engine.cancel(p)) }
}

macro_rules! getter {
    ($name:ident, $result:ty, $default:expr, $e:ident, $body:expr) => {
        /// # Safety
        /// Handle must be live and readable, with no concurrent mutation. Returned
        /// pointers may only be read before the next mutation or destruction.
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn $name(engine: *const Engine) -> $result {
            match unsafe { engine.as_ref() } {
                Some($e) => $body,
                None => $default,
            }
        }
    };
}
getter!(
    np_error,
    *const c_char,
    c"null engine".as_ptr(),
    e,
    e.error.as_ptr().cast()
);
getter!(np_tick, u64, 0, e, e.tick);
getter!(np_event_count, usize, 0, e, e.events.len());
getter!(
    np_events,
    *const PhysicalEvent,
    ptr::null(),
    e,
    e.events.as_ptr()
);
getter!(np_packet_count, u32, 0, e, e.packet_count);
getter!(
    np_packets,
    *const PacketState,
    ptr::null(),
    e,
    e.packets.as_ptr()
);

macro_rules! indexed_getter {
    ($name:ident, $field:ident) => {
        /// # Safety
        /// Handle must be live and readable, with no concurrent mutation.
        #[unsafe(no_mangle)]
        pub unsafe extern "C" fn $name(engine: *const Engine, index: u32) -> u32 {
            unsafe { engine.as_ref() }
                .and_then(|e| e.$field.get(index as usize).copied())
                .unwrap_or(NONE)
        }
    };
}
indexed_getter!(np_demand_packet, demand_packet);
indexed_getter!(np_link_head, heads);
indexed_getter!(np_occupancy, occupancy);
indexed_getter!(np_queue_head, queue_heads);

/// # Safety
/// Handle must be live and uniquely accessible.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_configure_link(
    e: *mut Engine,
    link: u32,
    backward_lag: u32,
    sending: f64,
    receiving: f64,
    initial: f64,
) -> i32 {
    unsafe {
        mutate(e, |e| {
            e.configure_physics(link, backward_lag, sending, receiving, initial)
        })
    }
}
/// # Safety
/// Handle must be live and unique; arrays must be valid for their declared lengths.
#[allow(clippy::too_many_arguments)]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_add_node(
    e: *mut Engine,
    incoming: *const u32,
    ni: u32,
    outgoing: *const u32,
    no: u32,
    movements: *const MovementConfig,
    nm: u32,
    conflict: *const u32,
    nc: u32,
    lanes: *const u32,
    nl: u32,
    partial: i32,
) -> i32 {
    unsafe {
        mutate(e, |e| {
            let a = input(incoming, ni).ok_or("invalid incoming array")?;
            let b = input(outgoing, no).ok_or("invalid outgoing array")?;
            let c = input(movements, nm).ok_or("invalid movement array")?;
            let d = input(conflict, nc).ok_or("invalid resource array")?;
            let f = input(lanes, nl).ok_or("invalid lane array")?;
            if !matches!(partial, 0 | 1) {
                return Err("invalid FIFO mode");
            }
            e.add_node(a, b, c, d, f, partial != 0)
        })
    }
}
/// # Safety
/// Handle must be live and uniquely accessible.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_movement(e: *mut Engine, m: u32, open: i32) -> i32 {
    unsafe { mutate(e, |e| e.movement_open(m, open != 0)) }
}
/// # Safety
/// Handle must be live and uniquely accessible.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_signal(e: *mut Engine, s: u32, open: i32) -> i32 {
    unsafe { mutate(e, |e| e.signal_open(s, open != 0)) }
}
/// # Safety
/// Handle must be live and uniquely accessible.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_capacity(
    e: *mut Engine,
    n: u32,
    kind: u32,
    index: u32,
    capacity: u32,
) -> i32 {
    unsafe { mutate(e, |e| e.resource_capacity(n, kind, index, capacity)) }
}
/// # Safety
/// Handle must be live/readable; output must be valid for one aligned PhysicsState.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_link_state(e: *const Engine, link: u32, out: *mut PhysicsState) -> i32 {
    let Some(e) = (unsafe { e.as_ref() }) else {
        return -1;
    };
    if e.read_only || out.is_null() || link as usize >= e.links.len() {
        return -1;
    }
    unsafe {
        out.write(e.physics_state(link as usize));
    }
    0
}
/// # Safety
/// Handle must be live/readable with no concurrent mutation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_count_at(e: *const Engine, link: u32, kind: u32, tick: i64) -> u64 {
    let Some(e) = (unsafe { e.as_ref() }) else {
        return u64::MAX;
    };
    if link as usize >= e.links.len() || kind > 1 {
        return u64::MAX;
    }
    if tick < 0 {
        return 0;
    }
    let p = &e.physics[link as usize];
    if kind == 0 {
        p.entries.at(tick as u64)
    } else {
        p.exits.at(tick as u64)
    }
}
/// # Safety
/// Handle must be live/readable with no concurrent mutation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_deficit(e: *const Engine, movement: u32) -> f64 {
    unsafe { e.as_ref() }
        .and_then(|e| e.deficit(movement))
        .unwrap_or(f64::NAN)
}
getter!(pp_trace_count, usize, 0, e, e.traces.len());
getter!(
    pp_traces,
    *const TraceRecord,
    ptr::null(),
    e,
    e.traces.as_ptr()
);
/// # Safety
/// Source handle must be live and unique. Events must be aligned and readable for
/// the declared length and must not alias writable memory of the source engine.
/// Returned snapshot is separately owned and must be destroyed with np_destroy.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_reconstruct(
    e: *mut Engine,
    events: *const PhysicalEvent,
    len: u32,
    tick: u64,
) -> *mut Engine {
    let Some(e) = (unsafe { e.as_mut() }) else {
        return ptr::null_mut();
    };
    let Some(events) = (unsafe { input(events, len) }) else {
        e.set_error("invalid event array");
        return ptr::null_mut();
    };
    match catch_unwind(AssertUnwindSafe(|| e.reconstruct(events, tick))) {
        Ok(Ok(snapshot)) => Box::into_raw(Box::new(snapshot)),
        Ok(Err(error)) => {
            e.set_error(error);
            ptr::null_mut()
        }
        Err(_) => {
            e.set_error("reconstruction panic");
            ptr::null_mut()
        }
    }
}

#[cfg(test)]
mod semantic_tests;
#[cfg(test)]
mod tests;

/// # Safety
/// Live unique handle; route must be readable for n elements and output must be
/// writable for one u32. Neither may alias the engine's writable memory.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_submit_demand(
    e: *mut Engine,
    departure: u64,
    route: *const u32,
    n: u32,
    out: *mut u32,
) -> i32 {
    if out.is_null() {
        return -1;
    }
    unsafe {
        mutate(e, |e| {
            let links = input(route, n).ok_or("invalid runtime route array")?;
            let id = e.submit_demand(departure, links)?;
            out.write(id);
            Ok(())
        })
    }
}
/// # Safety
/// Live unique handle; mode is zero for base parity, one for gate-aware V2 or two for readiness V3.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_service_mode(e: *mut Engine, mode: u32) -> i32 {
    unsafe {
        mutate(e, |e| {
            if e.started || e.read_only || mode > 2 {
                return Err("invalid service mode");
            }
            e.gate_aware_service = mode > 0;
            e.readiness_enabled = mode == 2;
            Ok(())
        })
    }
}
getter!(
    pp_service_record_count,
    usize,
    0,
    e,
    e.service_records.len()
);
getter!(
    pp_service_records,
    *const service::ServiceRecord,
    ptr::null(),
    e,
    e.service_records.as_ptr()
);
getter!(
    pp_service_member_count,
    usize,
    0,
    e,
    e.service_members.len()
);
getter!(
    pp_service_members,
    *const service::ServiceMember,
    ptr::null(),
    e,
    e.service_members.as_ptr()
);
/// # Safety
/// Same ownership rules as pp_reconstruct. known is an explicit submission
/// metadata prefix, including declarations that have not emitted physical events.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_reconstruct_prefix(
    e: *mut Engine,
    events: *const PhysicalEvent,
    len: u32,
    tick: u64,
    known: u32,
) -> *mut Engine {
    let Some(e) = (unsafe { e.as_mut() }) else {
        return ptr::null_mut();
    };
    let Some(events) = (unsafe { input(events, len) }) else {
        e.set_error("invalid event array");
        return ptr::null_mut();
    };
    match catch_unwind(AssertUnwindSafe(|| {
        e.reconstruct_prefix(events, tick, known as usize)
    })) {
        Ok(Ok(snapshot)) => Box::into_raw(Box::new(snapshot)),
        Ok(Err(error)) => {
            e.set_error(error);
            ptr::null_mut()
        }
        Err(_) => {
            e.set_error("reconstruction panic");
            ptr::null_mut()
        }
    }
}

/// # Safety
/// Live unique handle. Parameters are finite and validated before mutation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_readiness_configure(
    e: *mut Engine,
    link: u32,
    dt: f64,
    tg: f64,
    tr: f64,
    initial: f64,
    controlled: u32,
) -> i32 {
    unsafe {
        mutate(e, |e| {
            if controlled > 1 {
                return Err("invalid controlled readiness flag");
            }
            e.configure_readiness(link, dt, tg, tr, initial, controlled == 1)
        })
    }
}
/// # Safety
/// Live unique handle. Mode is 0 forensic, 1 compact or 2 summary.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_readiness_recording(e: *mut Engine, mode: u32, checkpoint: u64) -> i32 {
    unsafe {
        mutate(e, |e| {
            if e.started || e.read_only || mode > 2 || checkpoint == 0 {
                return Err("invalid readiness recording policy");
            }
            e.readiness_recording_mode = mode;
            e.readiness_checkpoint = checkpoint;
            Ok(())
        })
    }
}
/// # Safety
/// Handle is live/readable without concurrent mutation; output is aligned/writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_readiness_state(
    e: *const Engine,
    link: u32,
    out: *mut readiness::ReadinessState,
) -> i32 {
    let Some(e) = (unsafe { e.as_ref() }) else {
        return -1;
    };
    if e.read_only || out.is_null() {
        return -1;
    }
    let Some(value) = e.readiness_state(link as usize) else {
        return -1;
    };
    unsafe { out.write(value) };
    0
}
/// # Safety
/// Handle is live/readable without concurrent mutation; output is aligned/writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_readiness_aggregate(
    e: *const Engine,
    link: u32,
    out: *mut readiness::ReadinessAggregate,
) -> i32 {
    let Some(e) = (unsafe { e.as_ref() }) else {
        return -1;
    };
    if e.read_only || out.is_null() {
        return -1;
    }
    let Some(value) = e.readiness_aggregate(link as usize) else {
        return -1;
    };
    unsafe { out.write(value) };
    0
}
/// # Safety
/// Live readable handle; returned slice pointer expires on mutation or destruction.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_readiness_restarts(e: *const Engine, link: u32) -> *const f64 {
    unsafe { e.as_ref() }
        .and_then(|e| e.readiness_restarts(link as usize))
        .map_or(ptr::null(), |s| s.as_ptr())
}
/// # Safety
/// Live readable handle with no concurrent mutation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_readiness_restart_count(e: *const Engine, link: u32) -> usize {
    unsafe { e.as_ref() }
        .and_then(|e| e.readiness_restarts(link as usize))
        .map_or(0, |s| s.len())
}
/// # Safety
/// Live readable handle with no concurrent mutation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_service_retained(e: *const Engine, index: u32) -> i32 {
    unsafe { e.as_ref() }
        .and_then(|e| e.service_retained.get(index as usize))
        .map_or(-1, |v| i32::from(*v))
}
getter!(
    pp_readiness_record_count,
    usize,
    0,
    e,
    e.readiness_records.len()
);
getter!(
    pp_readiness_records,
    *const readiness::ReadinessRecord,
    ptr::null(),
    e,
    e.readiness_records.as_ptr()
);
getter!(pp_logical_record_count, u64, 0, e, e.logical_record_count);
getter!(pp_retained_record_count, u64, 0, e, e.retained_record_count);
