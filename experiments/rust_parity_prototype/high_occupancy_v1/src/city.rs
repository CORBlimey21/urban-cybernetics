// SPDX-License-Identifier: MPL-2.0
//! Explicit compatibility with the existing sparse CityScaleV2 execution mode.
//! Origin admissions observe stored integer budgets; only junction queries
//! refresh receiving credit. This differs from normal dense V2 execution.
use super::*;
use std::collections::{BTreeMap, BTreeSet};

pub(super) struct CityState {
    pub work: BTreeSet<u32>,
    pub due: BTreeMap<u64, Vec<u32>>,
    last_receiving: Vec<u64>,
    pub active_receiving: Vec<usize>,
    pub summary: CitySummary,
    pub prepared_sending: u64,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct CitySummary {
    pub ticks: u64,
    pub sending_domains: u64,
    pub receiving_domains: u64,
    pub canonical_events: u64,
    pub max_sending: u64,
    pub max_receiving: u64,
    pub links: u64,
}

impl Engine {
    pub(super) fn configure_city(&mut self) -> Result<(), &'static str> {
        if self.started || self.read_only || !self.gate_aware_service || self.readiness_enabled {
            return Err("city mode requires unstarted constant-provider V2");
        }
        self.city = Some(CityState {
            work: BTreeSet::new(),
            due: BTreeMap::new(),
            last_receiving: vec![0; self.links.len()],
            active_receiving: Vec::new(),
            summary: CitySummary {
                links: self.links.len() as u64,
                ..CitySummary::default()
            },
            prepared_sending: 0,
        });
        Ok(())
    }

    pub(super) fn prepare_city_service(&mut self) {
        let due = self
            .city
            .as_mut()
            .unwrap()
            .due
            .remove(&self.tick)
            .unwrap_or_default();
        for link in due {
            let head = self.heads[link as usize];
            if head != NONE && self.eligible(head, link as usize) {
                self.city.as_mut().unwrap().work.insert(link);
            }
        }
        let work: Vec<_> = self.city.as_ref().unwrap().work.iter().copied().collect();
        let mut prepared = 0;
        for link in work {
            let i = link as usize;
            let mut packet = self.heads[i];
            let eligible = packet != NONE && self.eligible(packet, i);
            let mut control = 0.0;
            // Sending availability is an existential query. Once one eligible
            // movement/completion is enabled, scanning the rest cannot change it.
            while packet != NONE && self.eligible(packet, i) {
                let down = self.downstream(packet);
                if down == NONE || self.discharge_signal(link, down).unwrap_or(true) {
                    control = 1.0;
                    break;
                }
                packet = self.packets[packet as usize].next;
            }
            let p = &mut self.physics[i];
            p.sending_in = p.sending_out;
            p.sending_integer = 0;
            if eligible {
                prepared += 1;
                let available = p.sending_in + (p.sending_rate * control) * 1.0;
                p.sending_integer = available.floor() as u32;
                p.sending_out = available - available.floor();
            }
        }
        let city = self.city.as_mut().unwrap();
        city.active_receiving.clear();
        city.prepared_sending = prepared;
        if self.corrected() {
            // Corrected receiving has an eager, independently specified temporal
            // recurrence. Sparse sending remains an execution optimization only.
            for (i, p) in self.physics.iter_mut().enumerate() {
                p.receiving_in = p.receiving_out;
                p.receiving_integer = p.receiving_in.floor() as u32;
                self.city.as_mut().unwrap().active_receiving.push(i);
            }
        }
    }

    pub(super) fn prepare_city_receiving(&mut self, link: usize) {
        let city = self.city.as_mut().unwrap();
        let skipped = self.tick.saturating_sub(city.last_receiving[link] + 1);
        let p = &mut self.physics[link];
        let mut carry = p.receiving_out;
        if skipped > 0 {
            carry = (carry + skipped as f64 * p.receiving_rate).min(p.receiving_rate.ceil() + 1.0);
        }
        p.receiving_in = carry;
        p.receiving_out = carry;
        p.receiving_integer = carry.floor() as u32;
        city.active_receiving.push(link);
    }

    pub(super) fn finish_city_receiving(&mut self) -> Result<(), &'static str> {
        let city = self.city.as_mut().unwrap();
        for &i in &city.active_receiving {
            let p = &mut self.physics[i];
            if self.accepted[i] > p.receiving_integer {
                return Err("flow exceeded receiving credit");
            }
            p.receiving_out = (p.receiving_in + p.receiving_rate - self.accepted[i] as f64)
                .min(p.receiving_rate.ceil() + 1.0);
            city.last_receiving[i] = self.tick;
        }
        Ok(())
    }

    pub(super) fn materialize_city_receiving(&mut self) -> Result<(), &'static str> {
        if self.read_only || self.failed {
            return Err("city materialization rejected");
        }
        let city = self.city.as_mut().ok_or("city mode is not enabled")?;
        for (i, p) in self.physics.iter_mut().enumerate() {
            let elapsed = self.tick - city.last_receiving[i];
            if elapsed > 0 {
                p.receiving_out = (p.receiving_out + elapsed as f64 * p.receiving_rate)
                    .min(p.receiving_rate.ceil() + 1.0);
                city.last_receiving[i] = self.tick;
            }
        }
        Ok(())
    }
}

/// # Safety
/// The engine must be a live unique handle.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_city_configure(e: *mut Engine) -> i32 {
    unsafe { mutate(e, |e| e.configure_city()) }
}

/// # Safety
/// The engine must be a live unique handle.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_city_materialize(e: *mut Engine) -> i32 {
    unsafe { mutate(e, |e| e.materialize_city_receiving()) }
}

/// # Safety
/// Live handle and a non-null aligned writable output pointer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_city_summary(e: *mut Engine, out: *mut CitySummary) -> i32 {
    unsafe {
        mutate(e, |e| {
            if out.is_null() {
                return Err("null city summary output");
            }
            let city = e.city.as_ref().ok_or("city mode is not enabled")?;
            out.write(city.summary);
            Ok(())
        })
    }
}
