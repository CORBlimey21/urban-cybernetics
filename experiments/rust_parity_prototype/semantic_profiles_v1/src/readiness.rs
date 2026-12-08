// SPDX-License-Identifier: MPL-2.0
//! Exponential V3 interval dynamics, recording decisions and numerical summaries.
//! Ordinary operation order mirrors the reference, including cancellation in
//! 1-exp(-dt/tau); do not replace it with expm1 or fused arithmetic for parity.
use super::*;

#[derive(Clone, Copy)]
pub(super) struct Transition {
    pub tick: u64,
    pub mode: u32,
    pub eligible: u32,
    pub opening: f64,
    pub mean: f64,
    pub closing: f64,
    pub control: f64,
}
#[derive(Default)]
pub(super) struct Aggregate {
    active: bool,
    green: u64,
    red: u64,
    idle: u64,
    whole: u64,
    consumed: u64,
    expired: u64,
    sum_green: f64,
    nominal: f64,
    effective: f64,
    lost: f64,
    minimum: f64,
    pub restarts: Vec<f64>,
}
pub(super) struct ReadinessLink {
    controlled: bool,
    current: f64,
    green_decay: f64,
    green_integral: f64,
    red_decay: f64,
    red_integral: f64,
    pub transition: Option<Transition>,
    last_recorded_mode: Option<u32>,
    aggregate: Aggregate,
}
#[repr(C)]
#[derive(Clone, Copy)]
pub struct ReadinessRecord {
    pub tick: u64,
    pub link: u32,
    pub mode: u32,
    pub controlled: u32,
    pub eligible: u32,
    pub retained: u32,
    pub service_record: u32,
    pub opening: f64,
    pub mean: f64,
    pub closing: f64,
    pub control: f64,
}
#[repr(C)]
#[derive(Default)]
pub struct ReadinessState {
    pub controlled: u32,
    pub mode: u32,
    pub eligible: u32,
    pub has_transition: u32,
    pub tick: u64,
    pub current: f64,
    pub green_decay: f64,
    pub green_integral: f64,
    pub red_decay: f64,
    pub red_integral: f64,
    pub opening: f64,
    pub mean: f64,
    pub closing: f64,
    pub control: f64,
}
#[repr(C)]
#[derive(Default)]
pub struct ReadinessAggregate {
    pub green: u64,
    pub red: u64,
    pub idle: u64,
    pub whole: u64,
    pub consumed: u64,
    pub expired: u64,
    pub sum_green: f64,
    pub nominal: f64,
    pub effective: f64,
    pub lost: f64,
    pub minimum: f64,
    pub mean_green: f64,
    pub active: u32,
    pub previous_mode: u32,
}
fn bound(value: f64) -> f64 {
    value.clamp(0.0, 1.0)
}

impl Engine {
    pub(super) fn configure_readiness(
        &mut self,
        link: u32,
        dt: f64,
        tg: f64,
        tr: f64,
        initial: f64,
        controlled: bool,
    ) -> Result<(), &'static str> {
        if self.started
            || self.read_only
            || !self.readiness_enabled
            || link as usize >= self.links.len()
            || !dt.is_finite()
            || dt <= 0.0
            || !tg.is_finite()
            || tg <= 0.0
            || !tr.is_finite()
            || !(tr == -1.0 || tr > 0.0)
            || !initial.is_finite()
            || !(0.0..=1.0).contains(&initial)
        {
            return Err("invalid readiness configuration");
        }
        let green_decay = (-dt / tg).exp();
        let green_integral = tg / dt * (1.0 - green_decay);
        let (red_decay, red_integral) = if tr == -1.0 {
            (1.0, 1.0)
        } else {
            let decay = (-dt / tr).exp();
            (decay, tr / dt * (1.0 - decay))
        };
        if !green_integral.is_finite() || !red_integral.is_finite() {
            return Err("nonfinite readiness coefficients are unsupported");
        }
        self.readiness[link as usize] = Some(ReadinessLink {
            controlled,
            current: if controlled { initial } else { 1.0 },
            green_decay,
            green_integral,
            red_decay,
            red_integral,
            transition: None,
            last_recorded_mode: None,
            aggregate: Aggregate::default(),
        });
        Ok(())
    }
    pub(super) fn readiness_multiplier(&mut self, link: usize, control: f64, eligible: u32) -> f64 {
        let r = self.readiness[link]
            .as_mut()
            .expect("configured readiness domain");
        let (mode, opening, mean, closing) = if !r.controlled {
            (3, 1.0, 1.0, 1.0)
        } else if eligible == 0 {
            (0, r.current, 1.0, 1.0)
        } else if control == 0.0 {
            (
                1,
                r.current,
                r.current * r.red_integral,
                r.current * r.red_decay,
            )
        } else {
            (
                2,
                r.current,
                1.0 - (1.0 - r.current) * r.green_integral,
                1.0 - (1.0 - r.current) * r.green_decay,
            )
        };
        let mean = bound(mean);
        let closing = bound(closing);
        if r.controlled {
            r.current = closing;
        }
        r.transition = Some(Transition {
            tick: self.tick,
            mode,
            eligible,
            opening,
            mean,
            closing,
            control,
        });
        mean
    }
    pub(super) fn finish_readiness(&mut self, link: usize, service_index: usize) {
        let sending = self.service_records[service_index];
        let r = self.readiness[link]
            .as_mut()
            .expect("configured readiness domain");
        let t = r.transition.expect("prepared readiness transition");
        let checkpoint = self.tick == 1 || self.tick.is_multiple_of(self.readiness_checkpoint);
        let activity = sending.whole > 0 || sending.consumed > 0 || sending.expired > 0;
        let changed = r.controlled && r.last_recorded_mode != Some(t.mode);
        let retain = match self.readiness_recording_mode {
            0 => true,
            1 => checkpoint || activity || changed,
            _ => false,
        };
        self.service_retained[service_index] = retain;
        self.service_retained[service_index + 1] = retain;
        self.readiness_records.push(ReadinessRecord {
            tick: self.tick,
            link: link as u32,
            mode: t.mode,
            controlled: u32::from(r.controlled),
            eligible: t.eligible,
            retained: u32::from(retain),
            service_record: service_index as u32,
            opening: t.opening,
            mean: t.mean,
            closing: t.closing,
            control: t.control,
        });
        self.logical_record_count += 2 + u64::from(r.controlled);
        if retain {
            self.retained_record_count += 2 + u64::from(r.controlled);
        }
        if !r.controlled {
            return;
        }
        let a = &mut r.aggregate;
        if !a.active {
            a.active = true;
            a.minimum = 1.0;
        }
        match t.mode {
            2 => {
                a.green += 1;
                a.sum_green += t.mean;
                if r.last_recorded_mode == Some(1) {
                    a.restarts.push(t.opening);
                }
            }
            1 => a.red += 1,
            0 => a.idle += 1,
            _ => (),
        }
        let nominal = sending.base * t.control;
        a.nominal += nominal;
        a.effective += sending.effective;
        a.lost += nominal - sending.effective;
        a.whole += sending.whole as u64;
        a.consumed += sending.consumed as u64;
        a.expired += sending.expired as u64;
        // Python min retains its first operand on equal values, including signed zero.
        if t.closing < a.minimum {
            a.minimum = t.closing;
        }
        r.last_recorded_mode = Some(t.mode);
    }
    pub(super) fn readiness_state(&self, link: usize) -> Option<ReadinessState> {
        let r = self.readiness.get(link)?.as_ref()?;
        let t = r.transition;
        Some(ReadinessState {
            controlled: u32::from(r.controlled),
            mode: t.map_or(NONE, |t| t.mode),
            eligible: t.map_or(0, |t| t.eligible),
            has_transition: u32::from(t.is_some()),
            tick: t.map_or(0, |t| t.tick),
            current: r.current,
            green_decay: r.green_decay,
            green_integral: r.green_integral,
            red_decay: r.red_decay,
            red_integral: r.red_integral,
            opening: t.map_or(r.current, |t| t.opening),
            mean: t.map_or(1.0, |t| t.mean),
            closing: t.map_or(r.current, |t| t.closing),
            control: t.map_or(0.0, |t| t.control),
        })
    }
    pub(super) fn readiness_aggregate(&self, link: usize) -> Option<ReadinessAggregate> {
        let r = self.readiness.get(link)?.as_ref()?;
        let a = &r.aggregate;
        Some(ReadinessAggregate {
            green: a.green,
            red: a.red,
            idle: a.idle,
            whole: a.whole,
            consumed: a.consumed,
            expired: a.expired,
            sum_green: a.sum_green,
            nominal: a.nominal,
            effective: a.effective,
            lost: a.lost,
            minimum: a.minimum,
            mean_green: if a.green == 0 {
                0.0
            } else {
                a.sum_green / a.green as f64
            },
            active: u32::from(a.active),
            previous_mode: r.last_recorded_mode.unwrap_or(NONE),
        })
    }
    pub(super) fn readiness_restarts(&self, link: usize) -> Option<&[f64]> {
        Some(&self.readiness.get(link)?.as_ref()?.aggregate.restarts)
    }
}
