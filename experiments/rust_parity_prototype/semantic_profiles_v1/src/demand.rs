// SPDX-License-Identifier: MPL-2.0
//! Runtime demand declarations. Identity strings and duplicate-ID policy live
//! at the bridge; routes, stable boundary registration and admission live here.
use super::*;

impl Engine {
    pub(super) fn submit_demand(
        &mut self,
        departure: u64,
        links: &[u32],
    ) -> Result<u32, &'static str> {
        if !self.started
            || self.failed
            || self.read_only
            || links.is_empty()
            || links.iter().any(|link| *link as usize >= self.links.len())
            || self.demands.len() >= (u32::MAX - 1) as usize
            || self
                .routes
                .len()
                .checked_add(links.len())
                .is_none_or(|n| n >= u32::MAX as usize)
        {
            return Err("invalid runtime demand declaration");
        }
        let (offset, length) = if let Some(&cached) = self.route_index.get(links) {
            cached
        } else {
            // Stage only new boundaries. Stable ordinals follow first route
            // occurrence, independent of the hash table's iteration order.
            let mut staged = HashMap::new();
            let mut added = Vec::new();
            let mut route = Vec::with_capacity(links.len());
            for (i, link) in links.iter().enumerate() {
                let boundary = if let Some(down) = links.get(i + 1) {
                    let pair = (*link, *down);
                    if let Some(&id) = self.boundary_index.get(&pair).or_else(|| staged.get(&pair))
                    {
                        id
                    } else {
                        let id = self.boundary_pairs.len() + added.len();
                        if id >= (u32::MAX - 1) as usize {
                            return Err("boundary range exhausted");
                        }
                        added.push(pair);
                        staged.insert(pair, id as u32);
                        id as u32
                    }
                } else {
                    NONE
                };
                route.push(RouteStep {
                    link: *link,
                    boundary,
                });
            }
            for pair in added {
                let id = self.boundary_pairs.len() as u32;
                self.boundary_pairs.push(pair);
                self.boundary_index.insert(pair, id);
                self.boundary_queued.push(0);
                self.movement_by_boundary.push(NONE);
                self.attach_boundary(pair.0, pair.1, id);
            }
            let cached = (self.routes.len() as u32, links.len() as u32);
            self.routes.extend(route);
            self.route_index.insert(links.to_vec(), cached);
            cached
        };
        // A junction may have been configured after the static route metadata.
        // Attach its local movement lazily too; this visits only the owning node.
        for position in offset..offset + length {
            let step = self.routes[position as usize];
            if step.boundary != NONE && self.movement_by_boundary[step.boundary as usize] == NONE {
                let (up, down) = self.boundary_pairs[step.boundary as usize];
                self.attach_boundary(up, down, step.boundary);
            }
        }
        let id = self.demands.len() as u32;
        self.demands.push(DemandConfig {
            departure,
            offset,
            length,
        });
        self.demand_submission_tick.push(self.tick);
        self.demand_packet.push(NONE);
        self.packets.push(PacketState::default());
        self.decision.push(0);
        self.candidate_by_packet.push(NONE);
        if departure <= self.tick && self.receiving_slots(links[0] as usize) > 0 {
            self.admit(id);
        } else {
            self.pending.push(id);
        }
        Ok(id)
    }
}
