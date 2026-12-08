// SPDX-License-Identifier: MPL-2.0
//! Gate-aware V2/V3: the physical link owns one fractional sending account. Red
//! and idle ticks add zero; downstream supply and governance do not gate accrual.
use super::*;

#[derive(Default)]
pub(super) struct PreparedService {
    gate: u32,
    control: f64,
    multiplier: f64,
    packets: Vec<u32>,
    movements: Vec<(u32, u32)>,
}
#[repr(C)]
#[derive(Clone, Copy)]
pub struct ServiceRecord {
    pub tick: u64,
    pub link: u32,
    pub kind: u32,
    pub gate: u32,
    pub whole: u32,
    pub consumed: u32,
    pub expired: u32,
    pub base: f64,
    pub control: f64,
    pub multiplier: f64,
    pub effective: f64,
    pub opening: f64,
    pub opening_fraction: f64,
    pub closing: f64,
    pub closing_fraction: f64,
    pub cap: f64,
    pub retained: f64,
}
#[repr(C)]
#[derive(Clone, Copy)]
pub struct ServiceMember {
    pub record: u32,
    pub kind: u32,
    pub id: u32,
    pub downstream: u32,
}
impl Engine {
    fn service_context(&self, link: usize) -> PreparedService {
        let mut context = PreparedService::default();
        let mut enabled = false;
        let mut controlled = false;
        let mut uncontrolled = false;
        let mut packet = self.heads[link];
        while packet != NONE && self.eligible(packet, link) {
            context.packets.push(packet);
            let down = self.downstream(packet);
            context.movements.push((link as u32, down));
            let state = if down == NONE {
                None
            } else {
                self.discharge_signal(link as u32, down)
            };
            match state {
                None => {
                    uncontrolled = true;
                    enabled = true;
                }
                Some(open) => {
                    controlled = true;
                    enabled |= open;
                }
            }
            packet = self.packets[packet as usize].next;
        }
        context.movements.sort_unstable();
        context.movements.dedup();
        context.gate = if context.packets.is_empty() {
            0
        } else if enabled && controlled && uncontrolled {
            1
        } else if enabled && controlled {
            2
        } else if enabled {
            3
        } else {
            4
        };
        context.control = if enabled { 1.0 } else { 0.0 };
        context
    }
    pub(super) fn prepare_service(&mut self) {
        if self.city.is_some() {
            self.prepare_city_service();
            return;
        }
        self.service_prepared.clear();
        for link in 0..self.links.len() {
            let mut context = if self.gate_aware_service {
                self.service_context(link)
            } else {
                PreparedService::default()
            };
            let control = if self.gate_aware_service {
                context.control
            } else {
                1.0
            };
            context.multiplier = if self.readiness_enabled {
                self.readiness_multiplier(link, control, context.packets.len() as u32)
            } else {
                1.0
            };
            let p = &mut self.physics[link];
            p.sending_in = p.sending_out;
            // Keep the reference's multiplication/addition order; no FMA/epsilon.
            let effective = p.sending_rate * control * context.multiplier;
            let available = p.sending_in + effective;
            p.sending_integer = available.floor() as u32;
            p.sending_out = available - available.floor();
            p.receiving_in = p.receiving_out;
            p.receiving_integer = p.receiving_in.floor() as u32;
            if self.gate_aware_service {
                self.service_prepared.push(context);
            }
        }
    }
    fn service_member(&mut self, record: u32, kind: u32, id: u32, downstream: u32) {
        self.service_members.push(ServiceMember {
            record,
            kind,
            id,
            downstream,
        });
    }
    pub(super) fn finish_service(&mut self, start: usize) {
        if !self.gate_aware_service || self.city.is_some() {
            return;
        }
        for link in 0..self.links.len() {
            let service_index = self.service_records.len();
            for kind in 0..2 {
                let consumed: Vec<_> = self.events[start..]
                    .iter()
                    .filter_map(|e| {
                        (e.link as usize == link
                            && e.kind == if kind == 0 { LINK_EXIT } else { LINK_ENTRY })
                        .then_some(e.packet)
                    })
                    .collect();
                let p = &self.physics[link];
                let context = &self.service_prepared[link];
                let sending = kind == 0;
                let opening = if sending {
                    p.sending_in
                } else {
                    p.receiving_in
                };
                let closing = if sending {
                    p.sending_out
                } else {
                    p.receiving_out
                };
                let base = if sending {
                    p.sending_rate
                } else {
                    p.receiving_rate
                };
                let control = if sending { context.control } else { 1.0 };
                let whole = if sending {
                    p.sending_integer
                } else {
                    p.receiving_integer
                };
                let record = self.service_records.len() as u32;
                self.service_records.push(ServiceRecord {
                    tick: self.tick,
                    link: link as u32,
                    kind,
                    gate: if sending { context.gate } else { 5 },
                    whole,
                    consumed: consumed.len() as u32,
                    expired: if sending {
                        whole.saturating_sub(consumed.len() as u32)
                    } else {
                        0
                    },
                    base,
                    control,
                    multiplier: if sending { context.multiplier } else { 1.0 },
                    effective: if sending {
                        base * control * context.multiplier
                    } else {
                        base
                    },
                    opening,
                    opening_fraction: if sending { opening } else { opening % 1.0 },
                    closing,
                    closing_fraction: if sending { closing } else { closing % 1.0 },
                    cap: if sending { 1.0 } else { base.ceil() + 1.0 },
                    retained: if sending { 0.0 } else { closing.floor() },
                });
                self.service_retained.push(true);
                if sending {
                    let packets = context.packets.clone();
                    let movements = context.movements.clone();
                    for id in packets {
                        self.service_member(record, 0, id, NONE);
                    }
                    for (up, down) in movements {
                        self.service_member(record, 1, up, down);
                    }
                }
                for id in consumed {
                    self.service_member(record, 2, id, NONE);
                }
            }
            if self.readiness_enabled {
                self.finish_readiness(link, service_index);
            }
        }
    }
}
