# SPDX-License-Identifier: MPL-2.0
"""Opt-in, bounded discharge clock for uncontrolled sub-unit link service."""

from __future__ import annotations

from urban_cybernetics.core import EventType
from urban_cybernetics.extensions.city_scale_v2 import CityScaleV2LoadingEngine
from urban_cybernetics.extensions.gate_aware_fractional_service import (
    ConstantServiceRateMultiplier,
    GateAwareFractionalServiceLoadingEngine,
)
from urban_cybernetics.loading.engine import LoadingEngine


BOUNDED_OPEN_SENDING_POLICY = "uc.bounded-open-sending.v1"


class BoundedOpenSendingMixin:
    """A one-packet allowance on statically uncontrolled links.

    All controlled movements share the existing V2 fractional phase. A
    governance closure removes the open-link allowance for the entire sending
    domain until the last closure is lifted.
    """

    sending_policy_id = BOUNDED_OPEN_SENDING_POLICY

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self._uses_parity_sending() or type(self.service_rate_multiplier_provider) is not ConstantServiceRateMultiplier:
            raise ValueError("bounded open sending requires the constant-rate parity loader")
        self._open_rates = {
            link: rate for link, rate in self.effective_rate_service_config.capacity_by_link.items()
            if 0 < rate < 1
        }
        for node in self.nodes.values():
            junction = node.junction_spec
            for move in junction.movement_specs:
                if (move.signal_group_id is not None or move.conflict_resource_ids
                        or junction.lane_group_ids_by_movement_id[move.movement_id]):
                    self._open_rates.pop(move.upstream_link_id, None)
        self._open_clock = dict.fromkeys(self._open_rates, (0, 1.0))
        self._open_exposed: dict[str, float] = {}

    def set_movement_governance_open(self, node_id, movement_id, is_open):
        super().set_movement_governance_open(node_id, movement_id, is_open)
        junction = self.nodes[node_id].junction_spec
        link = junction.movement_by_id[movement_id].upstream_link_id
        if link not in self._open_rates:
            return
        if not is_open:
            if self._open_clock.pop(link, None) is not None:
                self._parity_sending_capacity_carry_by_link_id[link] = 0.0
        elif link not in self._open_clock:
            closed = self._closed_movement_ids_by_node_id[node_id]
            if not any(junction.movement_by_id[m].upstream_link_id == link for m in closed):
                # Restart with only the fractional phase earned by other open
                # movements during governance. No accrual during closure.
                phase = self._parity_sending_capacity_carry_by_link_id[link]
                self._open_clock[link] = (self.current_tick, phase)

    def _gate_aware_movement_state(self, link_id, movement_id):
        if link_id in self._open_clock:
            return "uncontrolled"
        node = self._node_by_incoming_link_id.get(link_id)
        if node is not None:
            if movement_id in self._closed_movement_ids_by_node_id.get(node.node_id, ()):
                return "red"
            junction = node.junction_spec
            movement = junction.movement_by_id.get(movement_id)
            if movement is not None:
                for resources, overrides, defaults in (
                    (movement.conflict_resource_ids, self._conflict_resource_capacity_by_node_id,
                     junction.conflict_resource_capacity_by_id),
                    (junction.lane_group_ids_by_movement_id[movement_id], self._lane_group_capacity_by_node_id,
                     junction.lane_group_capacity_by_id),
                ):
                    if resources:
                        runtime = overrides.get(node.node_id, {})
                        if any(runtime.get(r, defaults.get(r, 1)) == 0 for r in resources):
                            return "red"
        return super()._gate_aware_movement_state(link_id, movement_id)

    def _prepare_parity_sending_capacity_for_tick(self):
        self._open_exposed.clear()
        super()._prepare_parity_sending_capacity_for_tick()
        tick = self.current_tick
        for link, prepared in self._prepared_effective_rate_sending_by_link.items():
            state = self._open_clock.get(link)
            if state is None or not prepared.context.relevant_packet_ids:
                continue
            last, balance = state
            rate = self._open_rates[link]
            available = min(1.0, balance + (tick - last - 1) * rate) + rate
            # Snap roundoff immediately below a packet. The tolerance is
            # bounded relative to the rate, including very small rates.
            if 1.0 - min(1e-15, rate * 1e-8) <= available < 1.0:
                available = 1.0
            slots = int(available >= 1.0)
            self._parity_sending_integer_capacity_by_link_id[link] = slots
            self._open_clock[link] = (tick, min(1.0, available))
            if slots:
                self._open_exposed[link] = available

    def _apply_event_to_materialised_views(self, event):
        super()._apply_event_to_materialised_views(event)
        if event.event_type == EventType.LINK_EXIT:
            link = event.entity_id
            available = self._open_exposed.pop(link, None)
            if available is not None:
                self._open_clock[link] = (event.physical_tick, available - 1.0)

    def step(self):
        try:
            super().step()
        finally:
            # An external cancellation at the same boundary tick is not service.
            self._open_exposed.clear()

    def parity_link_sending_trace(self, *args, **kwargs):
        raise NotImplementedError("the historical fractional trace does not describe bounded open sending; use link_sending_view")


class _V2SummaryLoadingEngine(GateAwareFractionalServiceLoadingEngine):
    def step(self):
        # Legacy per-tick evidence reports all whole opportunities as expired.
        LoadingEngine.step(self)


class BoundedOpenSendingLoadingEngine(BoundedOpenSendingMixin, _V2SummaryLoadingEngine):
    """Bounded open sending with the standard parity loading engine."""


class BoundedOpenSendingCityEngine(BoundedOpenSendingMixin, CityScaleV2LoadingEngine):
    """Bounded open sending using the existing sparse eligibility frontier."""
