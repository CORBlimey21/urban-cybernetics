"""Small provider-independent, immutable evidence contracts."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path

UNITS = {"vehicle_count": "vehicles", "speed": "m/s", "occupancy": "fraction"}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def aware(value: str) -> datetime:
    d = datetime.fromisoformat(value)
    if d.utcoffset() is None:
        raise ValueError("Measurement times require an explicit UTC offset")
    return d


@dataclass(frozen=True, slots=True)
class Station:
    station_key: str
    original_id: str
    namespace: str
    latitude: float
    longitude: float
    road: str
    direction: str
    lane_type: str
    lanes: int | None
    name: str
    source_id: str
    metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "metadata", tuple(tuple(p) for p in self.metadata))
        if self.station_key != f"{self.namespace}:{self.original_id}" or not self.original_id:
            raise ValueError("Station keys must preserve a namespaced original identifier")
        if not math.isfinite(self.latitude) or not -90 <= self.latitude <= 90 or not math.isfinite(self.longitude) or not -180 <= self.longitude <= 180:
            raise ValueError("Invalid station location")
        if self.lanes is not None and (type(self.lanes) is not int or self.lanes <= 0):
            raise ValueError("Invalid station lane count")


@dataclass(frozen=True, slots=True)
class Measurement:
    station_key: str
    start: str
    end: str
    metric: str
    value: float | None
    unit: str
    source_id: str
    source_row: str
    original_value: str
    original_unit: str
    observed_percent: float | None
    quality: tuple[str, ...]
    classification: str = "field_derived"
    quality_indicators: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "quality", tuple(self.quality))
        object.__setattr__(self, "quality_indicators", tuple(tuple(p) for p in self.quality_indicators))
        if aware(self.end) <= aware(self.start):
            raise ValueError("Invalid measurement interval")
        if UNITS.get(self.metric) != self.unit:
            raise ValueError("Unsupported metric/unit combination")
        if self.value is not None and (not math.isfinite(self.value) or self.value < 0 or (self.metric == "occupancy" and self.value > 1)):
            raise ValueError("Invalid measurement value")
        if self.observed_percent is not None and (not math.isfinite(self.observed_percent) or not 0 <= self.observed_percent <= 100):
            raise ValueError("Invalid observation percentage")
        if self.classification not in {"field_derived", "simulator_output", "unresolved"}:
            raise ValueError("Unknown measurement provenance class")

    @property
    def measurement_id(self):
        return digest(asdict(self))

    def payload(self):
        return {**asdict(self), "measurement_id": self.measurement_id}

    @property
    def usable_count(self):
        return (self.metric == "vehicle_count" and self.value is not None
                and self.observed_percent == 100 and not self.quality
                and self.classification == "field_derived")


@dataclass(frozen=True, slots=True)
class DetectorMapping:
    station_key: str
    topology_hash: str
    link_id: str
    boundary: str
    status: str
    evidence: str
    lane_scope: str
    location_semantics: str

    def __post_init__(self):
        if self.boundary not in {"LINK_ENTRY", "LINK_EXIT"}:
            raise ValueError("Only explicitly located count cross-sections are supported")
        if self.status not in {"verified", "provisional", "unmapped"}:
            raise ValueError("Unknown mapping status")
        if not all((self.station_key, self.topology_hash, self.link_id, self.evidence, self.lane_scope, self.location_semantics)):
            raise ValueError("Mapping requires topology, location, lane and evidence declarations")


def assert_disjoint_roles(roles: dict[str, set[str]]):
    """A field sample cannot be both forcing/calibration and held-out evidence."""
    names = list(roles)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if roles[a] & roles[b]:
                raise ValueError(f"Measurement roles overlap: {a}, {b}")


def assert_disjoint_measurement_roles(roles: dict[str, tuple[Measurement, ...]]):
    """Also catch the same station/period copied through another source file.

    Hashes identify records, not independence. Provider derivatives of the same
    VDS interval must not cross the forcing/calibration/evaluation boundary.
    """
    assert_disjoint_roles({role: {(m.station_key, aware(m.start), aware(m.end), m.metric) for m in records} for role, records in roles.items()})
