"""Reproducible, deliberately provisional I-210 field-data vertical slice.

No SUMO network, demand, trajectories or generated detector output is needed.
The case is a count-driven macroscopic hypothesis, not a validated reconstruction.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
from datetime import timedelta, timezone
import json
from math import cos, radians
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

from urban_cybernetics.config import ACADEMIC_LTM_PARITY_PROFILE_ID
from urban_cybernetics.core import EventType, Link, Node
from urban_cybernetics.loading import LoadingEngine
from urban_cybernetics.topology.canonical import CanonicalNode, CanonicalTopology, CanonicalTopologyLink, TopologySourceMetadata
from urban_cybernetics.visualisation.export import topology_record, packet_records
from urban_cybernetics.visualisation.replay import build_replay_states, resume_replay_from_checkpoint
from .model import Station, Measurement, DetectorMapping, assert_disjoint_roles, assert_disjoint_measurement_roles, digest, file_sha256, aware
from .importers import audit_nchrp, audit_zenodo_speed, read_measurement
from .comparison import compare_counts, count_departures

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CACHE = ROOT / "external/empirical/i210"
DEFAULT_OUTPUT = ROOT / "outputs/empirical/i210"
RUN_ID = "i210-michillinda-vaquero-provisional-v1"
TOPOLOGY_ID = "i210-michillinda-vaquero-hypothesis-v1"
ORIGIN = "2019-05-01T13:00:00-07:00"
DT, HORIZON, WARMUP = 1., 3600, 900
UPSTREAM, DOWNSTREAM = "pems:717659", "pems:773154"
ASSUMPTIONS = (
    "PROVISIONAL I-210 Michillinda to Vaquero mainline hypothesis; no validated empirical study boundary.",
    "External field records never become canonical physical events. Demand is inferred from fully observed upstream counts, uniformly distributed within each five-minute bin; one through-route is a modelling assumption.",
    "Timestamp labels are interpreted as interval starts in America/Los_Angeles; this convention needs confirmation against the original PeMS export.",
    "NCHRP archive is a secondary PeMS-style field export with observed/imputed flags; its original export receipt and complete processing history were not supplied.",
    "Mainline length uses station postmile difference, assuming compatible R postmile reference; not surveyed link geometry. An arbitrary midpoint is only a numerical subdivision.",
    "No EB ramp gore in the open R30.01-R30.40 interval appears in the 2019 census. Colorado onramp at R30.006 is only about 6.4 m upstream of the proposed entry cut by chainage; surveyed cross-sections and lane coverage are needed to verify its exclusion.",
    "ML/HOV lane overlap/exchange, station-to-gore positions and boundary queues remain unresolved. No measured ramp flux is assumed to cross this provisional cordon; that hypothesis is unverified.",
    "Physical speeds, capacities and wave speed are uncalibrated assumptions; no parameters are fitted to the downstream measurements.",
    "Empty initial model, unconstrained terminal receiving and no measured external queue; first 15 minutes are excluded from downstream diagnostic metrics, without claiming that warm-up establishes the actual initial state.",
    "Downstream five-minute counts are held aside from demand and parameter setting, but mapping/boundary/provenance gaps prevent a qualified predictive evaluation.",
    "Roadside speed and loop occupancy are displayed as source measurements; no equivalence to LTM traversal speed, packet stock or density is asserted.",
    "Presentation connects station positions schematically; it is not a surveyed road alignment. SUMO is optional and unused by this executable case.",
)


def write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    temporary.replace(path)


def verify_sources(cache: Path, lock_path: Path, *, normalized: bool = False):
    lock = json.loads(lock_path.read_text())
    for record in lock["sources"]:
        if record.get("required_for_case") and not (normalized and record["source_id"] == "nchrp-may2019"):
            path = cache / record["filename"]
            if not path.is_file() or file_sha256(path) != record["identity"]["sha256"]:
                raise ValueError(f"Pinned external source missing or changed: {path}")
    return lock


def xlsx_rows(path: Path):
    """Read cached cell values for source auditing only; no formula evaluation."""
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        strings = ["".join(e.itertext()) for e in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        for name in sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
            for row in ET.fromstring(z.read(name)).findall(".//s:row", ns):
                values = {}
                for c in row.findall("s:c", ns):
                    v = c.find("s:v", ns)
                    if v is not None:
                        values["".join(x for x in c.attrib["r"] if x.isalpha())] = strings[int(v.text)] if c.attrib.get("t") == "s" else v.text
                yield name + ":" + row.attrib["r"], values


def boundary_audit(stations, cache: Path):
    known = sorted((s for s in stations if s.road == "210" and s.direction == "E"), key=lambda s: float(dict(s.metadata)["absolute_postmile"]))
    ml = [s for s in known if s.lane_type == "ML"]
    candidates = []
    for a, b in zip(ml, ml[1:]):
        low, high = (float(dict(s.metadata)["absolute_postmile"]) for s in (a, b))
        near = [s.station_key for s in known if s.lane_type in {"OR", "FR", "FF"} and low <= float(dict(s.metadata)["absolute_postmile"]) <= high]
        candidates.append({"upstream": a.station_key, "downstream": b.station_key,
                           "distance_by_absolute_postmile_m": (high - low) * 1609.344,
                           "ramp_or_connector_stations_inclusive": near,
                           "status": "provisional_requires_gore_and_lane_scope_review"})
    ramp_records = [{"source_cell_row": row, "values": values} for row, values in xlsx_rows(cache / "caltrans-ramp2019-d7.xlsx")
                    if values.get("D") == "210" and values.get("E") == "R" and 29.7 < float(values.get("F") or 0) < 31.0]
    interior_eb_ramps = [r for r in ramp_records if "EB " in r["values"].get("H", "") and 30.01 < float(r["values"]["F"]) < 30.4]
    if interior_eb_ramps: raise ValueError("Provisional ramp-free hypothesis contradicted by census")
    return {"status": "provisional", "selected_candidate": [UPSTREAM, DOWNSTREAM],
            "candidate_basis": "Adjacent observed mainline cross-sections, smallest census-screened candidate in Arcadia; no EB ramp gore in open R30.01-R30.40; nearest upstream ramp is too close to certify the cut without geometry review.",
            "candidates": candidates, "selected_ramp_census_records": ramp_records,
            "state_postmile_interval": [30.01, 30.4], "prefix": "R", "interior_eastbound_ramp_gore_records": interior_eb_ramps,
            "nearest_upstream_census_ramp": {"state_postmile": 30.006, "description": "EB ON FROM COLORADO BLVD", "distance_to_proposed_cut_by_chainage_m": (30.01 - 30.006) * 1609.344},
            "missing_for_defensible_boundary": [
                "Original PeMS metadata/measurement contract and processing provenance for the selected date.",
                "Reviewed detector cross-section relative to Colorado onramp gore/meter; station coordinates alone do not resolve this.",
                "Verified ML/HOV lane coverage and permitted exchanges; whether any reported counts overlap.",
                "Initial vehicle stock and upstream/ramp queues; downstream supply/bottleneck conditions.",
                "Contemporaneous complete ramp inventory and evidence that no unobserved side access crosses the cordon.",
            ]}


def build_network(inventory: dict, source_hash: str, *, assumptions=ASSUMPTIONS):
    """Declared standard LTM profile with transparent, uncalibrated parameters."""
    up, down = inventory["717659"], inventory["773154"]
    up_pm, down_pm = float(up["state_pm"].removeprefix("R")), float(down["state_pm"].removeprefix("R"))
    midpoint_pm = (up_pm + down_pm) / 2
    specs = (("main-up", "michillinda", "midpoint", (midpoint_pm - up_pm) * 1609.344, int(up["lanes"]), 29., 1800.),
             ("main-down", "midpoint", "vaquero", (down_pm - midpoint_pm) * 1609.344, int(down["lanes"]), 29., 1800.))
    physical, canonical = {}, []
    for lid, u, v, length, lanes, speed, capacity in specs:
        wave = 5.
        kj = capacity * (speed + wave) / (3.6 * speed * wave)
        physical[lid] = Link(lid, length_m=length, lane_count=lanes, free_flow_speed_mps=speed,
                             backward_wave_speed_mps=wave, jam_density_veh_per_km_per_lane=kj,
                             capacity_veh_per_hour_per_lane=capacity, tick_duration_seconds=DT,
                             declared_sending_capacity_per_tick=max(1, int(capacity * lanes / 3600)),
                             declared_receiving_capacity_per_tick=max(1, int(capacity * lanes / 3600)))
        physical[lid].require_parity_physical_parameters()
        canonical.append(CanonicalTopologyLink(lid, u, v, lid, u, v, length, lanes, speed, capacity, kj, wave))
    node = Node("midpoint", ("main-up",), ("main-down",))
    cnodes = tuple(CanonicalNode(n, n, tuple(sorted(l for l, _, v, *_ in specs if v == n)),
                                tuple(sorted(l for l, u, _, *_ in specs if u == n)),
                                movement_specs=node.junction_spec.movement_specs if n == "midpoint" else ())
                   for n in ("michillinda", "midpoint", "vaquero"))
    topology = CanonicalTopology(TOPOLOGY_ID, cnodes, tuple(canonical),
        TopologySourceMetadata("NCHRP field station inventory + Caltrans 2019 ramp census", "station-csv+explicit-hypothesis", "stationData.csv", source_hash), assumptions)
    rates = {lid: l.capacity_veh_per_hour_per_lane * l.lane_count * DT / 3600 for lid, l in physical.items()}
    engine = LoadingEngine(physical, nodes=(node,), model_profile_id=ACADEMIC_LTM_PARITY_PROFILE_ID,
                           parity_sending_capacity_vehicles_per_tick_by_link=rates,
                           parity_receiving_capacity_vehicles_per_tick_by_link=rates)
    profile = {"profile_id": "i210-provisional-triangular-fd-v1", "tick_duration_seconds": DT,
               "classification": "uncalibrated_assumption_profile", "links": [asdict(l) for l in physical.values()],
               "parameter_provenance": {
                   "length_m": "inferred: common-R-prefix station postmile difference times 1609.344, divided at numerical midpoint; no surveyed alignment",
                   "lane_count": "inferred: source-reported endpoint lane counts applied over each half segment; exact lane-transition location unresolved",
                   "free_flow_speed_mps": "assumed 29 m/s; not fitted to field speeds",
                   "capacity_veh_per_hour_per_lane": "assumed 1800 vehicles/hour/lane; not fitted to downstream counts",
                   "backward_wave_speed_mps": "assumed 5 m/s",
                   "jam_density_veh_per_km_per_lane": "derived to satisfy triangular FD: q*(v+w)/(3.6*v*w)",
                   "storage_and_lags": "existing Link physical-parameter resolver; no LA-specific rounding or capacity rules"},
               "assumptions": assumptions}
    return topology, engine, profile


def execute(topology, engine, declarations, *, final_tick: int):
    """Use the existing admission/step/event interfaces; never fabricate events."""
    for demand in declarations: engine.instantiate(demand)
    snapshots = []
    while engine.current_tick < final_tick:
        engine.step()
        if engine.current_tick % 300 == 0:
            snapshots.append({"tick": engine.current_tick, "pending": len(engine.pending_demands),
                              "active": len(engine.packets) - len(engine.completed_packet_ids)})
    engine.check_event_cache_consistency(); engine.check_conservation()
    events = engine.event_log
    packets = packet_records(engine.packets, topology, {})
    zero = build_replay_states(events=(), packets=packets, link_ids=engine.links, start_tick=0, end_tick=0)[0]
    final = resume_replay_from_checkpoint(checkpoint=zero, events=events, packets=packets,
                                         link_ids=engine.links, target_tick=final_tick)
    if final.counts.completed != len(engine.completed_packet_ids): raise ValueError("Replay completion mismatch")
    if final.counts.in_transit + final.counts.queued != len(engine.packets) - len(engine.completed_packet_ids): raise ValueError("Replay active-stock mismatch")
    for link in final.links:
        if link.cumulative_entries - link.cumulative_exits != link.occupancy_packets: raise ValueError("Replay link conservation mismatch")
        actual = set(engine._packet_ids_by_link_id[link.link_id])
        if actual != set(link.packet_ids): raise ValueError("Replay/materialised link membership differs")
        if link.occupancy_packets > engine.links[link.link_id].declared_storage_capacity_packets: raise ValueError("Link storage exceeded")
        if link.cumulative_entries != engine._cumulative_link_entries(link.link_id, final_tick) or link.cumulative_exits != engine._cumulative_link_exits(link.link_id, final_tick):
            raise ValueError("Replay/materialised cumulative boundary counts differ")
    intended = {p.packet_id: p.route_intent for p in packets}
    if any(tuple(p.realised_path) != intended[p.packet_id][:len(p.realised_path)] for p in final.packets):
        raise ValueError("Realised path differs from immutable route intent")
    counts = {"requested": len(declarations), "admitted": len(engine.packets), "pending": len(engine.pending_demands),
              "completed": len(engine.completed_packet_ids), "active": final.counts.in_transit + final.counts.queued}
    if counts["requested"] != counts["admitted"] + counts["pending"] or counts["admitted"] != counts["completed"] + counts["active"]:
        raise ValueError("Demand accounting does not close")
    event_rows = [{"sequence_number": e.sequence_number, "packet_id": e.packet_id, "event_type": e.event_type.value,
                   "entity_id": e.entity_id, "physical_tick": e.physical_tick} for e in events]
    requests = {d.demand_id: d for d in declarations}
    admission_ticks = {e.packet_id: e.physical_tick for e in events if e.event_type == EventType.INSTANTIATED}
    origin_wait = sum(admission_ticks[p.packet_id] - requests[p.demand_id].departure_tick for p in engine.packets.values())
    return events, event_rows, packets, counts, snapshots, origin_wait


def prepare(cache: Path = DEFAULT_CACHE, output: Path = DEFAULT_OUTPUT, *, lock_path: Path | None = None, normalized: Path | None = None, audit_speed: bool = False):
    lock_path = lock_path or ROOT / "data/empirical/i210/sources.lock.json"
    lock = verify_sources(cache, lock_path, normalized=normalized is not None)
    inventory = {r["id"]: r for r in csv.DictReader((cache / "stationData.csv").open())}
    imported_manifest = None
    assumptions = ASSUMPTIONS
    if normalized is None:
        audit, stations, measurements = audit_nchrp(cache / "5minData_201905.zip", select_start="2019-05-01 13:00:00", select_end="2019-05-01 14:00:00", inventory=inventory)
    else:
        imported_manifest = json.loads((normalized / "manifest.json").read_text())
        if imported_manifest["schema_version"] != "uc.empirical.observations.v1": raise ValueError("Unsupported normalized dataset")
        for name in ("stations.json", "measurements.json"):
            if file_sha256(normalized / name) != imported_manifest["files"][name]: raise ValueError("Normalized input changed")
        stations = tuple(Station(**{**s, "metadata": tuple(tuple(p) for p in s["metadata"])}) for s in json.loads((normalized / "stations.json").read_text()))
        for s in stations:
            if s.original_id not in inventory: raise ValueError("Case station is absent from the physical inventory")
            reference = inventory[s.original_id]
            if s.road != "210" or s.direction != "E" or s.lane_type != reference["type"] or s.lanes != int(reference["lanes"]): raise ValueError("New metadata needs a separately reviewed physical profile")
            if abs(s.latitude - float(reference["latitude"])) > 1e-6 or abs(s.longitude - float(reference["longitude"])) > 1e-6: raise ValueError("New detector locations require new mappings")
        measurements = tuple(read_measurement(m) for m in json.loads((normalized / "measurements.json").read_text()))
        if any(aware(m.start) < aware(ORIGIN) or aware(m.end) > aware(ORIGIN) + timedelta(seconds=HORIZON) for m in measurements): raise ValueError("This case requires the declared May 1, 2019 13:00-14:00 local window")
        audit = {"row_count": imported_manifest["scanned_rows"], "station_count": len(stations), "imported_manifest": imported_manifest}
        # Cordon screening uses the full fixed inventory, not only exported VDSs.
        from .importers import station_from_nchrp
        # Preserve metadata ownership even though the fixed inventory screens
        # nearby stations outside a user's selected export.
        imported_stations = {s.station_key: s for s in stations}
        from dataclasses import replace
        stations = tuple(replace(imported_stations["pems:" + r["id"]], metadata=imported_stations["pems:" + r["id"]].metadata + (("absolute_postmile", r["abs_pm"]),))
            if "pems:" + r["id"] in imported_stations else station_from_nchrp({"station_id": r["id"], "latitude": r["latitude"], "longitude": r["longitude"], "lane_type": r["type"], "lanes": r["lanes"], "name": r["name"], "abs_pm": r["abs_pm"]}, inventory) for r in inventory.values())
        assumptions = tuple("User-supplied PeMS bulk observations replace secondary count inputs. Byte identity is preserved; the download receipt, timestamp contract and primary contemporaneous station metadata remain unresolved. Reference geometry still uses the pinned NCHRP station inventory."
            if a.startswith("NCHRP archive") else a for a in ASSUMPTIONS)
    boundary = boundary_audit(stations, cache)
    if imported_manifest and imported_manifest.get("boundary_count_screen"):
        boundary["field_count_screen"] = imported_manifest["boundary_count_screen"]
        boundary["missing_for_defensible_boundary"].append("Explain the observed full-day mainline count imbalance before treating these two stations as a closed ramp-free cordon.")
    topo, engine, profile = build_network(inventory, file_sha256(cache / "stationData.csv"), assumptions=assumptions)
    routes = {UPSTREAM: ("main-up", "main-down")}
    forcing = tuple(m for m in measurements if m.metric == "vehicle_count" and m.station_key in routes)
    # Missing complete rows must also fail, rather than producing a shorter load.
    for station in routes:
        selected = tuple(m for m in forcing if m.station_key == station)
        if len(selected) != HORIZON // 300 or sorted(m.start for m in selected) != [(aware(ORIGIN).astimezone(timezone.utc) + timedelta(seconds=t)).isoformat() for t in range(0, HORIZON, 300)]:
            raise ValueError("Forcing time series is incomplete")
    declarations = tuple(sorted((d for s, route in routes.items() for d in count_departures(tuple(m for m in forcing if m.station_key == s), origin=ORIGIN, dt=DT, route=route)), key=lambda d: (d.departure_tick, d.demand_id)))
    validation_start = aware(ORIGIN).astimezone(timezone.utc) + timedelta(seconds=WARMUP)
    held = tuple(m for m in measurements if m.station_key == DOWNSTREAM and m.metric == "vehicle_count" and aware(m.start) >= validation_start)
    roles = {"boundary_forcing": {m.measurement_id for m in forcing}, "calibration": set(), "held_out": {m.measurement_id for m in held}}
    roles["context_only"] = {m.measurement_id for m in measurements} - set.union(*roles.values())
    assert_disjoint_roles(roles)
    assert_disjoint_measurement_roles({"boundary_forcing": forcing, "held_out": held, "calibration": ()})
    events, event_rows, packets, counts, snapshots, origin_wait = execute(topo, engine, declarations, final_tick=HORIZON - 1)
    mappings = (
        DetectorMapping(UPSTREAM, topo.topology_hash, "main-up", "LINK_ENTRY", "provisional", "Proposed cut at Michillinda detector; Colorado ramp gore/cross-section pending", "source ML station; HOV overlap unresolved", "detector-aligned model cut hypothesis"),
        DetectorMapping(DOWNSTREAM, topo.topology_hash, "main-down", "LINK_EXIT", "provisional", "Proposed cut at Vaquero detector; lane scope pending", "source ML station; HOV overlap unresolved", "detector-aligned model cut hypothesis"),
    )
    comparisons = [compare_counts(measurements=held if m.station_key == DOWNSTREAM else forcing, mapping=m,
        topology_hash=topo.topology_hash, link_ids=tuple(engine.links), events=events, origin=ORIGIN, dt=DT,
        final_tick=HORIZON - 1, role="held_out" if m.station_key == DOWNSTREAM else "boundary_forcing",
        boundary_status=boundary["status"], provenance_status="user_supplied_field_export_pending_provenance_review" if imported_manifest else "secondary_field_export") for m in mappings]
    up, down = inventory["717659"], inventory["773154"]
    lon0, lat0 = float(up["longitude"]), float(up["latitude"])
    def point(r): return [(float(r["longitude"]) - lon0) * 111320 * cos(radians(lat0)), (float(r["latitude"]) - lat0) * 111320]
    dest = point(down); midpoint = [v * .5 for v in dest]
    layout = {"layout_id": "station-position-schematic", "label": "Station positions · inferred links", "kind": "declared_schematic",
        "is_geographic": False, "coordinate_units": "metres", "source": "field station positions; inferred connecting segments",
        "provenance": "Station positions are projected approximately; straight connections and ramp offset are presentation only.",
        "node_coordinates": {"michillinda": [0, 0], "midpoint": midpoint, "vaquero": dest},
        "edge_routes": {}, "warnings": ["Inferred macroscopic network; no surveyed road alignment"], "distance_semantics": "schematic"}
    profile_hash = digest(profile)
    demand_payload = {"classification": "inferred_count_forcing", "method": "uniform deterministic within-bin disaggregation v1", "origin": ORIGIN,
        "source_measurements": sorted(roles["boundary_forcing"]), "declarations": [asdict(d) for d in declarations],
        "limitations": "Observed throughput is not latent queue demand; no OD identifiability claim; no zero-filled gaps."}
    configuration = {"topology_hash": topo.topology_hash, "profile_hash": profile_hash, "demand_hash": digest(demand_payload),
                     "source_lock_hash": digest(lock), "imported_dataset_hash": digest(imported_manifest), "origin": ORIGIN, "horizon_seconds": HORIZON, "warmup_seconds": WARMUP}
    from urban_cybernetics.workbench.jobs import software_fingerprint
    implementation = software_fingerprint()
    implementation["acquisition_recipe_sha256"] = file_sha256(ROOT / "scripts/acquire_i210_sources.py")
    configuration["implementation_hash"] = digest(implementation)
    run_id = RUN_ID + "-" + digest(configuration)[:16]
    report = {"schema_version": "uc.empirical.case.v1", "run_id": run_id, "classification": "provisional_empirical_pipeline_case",
        "boundary": boundary, "sources": lock["sources"], "source_audit": {k: audit[k] for k in ("row_count", "station_count")},
        "measurement_count": len(measurements), "counts": counts, "origin_wait_packet_ticks_admitted": origin_wait,
        "unadmitted_origin_queue": counts["pending"], "comparisons": comparisons, "physical_profile": profile,
        "configuration": configuration, "configuration_hash": digest(configuration), "event_hash": digest(event_rows),
        "measurement_hash": digest([m.payload() for m in measurements]), "assumptions": assumptions,
        "evaluation_status": "provisional_diagnostic_only", "calibration_measurement_count": 0,
        "imported_dataset_manifest": imported_manifest,
        "execution_source_ids": ["nchrp-stations", "caltrans-ramp2019", imported_manifest["source_id"] if imported_manifest else "nchrp-may2019"],
        "technical_validation": {"overall_status": "passed", "notes": ["Existing kernel conservation and event-cache checks passed; exact canonical replay matches terminal stocks/membership.", "Technical integrity does not validate field mapping, parameters or traffic predictions."]}}
    manifest = {"schema_version": "uc.workbench.manifest.v1", "run": {"run_id": run_id, "scenario_name": "I-210 · provisional field-data case",
        "topology_id": TOPOLOGY_ID, "topology_hash": topo.topology_hash, "configuration_hash": report["configuration_hash"],
        "model_profile_id": ACADEMIC_LTM_PARITY_PROFILE_ID, "physical_profile_hash": profile_hash, "execution_backend": "python",
        "start_tick": 0, "end_tick": HORIZON - 1, "tick_duration_seconds": DT, "event_count": len(events),
        "packet_count": counts["admitted"], "status": "bounded", "status_reason": "Fixed one-hour provisional case; empirical boundary remains unverified."},
        "topology": topology_record(topo).model_dump(mode="json"), "packets": [p.model_dump(mode="json") for p in packets],
        "presentation": {"default_layout_id": layout["layout_id"], "layouts": [layout], "link_labels": {"main-up": "Michillinda → numerical midpoint", "main-down": "Numerical midpoint → Vaquero"},
            "model_storage": {"profile_hash": profile_hash, "capacity_packets": {lid: l.declared_storage_capacity_packets for lid, l in engine.links.items()}}},
        "provenance": {"source_name": "User PeMS export + explicit UC assumptions; SUMO unused" if imported_manifest else "Secondary field observations + explicit UC assumptions; SUMO unused", "source_file_sha256": imported_manifest["source_identity"]["sha256"] if imported_manifest else next(r["identity"]["sha256"] for r in lock["sources"] if r["source_id"] == "nchrp-may2019"), "code_version": "source-tree:" + implementation["source_tree_sha256"], "interpretation_assumptions": assumptions},
        "validation": report["technical_validation"]}
    # Keep physical events, observations, demand and assumptions in distinct files.
    payloads = {"source_audit.json": audit, "stations.json": [asdict(s) for s in stations], "measurements.json": [m.payload() for m in measurements],
                "measurement_roles.json": {k: sorted(v) for k, v in roles.items()}, "mappings.json": [asdict(m) for m in mappings],
                "demand.json": demand_payload, "physical_profile.json": profile, "events.json": event_rows,
                "manifest.json": manifest, "report.json": report, "progress.json": snapshots, "implementation.json": implementation}
    if audit_speed:
        for source_id in ("zenodo-2017", "zenodo-meta"):
            record = next(r for r in lock["sources"] if r["source_id"] == source_id)
            if file_sha256(cache / record["filename"]) != record["identity"]["sha256"]: raise ValueError("Zenodo source identity mismatch")
        speed_audit, speed_stations, speed_measurements = audit_zenodo_speed(cache / "2017_210E.csv", cache / "freeway_meta.csv")
        payloads.update({"zenodo_audit.json": speed_audit, "zenodo_stations.json": [asdict(s) for s in speed_stations], "zenodo_measurements.json": [m.payload() for m in speed_measurements]})
    for name, payload in payloads.items(): write(output / name, payload)
    write(output / "artifact_hashes.json", {n: file_sha256(output / n) for n in sorted(payloads)})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--normalized", type=Path, help="Replace count inputs with a hash-bound normalized official PeMS export for the same declared hour")
    parser.add_argument("--audit-speed", action="store_true", help="Also audit the complete optional Zenodo 2017 speed archive")
    args = parser.parse_args()
    report = prepare(args.cache, args.output, normalized=args.normalized, audit_speed=args.audit_speed)
    print(json.dumps({"run_id": report["run_id"], "counts": report["counts"], "evaluation_status": report["evaluation_status"],
                      "comparisons": [{"station": c["mapping"]["station_key"], "role": c["role"], "diagnostic_metrics": c["diagnostic_metrics"]} for c in report["comparisons"]]}, indent=2))


if __name__ == "__main__": main()
