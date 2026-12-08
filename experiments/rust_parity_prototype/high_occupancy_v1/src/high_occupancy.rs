// SPDX-License-Identifier: MPL-2.0
//! Experiment-only load controller, timing, observations and portable archive.
//! No physical implementation is replaced: all admissions and ticks call Engine.
use super::*;
use std::ffi::CStr;
use std::io::{BufWriter, Write};
use std::time::Instant;

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Row {
    pub tick: u64,
    pub active_before_refill: u64,
    pub active: u64,
    pub admitted: u64,
    pub completed: u64,
    pub pending: u64,
    pub queued: u64,
    pub transfers: u64,
    pub exits: u64,
    pub origins: u64,
    pub events: u64,
    pub occupied_links: u64,
    pub transfer_links: u64,
    pub transfer_nodes: u64,
    pub sending_domains: u64,
    pub candidates: u64,
    pub trace_records: u64,
    pub step_ns: u64,
    pub refill_ns: u64,
    pub observer_ns: u64,
}

pub struct Context {
    engine: Box<Engine>,
    routes: Vec<Vec<u32>>,
    order: Vec<u32>,
    limits: Vec<u32>,
    target: u64,
    cursor: usize,
    completed: u64,
    queued: u64,
    rows: Vec<Row>,
    link_stamp: Vec<u64>,
    node_stamp: Vec<u64>,
    marked: bool,
    start_row: usize,
    cohort: Vec<bool>,
    exited: Vec<bool>,
    transferred: Vec<bool>,
    error: [u8; 160],
}

impl Context {
    fn step(&mut self) -> Result<(), &'static str> {
        let first = self.engine.events.len();
        let instant = Instant::now();
        self.engine.advance(1)?;
        let step_ns = instant.elapsed().as_nanos() as u64;
        let observer = Instant::now();
        let mut row = Row {
            tick: self.engine.tick,
            step_ns,
            ..Row::default()
        };
        for i in first..self.engine.events.len() {
            let v = self.engine.events[i];
            match v.kind {
                COMPLETE => self.completed += 1,
                QUEUE_ENTRY => self.queued += 1,
                QUEUE_EXIT => {
                    self.queued = self
                        .queued
                        .checked_sub(1)
                        .ok_or("observer queue underflow")?
                }
                LINK_EXIT => {
                    row.exits += 1;
                    let transfer = self
                        .engine
                        .events
                        .get(i + 1)
                        .is_some_and(|next| next.packet == v.packet && next.kind == LINK_ENTRY);
                    if self.marked {
                        self.exited[v.packet as usize] = true;
                    }
                    if transfer {
                        row.transfers += 1;
                        if self.marked {
                            self.transferred[v.packet as usize] = true;
                        }
                        let link = v.link as usize;
                        if self.link_stamp[link] != row.tick {
                            self.link_stamp[link] = row.tick;
                            row.transfer_links += 1;
                        }
                        let node = self.engine.node_by_upstream[link];
                        if node != NONE && self.node_stamp[node as usize] != row.tick {
                            self.node_stamp[node as usize] = row.tick;
                            row.transfer_nodes += 1;
                        }
                    }
                }
                CANCEL => return Err("cancellation is outside this load protocol"),
                _ => (),
            }
        }
        row.active_before_refill = self.engine.packet_count as u64 - self.completed;
        row.observer_ns = observer.elapsed().as_nanos() as u64;
        let refill = Instant::now();
        let mut active = row.active_before_refill;
        // This is an origin release policy, not an admission bypass. Avoiding a
        // giant external backlog keeps origin priority from starving transfers.
        for _ in 0..self.order.len() {
            if active >= self.target {
                break;
            }
            let source = self.order[self.cursor] as usize;
            self.cursor = (self.cursor + 1) % self.order.len();
            if self.engine.occupancy[source] >= self.limits[source] {
                continue;
            }
            let slots = self.engine.receiving_slots(source);
            for _ in 0..slots {
                if active >= self.target || self.engine.occupancy[source] >= self.limits[source] {
                    break;
                }
                let demand = self.engine.submit_demand(row.tick, &self.routes[source])?;
                if self.engine.demand_packet[demand as usize] == NONE {
                    return Err("a supposedly feasible release became pending");
                }
                active += 1;
                row.origins += 1;
            }
        }
        row.refill_ns = refill.elapsed().as_nanos() as u64;
        let observer = Instant::now();
        if !self.engine.pending.is_empty()
            || self.engine.packet_count as usize != self.engine.demands.len()
        {
            return Err(
                "release protocol requires immediate physical admission, not pending classification",
            );
        }
        if self.marked {
            self.exited.resize(self.engine.packet_count as usize, false);
            self.transferred
                .resize(self.engine.packet_count as usize, false);
        }
        row.active = active;
        row.admitted = self.engine.packet_count as u64;
        row.completed = self.completed;
        row.pending = self.engine.pending.len() as u64;
        row.queued = self.queued;
        row.events = (self.engine.events.len() - first) as u64;
        row.occupied_links = self.engine.occupancy.iter().filter(|n| **n > 0).count() as u64;
        row.sending_domains = self.engine.city.as_ref().unwrap().prepared_sending;
        row.candidates = self.engine.candidates.len() as u64;
        row.trace_records = self.engine.traces.len() as u64;
        row.observer_ns += observer.elapsed().as_nanos() as u64;
        self.rows.push(row);
        Ok(())
    }
}

/// # Safety
/// Live uniquely owned started empty corrected-city engine and readable arrays.
/// Ownership transfers only on success; the context then owns the engine.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_create(
    e: *mut Engine,
    offsets: *const u32,
    routes: *const u32,
    nr: u32,
    order: *const u32,
    target: u64,
) -> *mut Context {
    let Some(engine) = (unsafe { e.as_ref() }) else {
        return ptr::null_mut();
    };
    let nl = engine.links.len();
    let Some(offsets) = (unsafe { input(offsets, (nl + 1) as u32) }) else {
        return ptr::null_mut();
    };
    let Some(routes) = (unsafe { input(routes, nr) }) else {
        return ptr::null_mut();
    };
    let Some(order) = (unsafe { input(order, nl as u32) }) else {
        return ptr::null_mut();
    };
    let mut sorted = order.to_vec();
    sorted.sort_unstable();
    let storage: u64 = engine.links.iter().map(|l| l.storage as u64).sum();
    if !engine.started
        || engine.tick != 0
        || !engine.corrected()
        || engine.city.is_none()
        || !engine.demands.is_empty()
        || target == 0
        || target > storage
        || offsets[0] != 0
        || offsets[nl] as usize != routes.len()
        || sorted.iter().enumerate().any(|(i, v)| i != *v as usize)
        || routes.iter().any(|l| *l as usize >= nl)
        || offsets.windows(2).enumerate().any(|(i, p)| {
            p[0] >= p[1] || p[1] as usize > routes.len() || routes[p[0] as usize] as usize != i
        })
    {
        return ptr::null_mut();
    }
    let paths = offsets
        .windows(2)
        .map(|p| routes[p[0] as usize..p[1] as usize].to_vec())
        .collect();
    let limits = engine
        .links
        .iter()
        .map(|l| {
            (((target as u128 * l.storage as u128).div_ceil(storage as u128) + 1) as u32)
                .min(l.storage)
        })
        .collect();
    let nn = engine.nodes.len();
    Box::into_raw(Box::new(Context {
        engine: unsafe { Box::from_raw(e) },
        routes: paths,
        order: order.to_vec(),
        limits,
        target,
        cursor: 0,
        completed: 0,
        queued: 0,
        rows: Vec::new(),
        link_stamp: vec![0; nl],
        node_stamp: vec![0; nn],
        marked: false,
        start_row: 0,
        cohort: Vec::new(),
        exited: Vec::new(),
        transferred: Vec::new(),
        error: [0; 160],
    }))
}

fn operate(c: *mut Context, f: impl FnOnce(&mut Context) -> Result<(), &'static str>) -> i32 {
    let Some(c) = (unsafe { c.as_mut() }) else {
        return -1;
    };
    let result = catch_unwind(AssertUnwindSafe(|| f(c)));
    match result {
        Ok(Ok(())) => 0,
        other => {
            let error = match other {
                Ok(Err(v)) => v,
                _ => "benchmark harness panic",
            };
            c.error.fill(0);
            let n = error.len().min(159);
            c.error[..n].copy_from_slice(&error.as_bytes()[..n]);
            -1
        }
    }
}

/// # Safety
/// Unique live context, no concurrent calls.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_step(c: *mut Context, ticks: u32) -> i32 {
    operate(c, |c| {
        for _ in 0..ticks {
            c.step()?;
        }
        Ok(())
    })
}
/// # Safety
/// Unique live context; mark once before the measurement window.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_mark(c: *mut Context) -> i32 {
    operate(c, |c| {
        if c.marked {
            return Err("measurement already marked");
        }
        c.start_row = c.rows.len();
        c.marked = true;
        c.cohort = c.engine.packets[..c.engine.packet_count as usize]
            .iter()
            .map(|p| p.status < COMPLETED)
            .collect();
        c.exited = vec![false; c.cohort.len()];
        c.transferred = vec![false; c.cohort.len()];
        Ok(())
    })
}
/// # Safety
/// Live context and writable output array of 18 u64 values.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_info(c: *const Context, out: *mut u64) -> i32 {
    let Some(c) = (unsafe { c.as_ref() }) else {
        return -1;
    };
    if out.is_null() {
        return -1;
    }
    let e = &c.engine;
    let cohort_exited = c
        .cohort
        .iter()
        .zip(&c.exited)
        .filter(|(a, b)| **a && **b)
        .count();
    let cohort_transferred = c
        .cohort
        .iter()
        .zip(&c.transferred)
        .filter(|(a, b)| **a && **b)
        .count();
    let values = [
        e.tick,
        e.packet_count as u64 - c.completed,
        e.packet_count as u64,
        c.completed,
        e.pending.len() as u64,
        c.queued,
        e.events.len() as u64,
        c.rows.len() as u64,
        c.start_row as u64,
        c.cohort.iter().filter(|v| **v).count() as u64,
        cohort_exited as u64,
        cohort_transferred as u64,
        c.exited.iter().filter(|v| **v).count() as u64,
        c.transferred.iter().filter(|v| **v).count() as u64,
        (e.events.capacity() * std::mem::size_of::<PhysicalEvent>()) as u64,
        (e.packets.capacity() * std::mem::size_of::<PacketState>()) as u64,
        (e.traces.capacity() * std::mem::size_of::<TraceRecord>()) as u64,
        e.routes.len() as u64,
    ];
    unsafe { ptr::copy_nonoverlapping(values.as_ptr(), out, 18) };
    0
}
/// # Safety
/// Live context, readable pointer valid until destruction/next mutating call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_error(c: *const Context) -> *const c_char {
    unsafe { c.as_ref() }.map_or(ptr::null(), |c| c.error.as_ptr().cast())
}
/// # Safety
/// Unique live context, destroy exactly once. Destroys its owned engine too.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_destroy(c: *mut Context) {
    if !c.is_null() {
        drop(unsafe { Box::from_raw(c) });
    }
}

fn writer(path: &std::path::Path, name: &str) -> Result<BufWriter<std::fs::File>, &'static str> {
    std::fs::File::create(path.join(name))
        .map(BufWriter::new)
        .map_err(|_| "archive creation failed")
}
fn write_u32(w: &mut impl Write, v: u32) -> Result<(), &'static str> {
    w.write_all(&v.to_le_bytes())
        .map_err(|_| "archive write failed")
}
fn write_u64(w: &mut impl Write, v: u64) -> Result<(), &'static str> {
    w.write_all(&v.to_le_bytes())
        .map_err(|_| "archive write failed")
}
fn write_f64(w: &mut impl Write, v: f64) -> Result<(), &'static str> {
    w.write_all(&v.to_le_bytes())
        .map_err(|_| "archive write failed")
}
fn flush(w: &mut impl Write) -> Result<(), &'static str> {
    w.flush().map_err(|_| "archive flush failed")
}

fn memberships(e: &Engine, path: &std::path::Path, queue: bool) -> Result<(), &'static str> {
    let mut w = writer(path, if queue { "queues.bin" } else { "members.bin" })?;
    let heads = if queue { &e.queue_heads } else { &e.heads };
    let mut ids = Vec::new();
    write_u64(&mut w, 0)?;
    for head in heads {
        let mut p = *head;
        while p != NONE {
            ids.push(p);
            if ids.len() > e.packet_count as usize {
                return Err("invalid membership traversal");
            }
            let state = &e.packets[p as usize];
            p = if queue { state.queue_next } else { state.next };
        }
        write_u64(&mut w, ids.len() as u64)?;
    }
    for p in ids {
        write_u32(&mut w, p)?;
    }
    flush(&mut w)
}

/// # Safety
/// Unique live context, valid NUL-terminated UTF-8 directory name.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_export(c: *mut Context, path: *const c_char) -> i32 {
    if path.is_null() {
        return -1;
    }
    let Ok(path) = (unsafe { CStr::from_ptr(path) }).to_str() else {
        return -1;
    };
    operate(c, |c| {
        let path = std::path::Path::new(path);
        let e = &c.engine;
        let mut w = writer(path, "events.bin")?;
        for v in &e.events {
            write_u64(&mut w, v.sequence)?;
            write_u64(&mut w, v.tick)?;
            for x in [v.packet, v.link, v.downstream, v.kind] {
                write_u32(&mut w, x)?;
            }
        }
        flush(&mut w)?;
        let mut w = writer(path, "demands.bin")?;
        for d in &e.demands {
            write_u64(&mut w, d.departure)?;
            write_u32(&mut w, e.routes[d.offset as usize].link)?;
            write_u32(&mut w, 0)?;
        }
        flush(&mut w)?;
        let mut w = writer(path, "packets.bin")?;
        for p in &e.packets[..e.packet_count as usize] {
            for v in [p.demand, p.position, p.status, p.queued] {
                write_u32(&mut w, v)?;
            }
            write_u64(&mut w, p.entry_tick)?;
            write_u64(&mut w, p.entry_sequence)?;
        }
        flush(&mut w)?;
        memberships(e, path, false)?;
        memberships(e, path, true)?;
        let mut w = writer(path, "pending.bin")?;
        for p in &e.pending {
            write_u32(&mut w, *p)?;
        }
        flush(&mut w)?;
        let mut w = writer(path, "physics.bin")?;
        for i in 0..e.links.len() {
            let p = e.physics_state(i);
            for v in [p.sending_in, p.sending_out, p.receiving_in, p.receiving_out] {
                write_f64(&mut w, v)?;
            }
            write_u64(&mut w, p.entries)?;
            write_u64(&mut w, p.exits)?;
            write_u64(&mut w, p.raw_vacancy as u64)?;
            for v in [
                p.sending_integer,
                p.receiving_integer,
                p.receiving_slots,
                p.backward_lag,
            ] {
                write_u32(&mut w, v)?;
            }
        }
        flush(&mut w)?;
        let mut w = writer(path, "ticks.bin")?;
        for r in &c.rows {
            for v in [
                r.tick,
                r.active_before_refill,
                r.active,
                r.admitted,
                r.completed,
                r.pending,
                r.queued,
                r.transfers,
                r.exits,
                r.origins,
                r.events,
                r.occupied_links,
                r.transfer_links,
                r.transfer_nodes,
                r.sending_domains,
                r.candidates,
                r.trace_records,
                r.step_ns,
                r.refill_ns,
                r.observer_ns,
            ] {
                write_u64(&mut w, v)?;
            }
        }
        flush(&mut w)
    })
}

/// # Safety
/// Unique live context; read-only reconstruction must match complete physical state.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ho_reconstruct(c: *mut Context) -> i32 {
    operate(c, |c| {
        let e = &c.engine;
        let r = e.reconstruct(&e.events, e.tick)?;
        if e.packet_count != r.packet_count
            || e.heads != r.heads
            || e.tails != r.tails
            || e.occupancy != r.occupancy
            || e.queue_heads != r.queue_heads
            || e.queue_tails != r.queue_tails
            || e.pending != r.pending
            || e.demand_packet != r.demand_packet
        {
            return Err("native reconstruction membership mismatch");
        }
        for (a, b) in e.packets[..e.packet_count as usize].iter().zip(&r.packets) {
            if (
                a.demand,
                a.position,
                a.status,
                a.queued,
                a.entry_tick,
                a.entry_sequence,
                a.previous,
                a.next,
                a.queue_previous,
                a.queue_next,
            ) != (
                b.demand,
                b.position,
                b.status,
                b.queued,
                b.entry_tick,
                b.entry_sequence,
                b.previous,
                b.next,
                b.queue_previous,
                b.queue_next,
            ) {
                return Err("native reconstruction packet mismatch");
            }
        }
        Ok(())
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn controller_owns_engine_refuses_bad_metadata_and_reconstructs_replacements() {
        use crate::pipeline::{NodeInit, PhysicsInit, xp_create_city};
        for iteration in 0..3 {
            let links = [LinkConfig {
                lag: 2,
                sending: 1,
                receiving: 1,
                storage: 8,
            }; 2];
            let physics = [PhysicsInit {
                lag: 4,
                sending: 0.5,
                receiving: 0.5,
                initial: 0.5,
            }; 2];
            let indices = [0, 1, 1, 0];
            let nodes = [
                NodeInit {
                    incoming: 0,
                    ni: 1,
                    outgoing: 1,
                    no: 1,
                    movement: 0,
                    nm: 1,
                },
                NodeInit {
                    incoming: 2,
                    ni: 1,
                    outgoing: 3,
                    no: 1,
                    movement: 1,
                    nm: 1,
                },
            ];
            let movements = [
                MovementConfig {
                    upstream: 0,
                    downstream: 1,
                    boundary: NONE,
                    priority: 1,
                    signal: NONE,
                    reserved: 0,
                    conflict_mask: 0,
                    lane_mask: 0,
                },
                MovementConfig {
                    upstream: 1,
                    downstream: 0,
                    boundary: NONE,
                    priority: 1,
                    signal: NONE,
                    reserved: 0,
                    conflict_mask: 0,
                    lane_mask: 0,
                },
            ];
            let offsets = [0, 4, 8];
            let routes = [0, 1, 0, 1, 1, 0, 1, 0];
            unsafe {
                let e = xp_create_city(
                    links.as_ptr(),
                    physics.as_ptr(),
                    2,
                    nodes.as_ptr(),
                    2,
                    indices.as_ptr(),
                    4,
                    movements.as_ptr(),
                    2,
                    1,
                );
                assert!(!e.is_null());
                assert_eq!(np_start(e), 0);
                assert!(
                    ho_create(e, offsets.as_ptr(), routes.as_ptr(), 8, [0, 0].as_ptr(), 4)
                        .is_null()
                );
                let c = ho_create(e, offsets.as_ptr(), routes.as_ptr(), 8, [0, 1].as_ptr(), 4);
                assert!(!c.is_null());
                assert_eq!(ho_step(c, 20), 0);
                assert_eq!(ho_mark(c), 0);
                assert_eq!(ho_step(c, 40), 0);
                let mut details = [0; 18];
                assert_eq!(ho_info(c, details.as_mut_ptr()), 0);
                assert_eq!(details[1], 4);
                assert_eq!(details[4], 0);
                assert!(details[3] > 0);
                assert!(details[10] > 0);
                assert_eq!(ho_reconstruct(c), 0);
                let path = std::env::temp_dir()
                    .join(format!("uc-ho-owned-{}-{iteration}", std::process::id()));
                std::fs::create_dir(&path).unwrap();
                let cpath = std::ffi::CString::new(path.to_str().unwrap()).unwrap();
                assert_eq!(ho_export(c, cpath.as_ptr()), 0);
                assert_eq!(
                    std::fs::metadata(path.join("events.bin")).unwrap().len(),
                    details[6] * 32
                );
                assert_eq!(
                    std::fs::metadata(path.join("ticks.bin")).unwrap().len(),
                    60 * 20 * 8
                );
                ho_destroy(c);
                std::fs::remove_dir_all(path).unwrap();
            }
        }
    }
}
