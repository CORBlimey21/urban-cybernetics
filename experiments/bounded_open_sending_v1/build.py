# SPDX-License-Identifier: MPL-2.0
"""Build an opt-in native library without writing to the historical source."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from urban_cybernetics.authority_system.native import ROOT, SEM
from urban_cybernetics.extensions.bounded_open_sending import BOUNDED_OPEN_SENDING_POLICY


HERE = Path(__file__).resolve().parent


def build(output: Path) -> dict:
    frozen = json.loads((ROOT / "src/urban_cybernetics/authority_system/native_sources.json").read_text())
    native_sources = {name: sha for name, sha in frozen.items() if name.startswith(f"{SEM.relative_to(ROOT)}/src/")}
    assert native_sources
    for name, expected in native_sources.items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"bounded sending patch requires the historical source at {name}")
    output = output.resolve()
    if output.is_relative_to(SEM):
        raise ValueError("choose a build directory outside the historical native runtime")
    output.mkdir(parents=True, exist_ok=True)
    cargo = shutil.which("cargo")
    if cargo is None:
        raise RuntimeError("Cargo must be on PATH")
    with tempfile.TemporaryDirectory(prefix="uc-native-open-sending-") as directory:
        staging = Path(directory)
        shutil.copytree(SEM / "src", staging / "src")
        for name in ("Cargo.toml", "Cargo.lock"):
            shutil.copyfile(SEM / name, staging / name)
        shutil.copyfile(HERE / "open_sending.rs", staging / "src/open_sending.rs")
        subprocess.run(["git", "apply", str(HERE/"native.patch")], cwd=staging, check=True)
        subprocess.run(
            [cargo, "build", "--offline", "--locked", "--release", "--target-dir", str(output)],
            cwd=staging, check=True,
        )
    suffix = "dylib" if platform.system() == "Darwin" else "so"
    library = output / f"release/libuc_rust_parity_prototype.{suffix}"
    info = {
        "sending_policy": BOUNDED_OPEN_SENDING_POLICY,
        "library": str(library),
        "library_sha256": hashlib.sha256(library.read_bytes()).hexdigest(),
        "historical_sources": native_sources,
        "policy_sources": {
            name: hashlib.sha256((HERE/name).read_bytes()).hexdigest()
            for name in ("native.patch","open_sending.rs")
        },
    }
    (output / "bounded-open-sending.json").write_text(json.dumps(info, indent=2) + "\n")
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir", type=Path)
    print(json.dumps(build(parser.parse_args().build_dir), indent=2))
