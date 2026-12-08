# SPDX-License-Identifier: MPL-2.0
"""Fail-closed discovery over the preserved corrected bridge. Never build/fall back."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import sys
from importlib.metadata import version

ROOT = Path(__file__).resolve().parents[3]
SEM = ROOT / "experiments/rust_parity_prototype/semantic_profiles_v1"
PINNED_LIBRARY_SHA256 = "ba8832336c25e201d64664c93b43bdc0a1a0712997358ea684984c5d50968e19"


def library_path() -> Path:
    return Path(os.environ.get("UC_AUTHORITY_CORRECTED_LIBRARY", SEM / "target/release/libuc_rust_parity_prototype.dylib")).expanduser().resolve()


def source_paths():
    return [ROOT / name for name in json.loads(Path(__file__).with_name("native_sources.json").read_text())]


def status() -> dict:
    lib = library_path()
    missing = [str(p.relative_to(ROOT)) for p in source_paths() if not p.is_file()]
    local_sha = os.environ.get("UC_LOCAL_CORRECTED_LIBRARY_SHA256")
    expected_sha = local_sha or PINNED_LIBRARY_SHA256
    available = lib.is_file() and not missing
    reason = "Installed pinned corrected library; explicit semantic selection, no compatibility fallback."
    if local_sha:
        reason = "Explicit local build; qualifies only against the checks and environment reported for that build."
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        available, reason = False, "The retained corrected binary is qualified for macOS arm64 only; this host requires separate native qualification."
    elif missing:
        reason = f"Corrected bridge sources missing: {', '.join(missing)}"
    elif not lib.is_file():
        reason = f"Install the qualified corrected native library: {lib}"
    elif hashlib.sha256(lib.read_bytes()).hexdigest() != expected_sha:
        available, reason = False, "Native binary does not match the selected SHA-256; no fallback."
    else:
        expected = json.loads(Path(__file__).with_name("native_sources.json").read_text())
        changed = [name for name, sha in expected.items() if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != sha]
        if changed:
            available, reason = False, f"Corrected source identity is unqualified: {', '.join(changed)}"
    return {"available": available, "reason": reason, "semantic_profile": "ltm_corrected_v1",
            "library_sha256": expected_sha if available else None,
            "binary_identity": ("explicit_local_build" if local_sha else "frozen_reference") if available else None,
            "host": platform.platform(), "features": {
                "departure_routing": True, "full_cork": True, "live_pause_step": True,
                "read_only_prefix_replay": True, "native_mid_trip_instructions": False,
                "resumable_checkpoints": False, "belief_estimation": True,
                "sampled_measurements": True, "historical_catalog": True,
                "traffic_forecasts": False, "calibrated_uncertainty": False,
                "adaptive_behaviour": False, "municipal_control_composition": False}}


def load():
    if sys.flags.optimize:
        raise RuntimeError("Independent native acceptance requires Python assertions enabled")
    found = status()
    if not found["available"]:
        raise ValueError(found["reason"])
    expected = {
        "bridge": ROOT / "experiments/rust_parity_prototype/city_scale/bridge.py",
        "run": ROOT / "experiments/rust_parity_prototype/run.py",
        "adapter": ROOT / "experiments/rust_parity_prototype/adapter.py",
        "readiness_adapter": ROOT / "experiments/rust_parity_prototype/readiness_adapter.py",
    }
    for name, path in expected.items():
        module = sys.modules.get(name)
        if module is not None and Path(module.__file__).resolve() != path:
            raise RuntimeError(f"Foreign native helper {name}; use an isolated authority worker")
    spec = importlib.util.spec_from_file_location("uc_authority_corrected_backend", SEM / "backend.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, path in expected.items():
        if Path(sys.modules[name].__file__).resolve() != path:
            raise RuntimeError(f"Unexpected corrected bridge helper origin: {name}")
    module.DemandSpec = sys.modules["run"].DemandSpec
    return module


def identity() -> dict:
    found = status()
    if not found["available"]:
        raise ValueError(found["reason"])
    package = Path(__file__).parent.parent
    reused = [p for name in ("authority_system", "loading", "extensions", "core", "config", "routing", "topology", "demand")
              for p in (package / name).rglob("*.py")]
    reused += [package / "config.py", package / "experiments/cork_city_scale.py", Path(__file__).with_name("native_sources.json")]
    paths = sorted(set(source_paths() + reused))
    return {"semantic_profile": "ltm_corrected_v1", "library_sha256": found["library_sha256"],
            "binary_identity": found["binary_identity"],
            "source_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
            "python": platform.python_version(), "machine": platform.machine(), "system": platform.system(),
            "dependencies": {name: version(name) for name in ("numpy", "networkx", "pydantic")},
            "scope": "Corrected immutable-route departure execution; no native mutable instructions or resumable checkpoint."}
