// SPDX-License-Identifier: MPL-2.0
use super::*;

#[repr(C)]
#[derive(Clone, Copy)]
pub struct MovementConfig {
    pub upstream: u32,
    pub downstream: u32,
    pub boundary: u32,
    pub priority: u32,
    pub signal: u32,
    pub reserved: u32,
    pub conflict_mask: u64,
    pub lane_mask: u64,
}
#[derive(Clone)]
pub(super) struct Movement {
    config: MovementConfig,
    pub deficit: f64,
    closed: bool,
    global: u32,
}
#[derive(Clone)]
pub(super) struct Junction {
    pub outgoing: Vec<u32>,
    movements: Vec<Movement>,
    pub partial: bool,
    conflict: Vec<u32>,
    lanes: Vec<u32>,
    conflict_overrides: u64,
    lane_overrides: u64,
}
#[repr(C)]
#[derive(Clone, Copy)]
pub struct TraceRecord {
    pub node: u32,
    pub kind: u32,
    pub first: u32,
    pub second: u32,
    pub number: f64,
}

fn resources_available(mask: u64, capacities: &[u32]) -> bool {
    let mut mask = mask;
    while mask != 0 {
        let i = mask.trailing_zeros() as usize;
        if capacities[i] == 0 {
            return false;
        }
        mask &= mask - 1;
    }
    true
}
fn consume(mask: u64, capacities: &mut [u32]) {
    let mut mask = mask;
    while mask != 0 {
        let i = mask.trailing_zeros() as usize;
        capacities[i] -= 1;
        mask &= mask - 1;
    }
}
fn fits(mask: u64, n: usize) -> bool {
    n <= 64 && (n == 64 || mask >> n == 0)
}

impl Engine {
    pub(super) fn add_node(
        &mut self,
        incoming: &[u32],
        outgoing: &[u32],
        configs: &[MovementConfig],
        conflict: &[u32],
        lanes: &[u32],
        partial: bool,
    ) -> Result<(), &'static str> {
        if self.started
            || self.read_only
            || ((incoming.is_empty() || outgoing.is_empty()) && !configs.is_empty())
            || incoming
                .iter()
                .chain(outgoing)
                .any(|i| *i as usize >= self.links.len())
            || incoming
                .iter()
                .any(|i| self.node_by_upstream[*i as usize] != NONE)
            || conflict.len() > 64
            || lanes.len() > 64
        {
            return Err("invalid junction configuration");
        }
        for (i, m) in configs.iter().enumerate() {
            if !incoming.contains(&m.upstream)
                || !outgoing.contains(&m.downstream)
                || m.priority == 0
                || m.reserved != 0
                || !fits(m.conflict_mask, conflict.len())
                || !fits(m.lane_mask, lanes.len())
                || (m.boundary != NONE && m.boundary as usize >= self.movement_by_boundary.len())
                || configs[..i]
                    .iter()
                    .any(|a| a.upstream == m.upstream && a.downstream == m.downstream)
                || (m.signal != NONE && m.signal > 1_000_000)
            {
                return Err("invalid movement configuration");
            }
        }
        let node = self.nodes.len();
        let mut movements = Vec::new();
        for config in configs {
            let global = self.movement_owner.len() as u32;
            if config.boundary != NONE {
                self.movement_by_boundary[config.boundary as usize] = global;
            }
            if config.signal != NONE {
                self.signals
                    .resize(self.signals.len().max(config.signal as usize + 1), false);
            }
            self.movement_owner.push((node, movements.len()));
            movements.push(Movement {
                config: *config,
                deficit: 0.0,
                closed: false,
                global,
            });
        }
        for up in incoming {
            self.node_by_upstream[*up as usize] = node as u32;
        }
        let mut outgoing = outgoing.to_vec();
        outgoing.sort_unstable();
        self.nodes.push(Junction {
            outgoing,
            movements,
            partial,
            conflict: conflict.to_vec(),
            lanes: lanes.to_vec(),
            conflict_overrides: 0,
            lane_overrides: 0,
        });
        Ok(())
    }

    pub(super) fn movement_open(&mut self, global: u32, open: bool) -> Result<(), &'static str> {
        if self.failed || self.read_only || global as usize >= self.movement_owner.len() {
            return Err("unknown movement");
        }
        let (n, m) = self.movement_owner[global as usize];
        self.nodes[n].movements[m].closed = !open;
        Ok(())
    }
    pub(super) fn signal_open(&mut self, signal: u32, open: bool) -> Result<(), &'static str> {
        if self.failed || self.read_only || signal > 1_000_000 {
            return Err("unknown signal");
        }
        self.signals
            .resize(self.signals.len().max(signal as usize + 1), false);
        self.signals[signal as usize] = open;
        Ok(())
    }
    pub(super) fn resource_capacity(
        &mut self,
        node: u32,
        kind: u32,
        index: u32,
        capacity: u32,
    ) -> Result<(), &'static str> {
        if self.failed || self.read_only || node as usize >= self.nodes.len() {
            return Err("unknown node");
        }
        let node = &mut self.nodes[node as usize];
        let (values, mask) = match kind {
            0 => (&mut node.conflict, &mut node.conflict_overrides),
            1 => (&mut node.lanes, &mut node.lane_overrides),
            _ => return Err("unknown resource kind"),
        };
        if index as usize >= values.len() {
            return Err("unknown resource");
        }
        values[index as usize] = capacity;
        *mask |= 1_u64 << index;
        Ok(())
    }
    pub(super) fn deficit(&self, global: u32) -> Option<f64> {
        // Canonical physical replay does not reconstruct allocator history.
        if self.read_only {
            return None;
        }
        self.movement_owner
            .get(global as usize)
            .map(|(n, m)| self.nodes[*n].movements[*m].deficit)
    }

    pub(super) fn coupled(&self, a: u32, b: u32) -> bool {
        if a == b {
            return true;
        }
        let (an, am) = self.movement_owner[a as usize];
        let (bn, bm) = self.movement_owner[b as usize];
        let a = self.nodes[an].movements[am].config;
        let b = self.nodes[bn].movements[bm].config;
        a.downstream == b.downstream
            || a.conflict_mask & b.conflict_mask != 0
            || a.lane_mask & b.lane_mask != 0
    }
    pub(super) fn respects_fifo(&self, c: Candidate) -> bool {
        let partial = c.node != NONE && self.nodes[c.node as usize].partial;
        let mut ahead = self.heads[c.upstream as usize];
        while ahead != c.packet {
            if ahead == NONE {
                return false;
            }
            if self.decision[ahead as usize] != 1 {
                if !partial {
                    return false;
                }
                let index = self.candidate_by_packet[ahead as usize];
                if index == NONE {
                    return false;
                }
                let movement = self.candidates[index as usize].movement;
                if c.movement == NONE || movement == NONE || self.coupled(c.movement, movement) {
                    return false;
                }
            }
            ahead = self.packets[ahead as usize].next;
        }
        true
    }
    fn movement_enabled(&self, m: &Movement) -> bool {
        !m.closed && (m.config.signal == NONE || self.signals[m.config.signal as usize])
    }
    fn reject_reason(&self, c: Candidate, conflict: &[u32], lanes: &[u32]) -> u32 {
        if c.node != NONE {
            if c.movement == NONE {
                return 3;
            }
            let (n, m) = self.movement_owner[c.movement as usize];
            let movement = &self.nodes[n].movements[m];
            if movement.closed {
                return 8;
            }
            if movement.config.signal != NONE && !self.signals[movement.config.signal as usize] {
                return 7;
            }
            if !self.respects_fifo(c) {
                return 2;
            }
            if !resources_available(movement.config.conflict_mask, conflict) {
                return 5;
            }
            if !resources_available(movement.config.lane_mask, lanes) {
                return 6;
            }
        } else if !self.respects_fifo(c) {
            return 2;
        }
        if self.remaining[c.downstream as usize] == 0 {
            1
        } else {
            4
        }
    }
    fn trace(&mut self, node: u32, kind: u32, first: u32, second: u32, number: f64) {
        self.traces.push(TraceRecord {
            node,
            kind,
            first,
            second,
            number,
        });
    }
    fn seal_trace(&mut self, node: u32, indices: &[usize], approved: &[usize]) {
        let mut ordered = indices.to_vec();
        ordered.sort_unstable_by_key(|i| {
            let c = self.candidates[*i];
            (c.eligibility, c.entry_sequence, c.packet)
        });
        for i in ordered {
            self.trace(node, 0, self.candidates[i].packet, 0, 0.0);
        }
        for i in approved {
            self.trace(node, 1, self.candidates[*i].packet, 0, 0.0);
        }
        for i in indices {
            let c = self.candidates[*i];
            if !c.approved {
                self.trace(node, 2, c.packet, c.reason, 0.0);
            }
        }
        for i in 0..self.query_targets.len() {
            let link = self.query_targets[i];
            self.trace(node, 3, link, self.remaining[link as usize], 0.0);
        }
        let mut flows = std::collections::BTreeMap::<u32, (u32, u32)>::new();
        for i in indices {
            let c = self.candidates[*i];
            let value = flows.entry(c.boundary).or_default();
            value.0 += 1;
            value.1 += u32::from(c.approved);
        }
        for (boundary, (requested, accepted)) in flows {
            self.trace(node, 9, boundary, requested, accepted as f64);
        }
        if node != NONE {
            let spec = self.nodes[node as usize].clone();
            for m in spec.movements {
                self.trace(node, 4, m.global, 0, m.deficit);
                if m.closed {
                    self.trace(node, 8, m.global, 0, 0.0);
                }
            }
            for (i, capacity) in spec.conflict.iter().enumerate() {
                if spec.conflict_overrides == 0 || spec.conflict_overrides & (1 << i) != 0 {
                    self.trace(node, 5, i as u32, *capacity, 0.0);
                }
            }
            for (i, capacity) in spec.lanes.iter().enumerate() {
                if spec.lane_overrides == 0 || spec.lane_overrides & (1 << i) != 0 {
                    self.trace(node, 6, i as u32, *capacity, 0.0);
                }
            }
        }
        // The Python trace carries the global open-signal set for explicit nodes only.
        if node != NONE {
            for i in 0..self.signals.len() {
                if self.signals[i] {
                    self.trace(node, 7, i as u32, 0, 0.0);
                }
            }
        }
    }

    pub(super) fn allocate_general(&mut self) -> Result<(), &'static str> {
        // Partition once; retain node order and original candidate order within
        // each node. Hash lookup is never used to order physical execution.
        let mut groups = std::collections::BTreeMap::<u32, Vec<usize>>::new();
        for (i, c) in self.candidates.iter().enumerate() {
            groups.entry(c.node).or_default().push(i);
        }
        let implicit = groups.remove(&NONE).unwrap_or_default();
        for (node, indices) in groups {
            let node = node as usize;
            let mut sorted = indices.clone();
            sorted.sort_unstable_by_key(|i| {
                let c = self.candidates[*i];
                (c.eligibility, c.entry_sequence, c.packet)
            });
            let nm = self.nodes[node].movements.len();
            let mut requests = vec![Vec::new(); nm];
            for i in sorted {
                let c = self.candidates[i];
                if c.movement != NONE {
                    let (n, m) = self.movement_owner[c.movement as usize];
                    if n == node {
                        requests[m].push(i);
                    }
                }
            }
            let outgoing = self.nodes[node].outgoing.clone();
            for down in outgoing {
                let active: Vec<_> = (0..nm)
                    .filter(|m| {
                        self.nodes[node].movements[*m].config.downstream == down
                            && !requests[*m].is_empty()
                    })
                    .collect();
                let slots = self.remaining[down as usize];
                if active.is_empty() || slots == 0 {
                    continue;
                }
                let total: u64 = active
                    .iter()
                    .map(|m| self.nodes[node].movements[*m].config.priority as u64)
                    .sum();
                for m in active {
                    let movement = &mut self.nodes[node].movements[m];
                    let increment = (movement.config.priority as f64 / total as f64) * slots as f64;
                    movement.deficit += increment;
                }
            }
            let mut conflict = self.nodes[node].conflict.clone();
            let mut lanes = self.nodes[node].lanes.clone();
            let mut approved = Vec::new();
            loop {
                let mut best: Option<(usize, usize, f64)> = None;
                for (m, list) in requests.iter().enumerate() {
                    let movement = &self.nodes[node].movements[m];
                    if self.remaining[movement.config.downstream as usize] == 0
                        || !self.movement_enabled(movement)
                        || !resources_available(movement.config.conflict_mask, &conflict)
                        || !resources_available(movement.config.lane_mask, &lanes)
                    {
                        continue;
                    }
                    let first = list.iter().copied().find(|i| !self.candidates[*i].approved);
                    let Some(i) = first else {
                        continue;
                    };
                    if !self.respects_fifo(self.candidates[i]) {
                        continue;
                    }
                    let score = movement.deficit;
                    if best.is_none_or(|(prior, _, value)| {
                        score > value || (score == value && m < prior)
                    }) {
                        best = Some((m, i, score));
                    }
                }
                let Some((m, i, _)) = best else {
                    break;
                };
                let config = self.nodes[node].movements[m].config;
                self.candidates[i].approved = true;
                self.decision[self.candidates[i].packet as usize] = 1;
                self.nodes[node].movements[m].deficit -= 1.0;
                self.remaining[config.downstream as usize] -= 1;
                consume(config.conflict_mask, &mut conflict);
                consume(config.lane_mask, &mut lanes);
                approved.push(i);
            }
            for i in &indices {
                if !self.candidates[*i].approved {
                    self.candidates[*i].reason =
                        self.reject_reason(self.candidates[*i], &conflict, &lanes);
                }
            }
            self.seal_trace(node as u32, &indices, &approved);
        }
        // Unattached links use the same implicit strict-FIFO fallback as Python.
        let indices = implicit;
        if !indices.is_empty() {
            let mut sorted = indices.clone();
            sorted.sort_unstable_by_key(|i| {
                let c = self.candidates[*i];
                (c.eligibility, c.entry_sequence, c.packet)
            });
            self.blocked.fill(false);
            let mut approved = Vec::new();
            for i in sorted {
                let c = self.candidates[i];
                if self.blocked[c.upstream as usize] || !self.respects_fifo(c) {
                    continue;
                }
                if self.remaining[c.downstream as usize] == 0 {
                    self.blocked[c.upstream as usize] = true;
                    continue;
                }
                self.candidates[i].approved = true;
                self.decision[c.packet as usize] = 1;
                self.remaining[c.downstream as usize] -= 1;
                approved.push(i);
            }
            for i in &indices {
                if !self.candidates[*i].approved {
                    self.candidates[*i].reason = self.reject_reason(self.candidates[*i], &[], &[]);
                }
            }
            self.seal_trace(NONE, &indices, &approved);
        }
        Ok(())
    }
}

impl Engine {
    pub(super) fn discharge_signal(&self, up: u32, down: u32) -> Option<bool> {
        let node = self.node_by_upstream[up as usize];
        if node == NONE {
            return None;
        }
        let m = self.nodes[node as usize]
            .movements
            .iter()
            .find(|m| m.config.upstream == up && m.config.downstream == down)?;
        if m.config.signal == NONE {
            None
        } else {
            Some(self.signals[m.config.signal as usize])
        }
    }
    pub(super) fn attach_boundary(&mut self, up: u32, down: u32, boundary: u32) {
        let owner = self.node_by_upstream[up as usize];
        if owner != NONE {
            for movement in &mut self.nodes[owner as usize].movements {
                if movement.config.upstream == up && movement.config.downstream == down {
                    movement.config.boundary = boundary;
                    self.movement_by_boundary[boundary as usize] = movement.global;
                }
            }
        }
    }
}
