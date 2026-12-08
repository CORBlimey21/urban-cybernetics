// SPDX-License-Identifier: MPL-2.0
//! Fold canonical physical events without invoking the loading or allocation step.
//! Packet-to-demand metadata and static topology are explicit inputs. Credit and
//! allocator state are not inferred from events and are not exposed on snapshots.
use super::*;

impl Engine {
    pub(super) fn reconstruct(
        &self,
        events: &[PhysicalEvent],
        tick: u64,
    ) -> Result<Self, &'static str> {
        self.reconstruct_prefix(events, tick, self.demands.len())
    }

    pub(super) fn reconstruct_prefix(
        &self,
        events: &[PhysicalEvent],
        tick: u64,
        known: usize,
    ) -> Result<Self, &'static str> {
        if known > self.demands.len()
            || self.demand_submission_tick[..known]
                .iter()
                .any(|t| *t > tick)
        {
            return Err("invalid demand submission metadata prefix");
        }
        if tick > self.tick {
            return Err("reconstruction tick exceeds source horizon");
        }
        let mut replay = Self::new(
            &self.links,
            &self.demands[..known],
            &self.routes,
            self.boundary_queued.len() as u32,
        )
        .ok_or("invalid reconstruction metadata")?;
        replay.semantic_profile = self.semantic_profile;
        for (link, source) in replay.physics.iter_mut().zip(&self.physics) {
            link.backward_lag = source.backward_lag;
        }
        replay.demand_submission_tick = self.demand_submission_tick[..known].to_vec();
        replay.nodes = self.nodes.clone();
        replay.node_by_upstream = self.node_by_upstream.clone();
        replay.movement_by_boundary = self.movement_by_boundary.clone();
        replay.movement_owner = self.movement_owner.clone();
        let mut locations = vec![NONE; self.packet_count as usize];
        let mut entries = vec![0_u32; self.packet_count as usize];
        let mut previous: Option<PhysicalEvent> = None;
        for event in events {
            if event.sequence != replay.events.len() as u64
                || event.tick < replay.tick
                || event.tick > tick
                || event.packet >= self.packet_count
                || event.link as usize >= self.links.len()
            {
                return Err("invalid canonical event sequence, tick or identity");
            }
            if let Some(prior) = previous {
                let paired = match prior.kind {
                    INSTANTIATED => event.kind == LINK_ENTRY,
                    QUEUE_EXIT => event.kind == LINK_EXIT,
                    LINK_EXIT => matches!(event.kind, LINK_ENTRY | COMPLETE | CANCEL),
                    _ => true,
                };
                if matches!(prior.kind, INSTANTIATED | QUEUE_EXIT | LINK_EXIT)
                    && (!paired
                        || prior.packet != event.packet
                        || prior.tick != event.tick
                        || (event.kind != LINK_ENTRY && prior.link != event.link))
                {
                    return Err("interrupted canonical transition");
                }
            }
            replay.tick = event.tick;
            let p = event.packet as usize;
            let link = event.link as usize;
            match event.kind {
                INSTANTIATED => {
                    if event.packet != replay.packet_count || locations[p] != NONE {
                        return Err("duplicate or unordered instantiation");
                    }
                    let demand = self.packets[p].demand as usize;
                    if demand >= known || self.demand_submission_tick[demand] > event.tick {
                        return Err("event precedes demand submission");
                    }
                    let d = self.demands[demand];
                    if replay.demand_packet[demand] != NONE
                        || d.departure > event.tick
                        || self.routes[d.offset as usize].link != event.link
                    {
                        return Err("instantiation metadata mismatch");
                    }
                    replay.packet_count += 1;
                    replay.demand_packet[demand] = event.packet;
                    replay.packets[p] = PacketState {
                        demand: demand as u32,
                        previous: NONE,
                        next: NONE,
                        status: IN_TRANSIT,
                        queue_previous: NONE,
                        queue_next: NONE,
                        ..PacketState::default()
                    };
                    replay.emit(event.packet, event.link, NONE, INSTANTIATED);
                }
                LINK_ENTRY => {
                    if event.packet >= replay.packet_count
                        || replay.packets[p].status != IN_TRANSIT
                        || locations[p] != NONE
                    {
                        return Err("illegal spatial or lifecycle entry");
                    }
                    let d = self.demands[replay.packets[p].demand as usize];
                    if entries[p] >= d.length
                        || self.routes[(d.offset + entries[p]) as usize].link != event.link
                    {
                        return Err("entry violates immutable route");
                    }
                    if entries[p] == 0 {
                        if !previous.is_some_and(|e| {
                            e.kind == INSTANTIATED
                                && e.packet == event.packet
                                && e.tick == event.tick
                        }) {
                            return Err("origin entry lacks instantiation");
                        }
                    } else {
                        if !previous.is_some_and(|e| {
                            e.kind == LINK_EXIT && e.packet == event.packet && e.tick == event.tick
                        }) {
                            return Err("transfer entry lacks paired exit");
                        }
                        let from = previous.unwrap().link;
                        let node = self.node_by_upstream[from as usize];
                        if node != NONE && !self.nodes[node as usize].outgoing.contains(&event.link)
                        {
                            return Err("entry violates junction connectivity");
                        }
                    }
                    if replay.raw_vacancy(link) <= 0 {
                        return Err("entry violates lagged physical storage");
                    }
                    replay.packets[p].position = entries[p];
                    entries[p] += 1;
                    locations[p] = event.link;
                    replay.enter(event.packet, event.link);
                }
                QUEUE_ENTRY => {
                    if event.packet >= replay.packet_count
                        || replay.packets[p].status != IN_TRANSIT
                        || locations[p] != event.link
                        || replay.downstream(event.packet) != event.downstream
                        || !replay.eligible(event.packet, link)
                    {
                        return Err("illegal queue entry");
                    }
                    let boundary = replay.route_at(event.packet).boundary;
                    if boundary == NONE {
                        return Err("terminal packet entered a queue");
                    }
                    replay.enqueue(event.packet, event.link, event.downstream, boundary);
                }
                QUEUE_EXIT => {
                    if event.packet >= replay.packet_count
                        || replay.packets[p].status != QUEUED
                        || locations[p] != event.link
                        || replay.downstream(event.packet) != event.downstream
                    {
                        return Err("illegal queue exit");
                    }
                    replay.remove_queue_head(event.packet, link)?;
                    replay.packets[p].status = IN_TRANSIT;
                    replay.emit(event.packet, event.link, event.downstream, QUEUE_EXIT);
                }
                LINK_EXIT => {
                    if event.packet >= replay.packet_count
                        || replay.packets[p].status != IN_TRANSIT
                        || locations[p] != event.link
                    {
                        return Err("illegal spatial or lifecycle exit");
                    }
                    let cancelling = events.get(event.sequence as usize + 1).is_some_and(|e| {
                        e.kind == CANCEL
                            && e.packet == event.packet
                            && e.tick == event.tick
                            && e.link == event.link
                    });
                    if !cancelling {
                        if !replay.eligible(event.packet, link) {
                            return Err("exit precedes free-flow eligibility");
                        }
                        let mut ahead = replay.heads[link];
                        while ahead != event.packet {
                            if ahead == NONE {
                                return Err("exit lacks link membership");
                            }
                            let node = self.node_by_upstream[link];
                            if node == NONE || !self.nodes[node as usize].partial {
                                return Err("exit violates strict FIFO");
                            }
                            let a = replay.route_at(event.packet).boundary;
                            let b = replay.route_at(ahead).boundary;
                            if a == NONE || b == NONE {
                                return Err("exit bypasses terminal packet");
                            }
                            let a = self.movement_by_boundary[a as usize];
                            let b = self.movement_by_boundary[b as usize];
                            if a == NONE || b == NONE || self.coupled(a, b) {
                                return Err("exit violates coupled FIFO");
                            }
                            ahead = replay.packets[ahead as usize].next;
                        }
                    }
                    replay.leave(event.packet, event.link);
                    locations[p] = NONE;
                }
                COMPLETE | CANCEL => {
                    if event.packet >= replay.packet_count
                        || replay.packets[p].status != IN_TRANSIT
                        || locations[p] != NONE
                        || !previous.is_some_and(|e| {
                            e.kind == LINK_EXIT
                                && e.packet == event.packet
                                && e.tick == event.tick
                                && e.link == event.link
                        })
                    {
                        return Err("terminal event lacks canonical exit");
                    }
                    if event.kind == COMPLETE && replay.downstream(event.packet) != NONE {
                        return Err("completion before route destination");
                    }
                    replay.packets[p].status = if event.kind == COMPLETE {
                        COMPLETED
                    } else {
                        CANCELLED
                    };
                    replay.emit(event.packet, event.link, NONE, event.kind);
                }
                _ => return Err("unknown canonical event type"),
            }
            if replay.events.last() != Some(event) {
                return Err("canonical event payload mismatch");
            }
            previous = Some(*event);
        }
        if previous.is_some_and(|e| matches!(e.kind, INSTANTIATED | QUEUE_EXIT | LINK_EXIT)) {
            return Err("incomplete canonical transition at snapshot boundary");
        }
        for (p, location) in locations
            .iter()
            .enumerate()
            .take(replay.packet_count as usize)
        {
            if matches!(replay.packets[p].status, IN_TRANSIT | QUEUED) && *location == NONE {
                return Err("incomplete canonical transition at snapshot boundary");
            }
        }
        replay
            .pending
            .retain(|d| replay.demand_packet[*d as usize] == NONE);
        replay.tick = tick;
        replay.started = true;
        replay.semantic_profile = self.semantic_profile;
        replay.semantic_locked = true;
        replay.read_only = true;
        Ok(replay)
    }
}
