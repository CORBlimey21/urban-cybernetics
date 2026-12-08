// SPDX-License-Identifier: MPL-2.0
//! Experimental preparation/execution I/O; inherited physical algorithms unchanged.
use super::*;
use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::ffi::CStr;
use std::io::{BufWriter, Write};
use std::os::raw::c_char;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Edge {
    pub tail: u32,
    pub head: u32,
    pub link: u32,
    pub weight: f64,
}
#[derive(PartialEq)]
struct Search {
    cost: f64,
    path: Vec<u32>,
    node: u32,
}
impl Eq for Search {}
impl Ord for Search {
    fn cmp(&self, b: &Self) -> Ordering {
        b.cost
            .total_cmp(&self.cost)
            .then_with(|| b.path.cmp(&self.path))
            .then_with(|| b.node.cmp(&self.node))
    }
}
impl PartialOrd for Search {
    fn partial_cmp(&self, b: &Self) -> Option<Ordering> {
        Some(self.cmp(b))
    }
}
pub struct RoutingGraph {
    adjacency: Vec<Vec<Edge>>,
    path: Vec<u32>,
}
impl RoutingGraph {
    fn route(&mut self, origin: u32, destination: u32) -> bool {
        self.path.clear();
        if origin as usize >= self.adjacency.len() || destination as usize >= self.adjacency.len() {
            return false;
        }
        let mut best: Vec<Option<(f64, Vec<u32>)>> = vec![None; self.adjacency.len()];
        let mut queue = BinaryHeap::new();
        best[origin as usize] = Some((0., Vec::new()));
        queue.push(Search {
            cost: 0.,
            path: Vec::new(),
            node: origin,
        });
        while let Some(item) = queue.pop() {
            if best[item.node as usize]
                .as_ref()
                .is_none_or(|(cost, path)| *cost != item.cost || *path != item.path)
            {
                continue;
            }
            if item.node == destination {
                self.path = item.path;
                return true;
            }
            for edge in &self.adjacency[item.node as usize] {
                let cost = item.cost + edge.weight;
                if !cost.is_finite() {
                    return false;
                }
                let mut path = item.path.clone();
                path.push(edge.link);
                if best[edge.head as usize]
                    .as_ref()
                    .is_none_or(|(old, p)| cost < *old || cost == *old && path < *p)
                {
                    best[edge.head as usize] = Some((cost, path.clone()));
                    queue.push(Search {
                        cost,
                        path,
                        node: edge.head,
                    });
                }
            }
        }
        false
    }
}

/// # Safety
/// Readable aligned edge array; node and link ranks must follow canonical lexical order.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_graph_create(
    nodes: u32,
    edges: *const Edge,
    len: u32,
) -> *mut RoutingGraph {
    let Some(edges) = (unsafe { input(edges, len) }) else {
        return ptr::null_mut();
    };
    if nodes == 0
        || edges
            .iter()
            .any(|e| e.tail >= nodes || e.head >= nodes || !e.weight.is_finite() || e.weight <= 0.)
    {
        return ptr::null_mut();
    }
    let mut adjacency = vec![Vec::new(); nodes as usize];
    for e in edges {
        adjacency[e.tail as usize].push(*e);
    }
    for a in &mut adjacency {
        a.sort_by(|a, b| {
            a.weight
                .total_cmp(&b.weight)
                .then(a.link.cmp(&b.link))
                .then(a.head.cmp(&b.head))
        });
    }
    Box::into_raw(Box::new(RoutingGraph {
        adjacency,
        path: Vec::new(),
    }))
}
/// # Safety
/// Live unique routing handle; output pointers readable until its next query/destruction.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_route(g: *mut RoutingGraph, origin: u32, destination: u32) -> i32 {
    unsafe { g.as_mut() }.map_or(-1, |g| if g.route(origin, destination) { 0 } else { -1 })
}
/// # Safety
/// Live readable handle, no concurrent query.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_route_len(g: *const RoutingGraph) -> usize {
    unsafe { g.as_ref() }.map_or(0, |g| g.path.len())
}
/// # Safety
/// Live readable handle; borrowed pointer invalidated by query/destruction.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_route_data(g: *const RoutingGraph) -> *const u32 {
    unsafe { g.as_ref() }.map_or(ptr::null(), |g| g.path.as_ptr())
}
/// # Safety
/// Live uniquely owned handle, destroyed exactly once.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_graph_destroy(g: *mut RoutingGraph) {
    if !g.is_null() {
        drop(unsafe { Box::from_raw(g) });
    }
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct ProgramDeclaration {
    pub offset: u32,
    pub length: u32,
    pub quantity: u64,
}
#[repr(C)]
#[derive(Default)]
pub struct Progress {
    pub submitted: u64,
    pub tick: u64,
}

/// # Safety
/// Unique live started empty engine; nonaliasing readable input arrays and writable progress.
/// Program metadata is declarative; each demand enters the physical engine only at its due tick.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_run_program(
    e: *mut Engine,
    decl: *const ProgramDeclaration,
    nd: u32,
    routes: *const u32,
    nr: u32,
    start: u64,
    end: u64,
    horizon: u64,
    out: *mut Progress,
) -> i32 {
    if out.is_null() {
        return -1;
    }
    unsafe {
        mutate(e, |e| {
            let decl = input(decl, nd).ok_or("invalid program declarations")?;
            let routes = input(routes, nr).ok_or("invalid program routes")?;
            if !e.started
                || e.tick != 0
                || !e.demands.is_empty()
                || end < start
                || horizon == 0
                || decl.is_empty()
                || decl.iter().any(|d| {
                    d.quantity == 0
                        || d.length == 0
                        || d.offset as u64 + d.length as u64 > routes.len() as u64
                })
                || routes.iter().any(|l| *l as usize >= e.links.len())
            {
                return Err("unsupported or invalid scheduled program");
            }
            let total = decl
                .iter()
                .try_fold(0_u64, |a, d| a.checked_add(d.quantity))
                .ok_or("program quantity overflow")?;
            if total >= u32::MAX as u64 {
                return Err("program identity range exceeded");
            }
            let mut cursor = 0_u64;
            let mut di = 0;
            let mut endpoint = decl[0].quantity;
            while e.tick < horizon {
                while cursor < total {
                    let departure = if total == 1 {
                        start
                    } else {
                        start
                            + ((cursor as u128 * (end - start) as u128) / (total - 1) as u128)
                                as u64
                    };
                    if departure > e.tick {
                        break;
                    }
                    while cursor >= endpoint {
                        di += 1;
                        endpoint += decl[di].quantity;
                    }
                    let d = decl[di];
                    e.submit_demand(
                        departure,
                        &routes[d.offset as usize..(d.offset + d.length) as usize],
                    )?;
                    cursor += 1;
                    out.write(Progress {
                        submitted: cursor,
                        tick: e.tick,
                    });
                }
                let result = e.advance(1);
                out.write(Progress {
                    submitted: cursor,
                    tick: e.tick,
                });
                result?;
            }
            Ok(())
        })
    }
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct PhysicsInit {
    pub lag: u32,
    pub sending: f64,
    pub receiving: f64,
    pub initial: f64,
}
#[repr(C)]
#[derive(Clone, Copy)]
pub struct NodeInit {
    pub incoming: u32,
    pub ni: u32,
    pub outgoing: u32,
    pub no: u32,
    pub movement: u32,
    pub nm: u32,
}
/// # Safety
/// All arrays readable/aligned and mutually nonaliasing with the returned owned handle.
/// This bounded fast plan accepts ordinary strict, unsignalised, equal-priority Cork junctions.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_create_city(
    links: *const LinkConfig,
    physics: *const PhysicsInit,
    nl: u32,
    nodes: *const NodeInit,
    nn: u32,
    indices: *const u32,
    ni: u32,
    movements: *const MovementConfig,
    nm: u32,
    profile: u32,
) -> *mut Engine {
    let make = || -> Option<Engine> {
        unsafe {
            let links = input(links, nl)?;
            let physics = input(physics, nl)?;
            let nodes = input(nodes, nn)?;
            let indices = input(indices, ni)?;
            let movements = input(movements, nm)?;
            if movements.iter().any(|m| {
                m.priority != 1
                    || m.signal != NONE
                    || m.conflict_mask != 0
                    || m.lane_mask != 0
                    || m.boundary != NONE
            }) {
                return None;
            }
            let mut e = Engine::new(links, &[], &[], 0)?;
            for (i, p) in physics.iter().enumerate() {
                e.configure_physics(i as u32, p.lag, p.sending, p.receiving, p.initial)
                    .ok()?;
            }
            for n in nodes {
                let incoming =
                    indices.get(n.incoming as usize..(n.incoming.checked_add(n.ni)?) as usize)?;
                let outgoing =
                    indices.get(n.outgoing as usize..(n.outgoing.checked_add(n.no)?) as usize)?;
                let movement =
                    movements.get(n.movement as usize..(n.movement.checked_add(n.nm)?) as usize)?;
                e.add_node(incoming, outgoing, movement, &[], &[], false)
                    .ok()?;
            }
            e.gate_aware_service = true;
            e.configure_city().ok()?;
            e.select_semantics(profile).ok()?;
            Some(e)
        }
    };
    catch_unwind(AssertUnwindSafe(make))
        .ok()
        .flatten()
        .map_or(ptr::null_mut(), |e| Box::into_raw(Box::new(e)))
}

#[repr(C)]
#[derive(Clone)]
struct DigestContext {
    count: [u32; 2],
    hash: [u32; 8],
    buffer: [u32; 16],
}
unsafe extern "C" {
    fn CC_SHA256_Init(c: *mut DigestContext) -> i32;
    fn CC_SHA256_Update(c: *mut DigestContext, data: *const u8, len: u32) -> i32;
    fn CC_SHA256_Final(out: *mut u8, c: *mut DigestContext) -> i32;
}
struct Digest(DigestContext);
impl Digest {
    fn new() -> Self {
        let mut c = DigestContext {
            count: [0; 2],
            hash: [0; 8],
            buffer: [0; 16],
        };
        unsafe { CC_SHA256_Init(&mut c) };
        Self(c)
    }
    fn add(&mut self, data: &[u8]) {
        for part in data.chunks(u32::MAX as usize) {
            unsafe { CC_SHA256_Update(&mut self.0, part.as_ptr(), part.len() as u32) };
        }
    }
    fn finish(mut self) -> [u8; 32] {
        let mut out = [0; 32];
        unsafe { CC_SHA256_Final(out.as_mut_ptr(), &mut self.0) };
        out
    }
}
fn quote(value: &str, out: &mut String) {
    use std::fmt::Write;
    out.push('"');
    for c in value.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if !(' '..'\u{7f}').contains(&c) => {
                for u in c.encode_utf16(&mut [0; 2]) {
                    write!(out, "\\u{u:04x}").unwrap();
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}
#[repr(C)]
#[derive(Default)]
pub struct ExportStats {
    pub digest: [u8; 32],
    pub events: u64,
    pub admitted: u64,
    pub completed: u64,
    pub cancelled: u64,
    pub active: u64,
    pub travel: u64,
    pub minimum: u64,
    pub maximum: u64,
    pub exposure: u64,
    pub bytes: u64,
}
/// # Safety
/// Live immutable engine during export; valid UTF-8 C strings, exactly one per link,
/// writable nonaliasing stats pointer and file path. No pointer retained after return.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn xp_export_events(
    e: *mut Engine,
    names: *const *const c_char,
    nl: u32,
    path: *const c_char,
    out: *mut ExportStats,
) -> i32 {
    if path.is_null() || out.is_null() {
        return -1;
    }
    unsafe {
        mutate(e, |e| {
            let names = input(names, nl).ok_or("invalid event name table")?;
            if names.len() != e.links.len() || names.iter().any(|p| p.is_null()) {
                return Err("event link-name count mismatch");
            }
            let names: Result<Vec<_>, _> =
                names.iter().map(|p| CStr::from_ptr(*p).to_str()).collect();
            let names = names.map_err(|_| "invalid event UTF8 name")?;
            let path = CStr::from_ptr(path)
                .to_str()
                .map_err(|_| "invalid event path")?;
            let mut output = BufWriter::new(
                std::fs::File::create(path).map_err(|_| "cannot create event archive")?,
            );
            let mut stats = ExportStats {
                minimum: u64::MAX,
                ..ExportStats::default()
            };
            let mut h = Digest::new();
            let mut admitted = vec![None; e.packet_count as usize];
            let mut line = String::with_capacity(512);
            let kinds = [
                "instantiated",
                "link_entry",
                "link_exit",
                "queue_entry",
                "queue_exit",
                "completed",
                "cancelled",
            ];
            for event in &e.events {
                use std::fmt::Write;
                line.clear();
                line.push_str("{\"entity_id\":");
                if event.kind == QUEUE_ENTRY || event.kind == QUEUE_EXIT {
                    quote(
                        &format!(
                            "boundary:{}->{}",
                            names[event.link as usize], names[event.downstream as usize]
                        ),
                        &mut line,
                    );
                } else {
                    quote(names[event.link as usize], &mut line);
                }
                line.push_str(",\"event_type\":");
                quote(kinds[event.kind as usize], &mut line);
                writeln!(
                    line,
                    ",\"packet_id\":\"P{}\",\"physical_tick\":{},\"sequence_number\":{}}}",
                    event.packet + 1,
                    event.tick,
                    event.sequence
                )
                .unwrap();
                output
                    .write_all(line.as_bytes())
                    .map_err(|_| "event write failed")?;
                h.add(line.as_bytes());
                stats.bytes += line.len() as u64;
                match event.kind {
                    INSTANTIATED => {
                        admitted[event.packet as usize] = Some(event.tick);
                        stats.admitted += 1;
                    }
                    COMPLETE => {
                        let start = admitted[event.packet as usize]
                            .take()
                            .ok_or("completion lacks admission")?;
                        let travel = event.tick - start;
                        stats.completed += 1;
                        stats.travel += travel;
                        stats.minimum = stats.minimum.min(travel);
                        stats.maximum = stats.maximum.max(travel);
                    }
                    CANCEL => {
                        admitted[event.packet as usize] = None;
                        stats.cancelled += 1;
                    }
                    _ => {}
                }
            }
            output.flush().map_err(|_| "event flush failed")?;
            for start in admitted.into_iter().flatten() {
                stats.active += 1;
                stats.exposure += e.tick - start;
            }
            stats.events = e.events.len() as u64;
            stats.digest = h.finish();
            out.write(stats);
            Ok(())
        })
    }
}

#[cfg(test)]
mod pipeline_tests {
    use super::*;
    #[test]
    fn sha256_and_json_vectors() {
        assert_eq!(
            Digest::new().finish(),
            [
                0xe3, 0xb0, 0xc4, 0x42, 0x98, 0xfc, 0x1c, 0x14, 0x9a, 0xfb, 0xf4, 0xc8, 0x99, 0x6f,
                0xb9, 0x24, 0x27, 0xae, 0x41, 0xe4, 0x64, 0x9b, 0x93, 0x4c, 0xa4, 0x95, 0x99, 0x1b,
                0x78, 0x52, 0xb8, 0x55
            ]
        );
        let mut h = Digest::new();
        h.add(b"a");
        h.add(b"bc");
        assert_eq!(h.finish()[..4], [0xba, 0x78, 0x16, 0xbf]);
        let mut s = String::new();
        quote("x\n\u{1f600}é\u{0}", &mut s);
        assert_eq!(s, "\"x\\n\\ud83d\\ude00\\u00e9\\u0000\"");
    }
    #[test]
    fn lexical_full_path_tie_and_parallel_edges() {
        let mut g = RoutingGraph {
            adjacency: vec![
                vec![
                    Edge {
                        tail: 0,
                        head: 1,
                        link: 3,
                        weight: 1.,
                    },
                    Edge {
                        tail: 0,
                        head: 2,
                        link: 0,
                        weight: 1.,
                    },
                ],
                vec![Edge {
                    tail: 1,
                    head: 3,
                    link: 1,
                    weight: 1.,
                }],
                vec![Edge {
                    tail: 2,
                    head: 3,
                    link: 4,
                    weight: 1.,
                }],
                vec![],
            ],
            path: vec![],
        };
        assert!(g.route(0, 3));
        assert_eq!(g.path, vec![0, 4]);
        assert!(!g.route(3, 0));
    }

    #[test]
    fn program_ffi_matches_runtime_submission_and_streams_owned_output() {
        use std::ffi::CString;
        for profile in [0, 1] {
            let link = LinkConfig {
                lag: 1,
                sending: 2,
                receiving: 2,
                storage: 100,
            };
            let physics = PhysicsInit {
                lag: 2,
                sending: 0.75,
                receiving: 0.75,
                initial: 0.75,
            };
            let pointer = unsafe {
                xp_create_city(
                    &link,
                    &physics,
                    1,
                    ptr::null(),
                    0,
                    ptr::null(),
                    0,
                    ptr::null(),
                    0,
                    profile,
                )
            };
            assert!(!pointer.is_null());
            let mut actual = unsafe { Box::from_raw(pointer) };
            actual.start().unwrap();
            let mut reference = Engine::new(&[link], &[], &[], 0).unwrap();
            reference.configure_physics(0, 2, 0.75, 0.75, 0.75).unwrap();
            reference.gate_aware_service = true;
            reference.configure_city().unwrap();
            reference.select_semantics(profile).unwrap();
            reference.start().unwrap();
            let mut submitted = 0;
            for tick in 0..30 {
                while submitted < 17 && submitted * 9 / 16 <= tick {
                    reference.submit_demand(submitted * 9 / 16, &[0]).unwrap();
                    submitted += 1;
                }
                reference.advance(1).unwrap();
            }
            let mut progress = Progress::default();
            let declaration = ProgramDeclaration {
                offset: 0,
                length: 1,
                quantity: 17,
            };
            assert_eq!(
                unsafe {
                    xp_run_program(
                        &mut *actual,
                        &declaration,
                        1,
                        [0].as_ptr(),
                        1,
                        0,
                        9,
                        30,
                        &mut progress,
                    )
                },
                0
            );
            assert_eq!(progress.submitted, 17);
            assert_eq!(actual.events, reference.events);
            assert_eq!(
                actual.physics[0].receiving_out.to_bits(),
                reference.physics[0].receiving_out.to_bits()
            );
            let label = CString::new("L😀\\\n\u{7f}").unwrap();
            let names = [label.as_ptr()];
            let path = std::env::temp_dir().join(format!(
                "uc-pipeline-ffi-{}-{profile}.jsonl",
                std::process::id()
            ));
            let path_c = CString::new(path.to_str().unwrap()).unwrap();
            let mut output = ExportStats::default();
            assert_eq!(
                unsafe {
                    xp_export_events(
                        &mut *actual,
                        names.as_ptr(),
                        1,
                        path_c.as_ptr(),
                        &mut output,
                    )
                },
                0
            );
            let bytes = std::fs::read(&path).unwrap();
            assert_eq!(bytes.len() as u64, output.bytes);
            let mut digest = Digest::new();
            digest.add(&bytes);
            assert_eq!(digest.finish(), output.digest);
            assert_eq!(output.events, actual.events.len() as u64);
            std::fs::remove_file(path).unwrap();
        }
    }
}
