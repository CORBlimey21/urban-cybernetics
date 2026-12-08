"""Field-count comparison using the established canonical-event sampler."""
from __future__ import annotations

from dataclasses import asdict
from fractions import Fraction
from math import ceil, sqrt

from urban_cybernetics.core import EventType
from urban_cybernetics.observability.observability_engine import ObservabilityEngine
from urban_cybernetics.observability.sensor import SensorConfig
from .model import DetectorMapping, Measurement, aware


def window_ticks(start: str, end: str, origin: str, dt: float):
    """Map field [start,end) onto sampler (left,right], including tick zero."""
    if dt <= 0:
        raise ValueError("Positive physical timestep required")
    anchor = aware(origin)
    left = Fraction(str((aware(start) - anchor).total_seconds())) / Fraction(str(dt))
    right = Fraction(str((aware(end) - anchor).total_seconds())) / Fraction(str(dt))
    if left < 0 or right <= left:
        raise ValueError("Observation outside the simulation time basis")
    return ceil(left) - 1, ceil(right) - 1


def error_metrics(pairs: list[dict]):
    if not pairs:
        return {"n": 0, "mae": None, "rmse": None, "bias": None, "wape": None}
    errors = [p["simulated"] - p["observed"] for p in pairs]
    total = sum(p["observed"] for p in pairs)
    return {"n": len(pairs), "mae": sum(map(abs, errors)) / len(errors),
            "rmse": sqrt(sum(e * e for e in errors) / len(errors)), "bias": sum(errors) / len(errors),
            "wape": sum(map(abs, errors)) / total if total else None}


def compare_counts(*, measurements: tuple[Measurement, ...], mapping: DetectorMapping,
                   topology_hash: str, link_ids: tuple[str, ...], events: tuple,
                   origin: str, dt: float, final_tick: int, role: str,
                   boundary_status: str, provenance_status: str):
    if mapping.topology_hash != topology_hash or mapping.link_id not in link_ids:
        raise ValueError("Detector mapping belongs to another physical topology")
    if role not in {"boundary_forcing", "calibration", "held_out"}:
        raise ValueError("Explicit measurement role required")
    if any(e.sequence_number != i or e.physical_tick > final_tick or e.physical_tick < 0 for i, e in enumerate(events)) or any(a.physical_tick > b.physical_tick for a, b in zip(events, events[1:])):
        raise ValueError("Comparison requires a complete canonical event prefix")
    if any(e.event_type == EventType.CANCELLED for e in events):
        raise ValueError("Cancellation-induced link exits are not roadside crossings; this comparison requires a run without cancellations")
    pairs, excluded, seen = [], [], set()
    for m in measurements:
        if m.station_key != mapping.station_key or m.metric != "vehicle_count":
            continue
        key = (m.start, m.end)
        if key in seen: raise ValueError("Duplicate comparison interval")
        seen.add(key)
        reason = None
        if mapping.status == "unmapped": reason = "detector_location_unmapped"
        if not m.usable_count: reason = "missing_or_unqualified_field_count"
        try: left, right = window_ticks(m.start, m.end, origin, dt)
        except ValueError: reason = "outside_simulation_horizon"
        else:
            if right > final_tick: reason = "incomplete_simulation_interval"
        if reason:
            excluded.append({"measurement_id": m.measurement_id, "reason": reason}); continue
        if right <= left:
            excluded.append({"measurement_id": m.measurement_id, "reason": "interval_smaller_than_timestep"}); continue
        sampler = ObservabilityEngine((SensorConfig(mapping.station_key, mapping.link_id, EventType[mapping.boundary], right - left),))
        frame = sampler.sample(events=events, measurement_tick=right)[0]
        pairs.append({"measurement_id": m.measurement_id, "start": m.start, "end": m.end,
                      "observed": m.value, "simulated": frame.primary_count,
                      "sampler_window": [left, right], "unit": "vehicles"})
    qualified = (mapping.status == "verified" and boundary_status == "closed_and_verified"
                 and provenance_status == "verified_field_export" and role == "held_out")
    return {"mapping": asdict(mapping), "role": role, "pairs": pairs, "excluded": excluded,
            "boundary_status": boundary_status, "provenance_status": provenance_status,
            "diagnostic_metrics": error_metrics(pairs),
            "evaluation_metrics": error_metrics(pairs) if qualified else None,
            "evaluation_status": "qualified" if qualified else "provisional_diagnostic_only",
            "limitations": ["Flow comparison only; roadside speed is not a packet link-traversal speed and loop occupancy is not LTM density.",
                            "Forcing/calibration observations cannot establish independent predictive skill."]}


def count_departures(measurements, *, origin: str, dt: float, route: tuple[str, ...]):
    """Uniform deterministic within-bin disaggregation, explicitly inferred demand.

    Each observed vehicle becomes one unit packet. Missing/imputed bins fail;
    they are never filled with zero. This is admitted count forcing, not a unique
    OD estimate or a measurement of latent demand behind an upstream queue.
    """
    from urban_cybernetics.core import DemandDeclaration
    declarations, seen, station_keys, previous_end = [], set(), set(), None
    for m in sorted(measurements, key=lambda x: (x.start, x.station_key)):
        station_keys.add(m.station_key)
        if len(station_keys) != 1: raise ValueError("One forcing cross-section required")
        if (m.start, m.end) in seen: raise ValueError("Duplicate forcing interval")
        if previous_end is not None and aware(m.start) < previous_end: raise ValueError("Overlapping forcing intervals")
        previous_end = aware(m.end)
        seen.add((m.start, m.end))
        if not m.usable_count or not float(m.value).is_integer():
            raise ValueError("Demand requires fully observed integer vehicle counts")
        left, right = window_ticks(m.start, m.end, origin, dt)
        width, quantity = right - left, int(m.value)
        if width <= 0: raise ValueError("Measurement interval is smaller than the timestep")
        for i in range(quantity):
            tick = left + 1 + (2 * i + 1) * width // (2 * quantity)
            declarations.append(DemandDeclaration(f"field-forcing:{m.measurement_id}:{i}", tick, route))
    return tuple(sorted(declarations, key=lambda d: (d.departure_tick, d.demand_id)))
