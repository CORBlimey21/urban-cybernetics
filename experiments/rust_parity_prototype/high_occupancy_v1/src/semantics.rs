// SPDX-License-Identifier: MPL-2.0
//! Scientific identity is distinct from service/evidence/execution mode.
use super::*;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum SemanticProfile {
    PythonV1Compat = 0,
    LtmCorrectedV1 = 1,
}

impl Engine {
    pub(super) fn select_semantics(&mut self, profile: u32) -> Result<(), &'static str> {
        if self.semantic_locked || self.started || self.read_only || !self.events.is_empty() {
            return Err("semantic profile is immutable once selected or execution begins");
        }
        self.semantic_profile = match profile {
            0 => SemanticProfile::PythonV1Compat,
            1 => SemanticProfile::LtmCorrectedV1,
            _ => return Err("unknown semantic profile"),
        };
        self.semantic_locked = true;
        Ok(())
    }

    pub(super) fn corrected(&self) -> bool {
        self.semantic_profile == SemanticProfile::LtmCorrectedV1
    }

    pub(super) fn remove_corrected_queue_member(
        &mut self,
        p: u32,
        link: usize,
    ) -> Result<(), &'static str> {
        if self.packets[p as usize].queued == 0 {
            return Err("queue exit lacks membership");
        }
        let mut ahead = self.queue_heads[link];
        let boundary = self.route_at(p).boundary;
        let movement = self.movement_by_boundary[boundary as usize];
        let node = self.node_by_upstream[link];
        let partial = node != NONE && self.nodes[node as usize].partial;
        while ahead != p {
            if ahead == NONE || !partial {
                return Err("queue exit violates strict FIFO membership order");
            }
            let other = self.route_at(ahead).boundary;
            let other = if other == NONE {
                NONE
            } else {
                self.movement_by_boundary[other as usize]
            };
            if movement == NONE || other == NONE || self.coupled(movement, other) {
                return Err("queue exit bypasses a coupled movement");
            }
            ahead = self.packets[ahead as usize].queue_next;
        }
        let previous = self.packets[p as usize].queue_previous;
        let next = self.packets[p as usize].queue_next;
        if previous == NONE {
            self.queue_heads[link] = next;
        } else {
            self.packets[previous as usize].queue_next = next;
        }
        if next == NONE {
            self.queue_tails[link] = previous;
        } else {
            self.packets[next as usize].queue_previous = previous;
        }
        self.packets[p as usize].queue_previous = NONE;
        self.packets[p as usize].queue_next = NONE;
        self.packets[p as usize].queued = 0;
        self.boundary_queued[boundary as usize] -= 1;
        Ok(())
    }
}

/// # Safety
/// Live unique engine handle, before execution. Selection is one-shot.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_select_semantics(e: *mut Engine, profile: u32) -> i32 {
    unsafe { mutate(e, |e| e.select_semantics(profile)) }
}

/// # Safety
/// Live readable engine handle, no concurrent mutation. NONE denotes invalid handle.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_semantic_profile(e: *const Engine) -> u32 {
    unsafe { e.as_ref() }.map_or(NONE, |e| e.semantic_profile as u32)
}

/// # Safety
/// Live readable handle, no concurrent mutation. Returned ID has static lifetime.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pp_semantic_profile_id(e: *const Engine) -> *const std::os::raw::c_char {
    match unsafe { e.as_ref() }.map(|e| e.semantic_profile) {
        Some(SemanticProfile::PythonV1Compat) => c"python_v1_compat".as_ptr(),
        Some(SemanticProfile::LtmCorrectedV1) => c"ltm_corrected_v1".as_ptr(),
        None => ptr::null(),
    }
}
