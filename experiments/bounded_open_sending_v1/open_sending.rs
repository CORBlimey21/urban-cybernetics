// SPDX-License-Identifier: MPL-2.0
use super::*;

/// One saved packet on an uncontrolled link with a positive sub-unit rate.
#[derive(Default)]
pub(super) struct OpenSendingClock {
    enabled: bool,
    last: u64,
    balance: f64,
    exposed: f64,
}

impl Engine {
    fn enable_bounded_open_sending(&mut self) -> Result<(), &'static str> {
        if self.started
            || self.read_only
            || !self.open_sending.is_empty()
            || !self.gate_aware_service
            || self.readiness_enabled
        {
            return Err("bounded open sending requires unstarted constant-rate V2");
        }
        self.open_sending = (0..self.links.len())
            .map(|link| {
                let enabled = self.uses_open_sending_clock(link);
                OpenSendingClock {
                    enabled,
                    balance: if enabled { 1.0 } else { 0.0 },
                    ..OpenSendingClock::default()
                }
            })
            .collect();
        Ok(())
    }

    pub(super) fn sync_open_sending_control(&mut self, link: usize) {
        if self.open_sending.is_empty() {
            return;
        }
        let enabled = self.uses_open_sending_clock(link);
        let clock = &mut self.open_sending[link];
        if clock.enabled != enabled {
            let physics = &mut self.physics[link];
            // On reopening preserve only the V2 phase earned by other allowed
            // movements while the link's open clock was disabled.
            let balance = if enabled { physics.sending_out } else { 0.0 };
            *clock = OpenSendingClock {
                enabled,
                last: self.tick,
                balance,
                exposed: 0.0,
            };
            if !enabled {
                physics.sending_out = 0.0;
            }
        }
    }

    pub(super) fn prepare_open_sending(&mut self, link: usize, eligible: bool) {
        let Some(clock) = self.open_sending.get_mut(link) else {
            return;
        };
        if !clock.enabled || !eligible {
            return;
        }
        let physics = &mut self.physics[link];
        let rate = physics.sending_rate;
        let skipped = self.tick - clock.last - 1;
        let mut available = (clock.balance + skipped as f64 * rate).min(1.0) + rate;
        if available >= 1.0 - 1e-15_f64.min(rate * 1e-8) && available < 1.0 {
            available = 1.0;
        }
        physics.sending_integer = u32::from(available >= 1.0);
        clock.last = self.tick;
        clock.balance = available.min(1.0);
        clock.exposed = available;
    }

    pub(super) fn consume_open_sending(&mut self, link: usize) {
        if let Some(clock) = self.open_sending.get_mut(link)
            && clock.enabled
            && clock.last == self.tick
            && clock.exposed >= 1.0
        {
            clock.balance = clock.exposed - 1.0;
            clock.exposed = 0.0;
        }
    }
}

/// # Safety
/// The handle must be live and uniquely accessible before stepping.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_enable_bounded_open_sending(e: *mut Engine) -> i32 {
    unsafe { mutate(e, |engine| engine.enable_bounded_open_sending()) }
}

/// # Safety
/// The handle must be live and readable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_sending_policy_id(e: *const Engine) -> *const std::os::raw::c_char {
    match unsafe { e.as_ref() } {
        Some(engine) if !engine.open_sending.is_empty() => c"uc.bounded-open-sending.v1".as_ptr(),
        Some(_) => c"legacy".as_ptr(),
        None => ptr::null(),
    }
}
