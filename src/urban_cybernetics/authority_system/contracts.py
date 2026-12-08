# SPDX-License-Identifier: MPL-2.0
"""Versioned input boundary shared by headless experiments and the workbench."""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = "uc.authority-run.v2.1"
SEMANTICS = "ltm_corrected_v1"


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True, allow_inf_nan=False)


class MeasurementChannel(Contract):
    channel_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    kind: Literal["boundary_counts", "probe_traversals", "navigation"]
    link_ids: tuple[str, ...] | None = None
    period_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)
    window_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)
    publication_delay_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    jitter_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    dropout_probability: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    fault: Literal["none", "flagged_unavailable"] = "none"
    count_error_bound: int = Field(default=0, strict=True, ge=0, le=100)
    correlation_group: str | None = None
    probe_owner: str | None = None
    penetration: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)
    population_key: str = "fleet-v1"


class PerceptionConfig(Contract):
    channel_ids: tuple[str, ...] = ()
    update_period_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)
    maximum_lateness_seconds: float = Field(default=60, ge=0, allow_inf_nan=False)
    history_id: str | None = None
    initial_stock: Literal["declared_empty", "unknown"] = "declared_empty"


class HistoricalLink(Contract):
    link_id: str
    completed_samples: int = Field(ge=0)
    censored_samples: int = Field(ge=0)
    median_seconds: float | None
    mad_seconds: float | None
    p10_seconds: float | None
    p90_seconds: float | None
    mean_stock: float = Field(ge=0)
    entries_per_second: float = Field(ge=0)
    exits_per_second: float = Field(ge=0)

    @model_validator(mode="after")
    def descriptive_samples(self):
        values=(self.median_seconds,self.mad_seconds,self.p10_seconds,self.p90_seconds)
        if self.completed_samples == 0 and any(v is not None for v in values):
            raise ValueError("History without completed traversals cannot report quantiles")
        if self.completed_samples and (any(v is None or v < 0 for v in values) or self.p10_seconds > self.p90_seconds):
            raise ValueError("Invalid historical traversal summaries")
        return self


class HistoricalSource(Contract):
    record_hash: str
    exogenous_hash: str
    configuration_hash: str
    execution_hash: str
    seed: int
    horizon_seconds: float
    policies: tuple[tuple[str,str], ...]
    classification: str


class HistoricalCorpus(Contract):
    schema_version: Literal["uc.authority-history.v1"] = "uc.authority-history.v1"
    history_id: str
    split: Literal["train", "calibration", "test"]
    available_tick: int = Field(default=0, strict=True, ge=0)
    source_records: tuple[str, ...]
    source_exogenous_hashes: tuple[str, ...]
    source_manifests: tuple[HistoricalSource, ...]
    physical_input_hash: str
    provenance: str
    links: tuple[HistoricalLink, ...]
    content_hash: str


class AuthorityConfig(Contract):
    authority_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_-]+$")
    policy: Literal["fixed", "private_occupancy", "cooperative_stock"] = "private_occupancy"
    receipt_delay_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    publication_delay_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    observation_period_seconds: float = Field(default=1, gt=0, allow_inf_nan=False)
    advice_period_seconds: float = Field(default=1, gt=0, allow_inf_nan=False)
    phase_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    occupancy_gain_seconds: float = Field(default=2, ge=0, allow_inf_nan=False)
    sacrifice_cap_seconds: float = Field(default=4, ge=0, allow_inf_nan=False)
    visible_link_ids: tuple[str, ...] | None = None
    perception: PerceptionConfig | None = None

    @model_validator(mode="after")
    def unique_coverage(self):
        if self.visible_link_ids is not None and len(set(self.visible_link_ids)) != len(self.visible_link_ids):
            raise ValueError("coverage contains duplicate directed links")
        return self


class RunConfig(Contract):
    schema_version: Literal["uc.authority-run.v2.0", "uc.authority-run.v2.1"] = SCHEMA
    semantic_profile: Literal["ltm_corrected_v1"] = SEMANTICS
    scenario: Literal["e001-synthetic", "e001-cork", "cork-full"] = "e001-synthetic"
    seed: int = Field(default=20261030, strict=True, ge=0)
    horizon_seconds: float = Field(default=240, gt=0, allow_inf_nan=False)
    authorities: tuple[AuthorityConfig, ...] = (
        AuthorityConfig(authority_id="A"),
        AuthorityConfig(authority_id="B", receipt_delay_seconds=4),
    )
    # Full-city demand controls. E001 fixtures deliberately retain their exact requests.
    packet_count: int = Field(default=4000, strict=True, gt=0)
    maximum_od_pairs: int = Field(default=256, strict=True, gt=0)
    loading_window_seconds: float = Field(default=300, gt=0, allow_inf_nan=False)
    warmup_seconds: float = Field(default=40, ge=0, allow_inf_nan=False)
    habitual_fraction: float = Field(default=.2, ge=0, le=1, allow_inf_nan=False)
    candidate_count: int = Field(default=3, strict=True, ge=1, le=12)
    measurement_channels: tuple[MeasurementChannel, ...] = ()
    historical_catalog: tuple[HistoricalCorpus, ...] = ()

    @model_validator(mode="after")
    def validate_clock_and_ownership(self):
        ids = [a.authority_id for a in self.authorities]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("authorities require independent unique identities")
        if self.scenario.startswith("e001-") and set(ids) != {"A", "B"}:
            raise ValueError("E001 fixture ownership is fixed to A/B")
        dt = 1.0 if self.scenario == "e001-synthetic" else .04
        channels = {c.channel_id: c for c in self.measurement_channels}
        if len(channels) != len(self.measurement_channels):
            raise ValueError("Duplicate measurement channel identity")
        if self.schema_version.endswith("v2.0") and (channels or self.historical_catalog or any(a.perception for a in self.authorities)):
            raise ValueError("Perception requires the v2.1 configuration schema")
        history_ids = [h.history_id for h in self.historical_catalog]
        if len(set(history_ids)) != len(history_ids):
            raise ValueError("Duplicate historical dataset identity")
        splits = {}
        for h in self.historical_catalog:
            if digest(h.model_dump(mode="json", exclude={"content_hash"})) != h.content_hash:
                raise ValueError("Historical corpus content hash mismatch")
            for source in (*h.source_records,*h.source_exogenous_hashes):
                if source in splits and splits[source] != h.split:
                    raise ValueError("Historical train/calibration/test sources overlap")
                splits[source] = h.split
        for c in self.measurement_channels:
            for name in ("period_seconds", "window_seconds", "publication_delay_seconds", "jitter_seconds"):
                ticks(getattr(c, name), dt)
            if c.link_ids is not None and len(set(c.link_ids)) != len(c.link_ids):
                raise ValueError("Duplicate sensor coverage link")
            if c.probe_owner is not None and c.probe_owner not in ids:
                raise ValueError("Unknown probe fleet owner")
            if c.kind != "boundary_counts" and c.count_error_bound:
                raise ValueError("Count error does not apply to probe reports")
        groups = {}
        for c in self.measurement_channels:
            if c.correlation_group:
                upstream = c.model_dump(exclude={"channel_id","publication_delay_seconds","jitter_seconds"})
                if c.correlation_group in groups and groups[c.correlation_group] != upstream:
                    raise ValueError("Copies of a correlated feed must share operator, population, coverage and noise")
                groups[c.correlation_group] = upstream
        for a in self.authorities:
            for name in ("receipt_delay_seconds", "publication_delay_seconds", "observation_period_seconds", "advice_period_seconds", "phase_seconds"):
                ticks(getattr(a, name), dt)
            if a.perception:
                p = a.perception
                if len(set(p.channel_ids)) != len(p.channel_ids) or not set(p.channel_ids).issubset(channels):
                    raise ValueError("Unknown or duplicate subscribed measurement channel")
                ticks(p.update_period_seconds, dt)
                ticks(p.maximum_lateness_seconds, dt)
                if p.history_id is not None and p.history_id not in history_ids:
                    raise ValueError("Unknown private historical corpus")
        ticks(self.horizon_seconds, dt)
        if self.scenario == "cork-full":
            ticks(self.loading_window_seconds, dt)
            ticks(self.warmup_seconds, dt)
            if self.horizon_seconds <= self.warmup_seconds + self.loading_window_seconds:
                raise ValueError("horizon must include the full declared city loading window")
        return self


def ticks(seconds: float, dt: float) -> int:
    value = round(seconds / dt)
    if abs(value * dt - seconds) > 1e-8:
        raise ValueError(f"{seconds} seconds is not on the {dt}-second physical grid")
    return value


def presets() -> dict[str, dict]:
    base = RunConfig()
    cork = RunConfig(scenario="e001-cork", horizon_seconds=600, authorities=(
        AuthorityConfig(authority_id="A"),
        AuthorityConfig(authority_id="B", receipt_delay_seconds=5),
    ))
    city = RunConfig(scenario="cork-full", horizon_seconds=1800, authorities=(
        AuthorityConfig(authority_id="A", observation_period_seconds=10),
        AuthorityConfig(authority_id="B", observation_period_seconds=10, receipt_delay_seconds=10),
    ))
    result = {name: cfg.model_dump(mode="json") for name, cfg in (("e001-synthetic", base), ("e001-cork", cork), ("cork-full", city))}
    for name, cfg in (("phase1-synthetic",base),("phase1-cork",cork),("phase1-cork-full",city)):
        period = 20 if cfg.scenario == "cork-full" else 4
        channels = (MeasurementChannel(channel_id="public-counts",kind="boundary_counts",period_seconds=period,window_seconds=period,
                        link_ids=("O","T") if cfg.scenario == "e001-synthetic" else None),
                    MeasurementChannel(channel_id="A-probes",kind="probe_traversals",probe_owner="A",penetration=.4,period_seconds=period,window_seconds=period,publication_delay_seconds=1,jitter_seconds=period),
                    MeasurementChannel(channel_id="B-probes",kind="probe_traversals",probe_owner="B",penetration=.2,period_seconds=period,window_seconds=period,publication_delay_seconds=2,jitter_seconds=period),
                    MeasurementChannel(channel_id="A-navigation",kind="navigation",probe_owner="A",penetration=.4,period_seconds=period,window_seconds=period))
        authorities = tuple(a.model_copy(update={"perception":PerceptionConfig(channel_ids=("public-counts",f"{a.authority_id}-probes",*(('A-navigation',) if a.authority_id=='A' else ())),update_period_seconds=period)}) for a in cfg.authorities)
        result[name] = cfg.model_copy(update={"authorities":authorities,"measurement_channels":channels}).model_dump(mode="json")
    return result
