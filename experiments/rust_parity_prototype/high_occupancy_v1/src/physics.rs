// SPDX-License-Identifier: MPL-2.0
use super::*;

#[derive(Clone, Default)]
pub(super) struct BoundaryHistory {
    ticks: Vec<u64>,
    totals: Vec<u64>,
}
impl BoundaryHistory {
    pub(super) fn add(&mut self, tick: u64) {
        if self.ticks.last() == Some(&tick) {
            *self.totals.last_mut().unwrap() += 1;
        } else {
            self.ticks.push(tick);
            self.totals.push(self.total() + 1);
        }
    }
    pub(super) fn total(&self) -> u64 {
        self.totals.last().copied().unwrap_or(0)
    }
    pub(super) fn at(&self, tick: u64) -> u64 {
        let end = self.ticks.partition_point(|value| *value <= tick);
        if end == 0 { 0 } else { self.totals[end - 1] }
    }
    fn lagged(&self, tick: u64, lag: u32) -> u64 {
        tick.checked_sub(lag as u64).map_or(0, |t| self.at(t))
    }
}

#[derive(Clone)]
pub(super) struct LinkPhysics {
    pub sending_rate: f64,
    pub receiving_rate: f64,
    pub backward_lag: u32,
    pub sending_in: f64,
    pub sending_out: f64,
    pub receiving_in: f64,
    pub receiving_out: f64,
    pub sending_integer: u32,
    pub receiving_integer: u32,
    pub entries: BoundaryHistory,
    pub exits: BoundaryHistory,
    pub base_sending: u32,
}
impl LinkPhysics {
    pub(super) fn from_declared(link: &LinkConfig) -> Self {
        Self {
            sending_rate: link.sending as f64,
            receiving_rate: link.receiving as f64,
            backward_lag: 1,
            sending_in: 0.0,
            sending_out: 0.0,
            receiving_in: link.receiving as f64,
            receiving_out: link.receiving as f64,
            sending_integer: link.sending,
            receiving_integer: link.receiving,
            entries: BoundaryHistory::default(),
            exits: BoundaryHistory::default(),
            base_sending: 0,
        }
    }
}

#[repr(C)]
#[derive(Default)]
pub struct PhysicsState {
    pub sending_in: f64,
    pub sending_out: f64,
    pub receiving_in: f64,
    pub receiving_out: f64,
    pub entries: u64,
    pub exits: u64,
    pub raw_vacancy: i64,
    pub sending_integer: u32,
    pub receiving_integer: u32,
    pub receiving_slots: u32,
    pub backward_lag: u32,
}

impl Engine {
    pub(super) fn configure_physics(
        &mut self,
        link: u32,
        backward_lag: u32,
        sending: f64,
        receiving: f64,
        initial_credit: f64,
    ) -> Result<(), &'static str> {
        if self.started
            || self.read_only
            || link as usize >= self.links.len()
            || backward_lag == 0
            || !sending.is_finite()
            || !receiving.is_finite()
            || !initial_credit.is_finite()
            || sending < 0.0
            || receiving < 0.0
            || sending > (u32::MAX - 1) as f64
            || receiving > (u32::MAX - 1) as f64
            || initial_credit < 0.0
            || initial_credit > receiving.ceil() + 1.0
        {
            return Err("invalid parity link configuration");
        }
        let p = &mut self.physics[link as usize];
        p.backward_lag = backward_lag;
        p.sending_rate = sending;
        p.receiving_rate = receiving;
        p.receiving_in = initial_credit;
        p.receiving_out = initial_credit;
        // Tick-zero integer budgets retain the reference's declared integer metadata.
        Ok(())
    }

    pub(super) fn raw_vacancy(&self, link: usize) -> i64 {
        let p = &self.physics[link];
        self.links[link].storage as i64 + p.exits.lagged(self.tick, p.backward_lag) as i64
            - p.entries.total() as i64
    }

    pub(super) fn receiving_slots(&self, link: usize) -> u32 {
        if !self.open[link] {
            return 0;
        }
        let vacancy = self.raw_vacancy(link).max(0) as u64;
        let capacity = self.physics[link]
            .receiving_integer
            .saturating_sub(self.accepted[link]);
        vacancy.min(capacity as u64) as u32
    }

    pub(super) fn parity_tick(&mut self) -> Result<(), &'static str> {
        let event_start = self.events.len();
        self.tick += 1;
        self.executing_tick = true;
        self.accepted.fill(0);
        self.prepare_service();
        self.submit_pending();
        self.initial_complete.fill(0);
        self.decision[..self.packet_count as usize].fill(0);
        self.candidate_by_packet[..self.packet_count as usize].fill(NONE);
        self.candidates.clear();
        self.traces.clear();
        self.query_targets.clear();
        let work: Vec<usize> = if let Some(city) = &self.city {
            city.work.iter().map(|i| *i as usize).collect()
        } else {
            (0..self.links.len()).collect()
        };
        for &link in &work {
            let p = &self.physics[link];
            let demand = p
                .entries
                .lagged(self.tick, self.links[link].lag)
                .saturating_sub(p.exits.total());
            let mut budget = demand.min(p.sending_integer as u64) as u32;
            self.physics[link].base_sending = budget;
            let mut packet = self.heads[link];
            while packet != NONE
                && budget > 0
                && self.eligible(packet, link)
                && self.packets[packet as usize].queued == 0
                && self.downstream(packet) == NONE
            {
                self.initial_complete[link] += 1;
                budget -= 1;
                packet = self.packets[packet as usize].next;
            }
            self.initial_front[link] = packet;
            // Parity subtracts consumed terminal slots before offering transfers.
            budget = self.physics[link].base_sending - self.initial_complete[link];
            while packet != NONE && budget > 0 && self.eligible(packet, link) {
                let down = self.downstream(packet);
                if down != NONE {
                    let node = self.node_by_upstream[link];
                    if node != NONE && !self.nodes[node as usize].outgoing.contains(&down) {
                        return Err("route leaves declared junction connectivity");
                    }
                    let boundary = self.route_at(packet).boundary;
                    let entry = self.packets[packet as usize];
                    self.candidate_by_packet[packet as usize] = self.candidates.len() as u32;
                    self.candidates.push(Candidate {
                        eligibility: entry.entry_tick + self.links[link].lag as u64,
                        entry_sequence: entry.entry_sequence,
                        packet,
                        upstream: link as u32,
                        downstream: down,
                        boundary,
                        queued: entry.queued != 0,
                        approved: false,
                        node,
                        movement: self.movement_by_boundary[boundary as usize],
                        reason: 0,
                    });
                    self.query_targets.push(down);
                }
                budget -= 1;
                packet = self.packets[packet as usize].next;
            }
        }
        self.query_targets.sort_unstable();
        self.query_targets.dedup();
        if self.city.is_some() {
            for i in 0..self.query_targets.len() {
                let link = self.query_targets[i] as usize;
                if !self.corrected() {
                    self.prepare_city_receiving(link);
                }
                self.remaining[link] = self.receiving_slots(link);
            }
        } else {
            for link in 0..self.links.len() {
                self.remaining[link] = self.receiving_slots(link);
            }
        }
        self.allocate_general()?;
        // Completion eligibility uses the same opening sending prefix as allocation.
        for &link in &work {
            let mut p = self.heads[link];
            let mut budget = self.physics[link].base_sending;
            while p != NONE && budget > 0 && self.eligible(p, link) {
                if self.decision[p as usize] == 0 {
                    if self.packets[p as usize].queued != 0 || self.downstream(p) != NONE {
                        break;
                    }
                    self.decision[p as usize] = 2;
                }
                budget -= 1;
                p = self.packets[p as usize].next;
            }
        }
        // Partial FIFO may select a non-contiguous prefix. Seal departures before
        // executing them so later link entries cannot become same-tick departures.
        let mut departures = Vec::new();
        for &link in &work {
            let mut p = self.heads[link];
            while p != NONE {
                if self.decision[p as usize] != 0 {
                    departures.push((link as u32, p));
                }
                p = self.packets[p as usize].next;
            }
        }
        for (link, p) in departures {
            let down = self.downstream(p);
            if self.packets[p as usize].queued != 0 {
                self.remove_queue_head(p, link as usize)?;
                self.emit(p, link, down, QUEUE_EXIT);
            }
            self.leave(p, link);
            if self.decision[p as usize] == 2 {
                self.packets[p as usize].status = COMPLETED;
                self.emit(p, link, NONE, COMPLETE);
            } else {
                self.packets[p as usize].position += 1;
                self.packets[p as usize].status = IN_TRANSIT;
                self.enter(p, down);
            }
            self.decision[p as usize] = 0;
        }
        if self.city.is_some() {
            self.finish_city_receiving()?;
        } else {
            for (i, p) in self.physics.iter_mut().enumerate() {
                if self.accepted[i] > p.receiving_integer {
                    return Err("flow exceeded receiving credit");
                }
                p.receiving_out = (p.receiving_in + p.receiving_rate - self.accepted[i] as f64)
                    .min(p.receiving_rate.ceil() + 1.0);
            }
        }
        for i in 0..self.candidates.len() {
            let c = self.candidates[i];
            if c.approved || c.queued {
                continue;
            }
            if self.remaining[c.downstream as usize] == 0
                || self.boundary_queued[c.boundary as usize] != 0
                || matches!(c.reason, 1 | 5 | 6 | 7 | 8)
            {
                self.enqueue(c.packet, c.upstream, c.downstream, c.boundary);
            }
        }
        self.finish_service(event_start);
        self.executing_tick = false;
        if let Some(city) = &mut self.city {
            city.summary.ticks += 1;
            city.summary.canonical_events += (self.events.len() - event_start) as u64;
            city.summary.sending_domains += city.prepared_sending;
            city.summary.max_sending = city.summary.max_sending.max(city.prepared_sending);
            let receiving = city.active_receiving.len() as u64;
            city.summary.receiving_domains += receiving;
            city.summary.max_receiving = city.summary.max_receiving.max(receiving);
        }
        Ok(())
    }

    pub(super) fn enqueue(&mut self, p: u32, up: u32, down: u32, boundary: u32) {
        let i = p as usize;
        let u = up as usize;
        let mut previous = self.queue_tails[u];
        let mut next = NONE;
        if self.corrected() {
            // Membership annotations can arrive later than physical entry.
            // Preserve the physical order of the queued subset, not annotation order.
            while previous != NONE
                && self.packets[previous as usize].entry_sequence > self.packets[i].entry_sequence
            {
                next = previous;
                previous = self.packets[previous as usize].queue_previous;
            }
        }
        self.packets[i].queued = 1;
        self.packets[i].status = QUEUED;
        self.packets[i].queue_previous = previous;
        self.packets[i].queue_next = next;
        if previous == NONE {
            self.queue_heads[u] = p;
        } else {
            self.packets[previous as usize].queue_next = p;
        }
        if next == NONE {
            self.queue_tails[u] = p;
        } else {
            self.packets[next as usize].queue_previous = p;
        }
        self.boundary_queued[boundary as usize] += 1;
        self.emit(p, up, down, QUEUE_ENTRY);
    }

    pub(super) fn physics_state(&self, link: usize) -> PhysicsState {
        let p = &self.physics[link];
        PhysicsState {
            sending_in: p.sending_in,
            sending_out: p.sending_out,
            receiving_in: p.receiving_in,
            receiving_out: p.receiving_out,
            entries: p.entries.total(),
            exits: p.exits.total(),
            raw_vacancy: self.raw_vacancy(link),
            sending_integer: p.sending_integer,
            receiving_integer: p.receiving_integer,
            receiving_slots: self.receiving_slots(link),
            backward_lag: p.backward_lag,
        }
    }
}
