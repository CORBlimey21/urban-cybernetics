# Reproduce the Paper I experiments

Run from the source checkout after the [Python installation](../../README.md). Use a new output directory for each run. Keep acquired datasets and generated evidence outside the release tree. Candidate source builds may produce different executable bytes from the archived binaries. The main and bounded Rust source identities are fixed. Re-examine physical event equality before comparing results across executables.

## Native build and synthetic controls

Install the native experiment and test extras into the active environment:

```sh
python -m pip install -c constraints-v2.txt -e '.[paper1,dev]'
```

Build from verified source and keep the resulting libraries in the new working directory. Load prebuilt native libraries only when you trust their provenance and have compared their hash with the recorded executable identity. A digest you compute from an unknown download establishes its identity, not its trustworthiness.

The verification host is arm64 macOS. Use a Rust edition-2024 toolchain and Git for the isolated bounded-policy patch build. The archived runs report their own binary hashes. On a qualified local host, explicitly select and record the rebuilt binary by digest.

```sh
WORK=$(mktemp -d)
SEM=experiments/rust_parity_prototype/semantic_profiles_v1
RC=experiments/paper1_submission_rc1
cargo test --locked --offline --manifest-path "$SEM/Cargo.toml" --target-dir "$WORK/corrected"
cargo build --release --locked --offline --manifest-path "$SEM/Cargo.toml" --target-dir "$WORK/corrected"
export UC_AUTHORITY_CORRECTED_LIBRARY="$WORK/corrected/release/libuc_rust_parity_prototype.dylib"
export UC_LOCAL_CORRECTED_LIBRARY_SHA256="$(shasum -a 256 "$UC_AUTHORITY_CORRECTED_LIBRARY" | cut -d ' ' -f 1)"
python -B experiments/bounded_open_sending_v1/build.py "$WORK/bounded"
export UC_BOUNDED_OPEN_SENDING_LIBRARY="$WORK/bounded/release/libuc_rust_parity_prototype.dylib"

python -B -m pytest -q tests/test_bounded_open_sending.py tests/test_gate_aware_fractional_service.py tests/test_ltm_parity_receiving.py tests/test_strict_fifo_diverge.py tests/test_network_compiler.py
python -B "$RC/methods.py" "$UC_BOUNDED_OPEN_SENDING_LIBRARY" "$WORK/methods"
python -B "$RC/empirical_fixture.py" "$WORK/empirical-fixtures"
```

The methods suite tests partitioning, first-service delay, steady saturation and downstream storage limitation. The synthetic empirical smoke checks include deliberately invalid controls. Histories are folded independently of the simulator's internal counters. Rust reconstruction is read-only and does not restore all resource and readiness internals. To select the fixed archival binary, set its path and unset `UC_LOCAL_CORRECTED_LIBRARY_SHA256`. The bridge verifies its pinned hash and makes no implicit fallback.

## Direct and stochastic ABMMeso comparisons

Extract `abmmeso/reference-inputs.json` from the corresponding Paper I supporting-evidence archive when available. It contains the supplied tick-end cumulative reference series and offered trip CSV data in JSON strings. SHA-256 `d4ecdce8dfe893bd3c9032f41cf3bc6d682a09ad8a94a6bfe39117fc1277ece2`. Acquire the original implementation separately. The optional comparison imports and executes upstream Python in the same process, so use a fresh checkout from the named repository in a clean, unprivileged research environment with no secret credentials. Review the [third-party conditions](../../THIRD_PARTY.md) before conveying or hosting a combined implementation.

```sh
git clone https://github.com/felasouza/abmmeso.git "$WORK/abmmeso"
git -C "$WORK/abmmeso" switch --detach 80ac0fa290a45ba024829b2f47283cad98c55157
python -B "$RC/canonical.py" "$REFERENCE_INPUTS" "$UC_BOUNDED_OPEN_SENDING_LIBRARY" \
  "$WORK/abmmeso-results" --abmmeso "$WORK/abmmeso"
```

`REFERENCE_INPUTS` must point to the extracted JSON. The runner checks the upstream commit and its working-tree status, imports the pinned discrete modules, checks deterministic reference replay against every supplied series, and recomputes 100 paired stochastic route draws on both engines. The diagnostic changes lag rounding separately. It never uses the external notebook as executable code. The upstream example notebook and its continuous curves are separate from the author's supplied series. Credit Felipe de Souza and cite [de Souza et al. (2025)](https://doi.org/10.1016/j.simpat.2025.103088).

## Junction representation and Cork

Source inputs for the earlier comparisons are identified by [size and SHA-256](../../experiments/paper1_corrected_rust_comparison_v1/BASELINE_INPUTS.json). Use that relative layout under a separately acquired directory. See the [historical archive manifest](EVIDENCE_ARCHIVE_MANIFEST.md) and [Cork GraphML provenance](CORK_GRAPHML_PROVENANCE.md). The GraphML installation command takes a downloaded local file.

```sh
export UC_PAPER1_BASELINE_ROOT=/path/to/extracted-historical-evidence
export UC_PAPER1_COMPARISON_OUTPUT="$WORK/comparison"
export UC_PAPER1_V2_OUTPUT="$UC_PAPER1_COMPARISON_OUTPUT"
export UC_PAPER1_REVALIDATION_OUTPUT="$WORK/revalidation"
B=experiments/paper1_corrected_rust_comparison_v1
python -B "$B/qualify_translation.py"
python -B "$B/table3.py"
python -B experiments/paper1_remaining_revalidation_v1/v3.py
python scripts/install_external_data.py --cork-graphml /path/to/cork_full_drive.graphml
python -B "$B/cork.py"
python -B experiments/paper1_remaining_revalidation_v1/cork_remaining.py 1000 2500 5000 10000
```

The translation tests refuse unsupported groups, repeated visits and incompatible movement declarations. The compact public OSM fixtures reproduce compilation, control and provenance tests without the full GraphML.

## Sioux Falls and sustained occupancy

Verify the network and trip hashes in the [Sioux Falls acquisition manifest](../../data/benchmarks/sioux_falls/README.md). Set `UC_SIOUX_FALLS_INPUT_DIR` to the directory containing those files and run `python -B "$RC/sioux.py" "$WORK/sioux"`. Results from the fixed-horizon population ladder distinguish requested, admitted, completed, and peak active packets and keep timing through export separate.

```sh
H=experiments/rust_parity_prototype/high_occupancy_v1
export UC_OCCUPANCY_OUTPUT="$WORK/occupancy"
cargo build --release --locked --offline --manifest-path "$H/Cargo.toml" --target-dir "$WORK/occupancy-native"
export UC_OCCUPANCY_LIBRARY="$WORK/occupancy-native/release/libuc_rust_parity_prototype.dylib"
python -B "$H/prepare.py" --case small
python -B "$H/worker.py" --case grid_4 --target 100 --measure 200 --output "$UC_OCCUPANCY_OUTPUT/smoke"
python -B "$H/audit.py" "$UC_OCCUPANCY_OUTPUT/smoke"
```

For the 100,000-Cork run, prepare `--case cork` using the pinned GraphML and choose `--case cork --target 100000` with the worker's default 4,096-tick measurement window. For the heterogeneous synthetic sweep, prepare `--case grid` and `--case metro`, then run `python -B "$H/mobile_v1/run.py"`. These use external origin releases constrained by receiving credit and storage. Active population just before refill can fall below the full-tick target.

## Externally acquired field inputs

For I-80 use the official NGSIM archive through the [pinned query manifest](../../experiments/paper1_final_evidence/ACQUISITION.json). Acquire the shard set as described by its source, check every SHA-256, then generate the derived observations locally. Retain their source terms and do not publish per-vehicle archives through this workflow.

```sh
I80=experiments/paper1_final_evidence
python -B "$I80/acquire.py" "$WORK/i80-raw" count
python -B "$I80/acquire.py" "$WORK/i80-raw" i80
python - "$I80/ACQUISITION.json" "$WORK/i80-raw" <<'PYTHON'
import hashlib
import json
import sys
from pathlib import Path

manifest, download = map(Path, sys.argv[1:])
for entry in json.loads(manifest.read_text())["csv_responses"]:
    source = download / Path(entry["path"]).name
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
            raise SystemExit(f"Download differs from the frozen source: {source.name}")
PYTHON
python -B "$I80/observations.py" "$WORK/i80-raw" "$WORK/observations"
python -B "$I80/evaluate.py" fit "$WORK/observations/1700.json" "$WORK/calibration.json"
python -B "$I80/evaluate.py" evaluate "$WORK/observations/1715.json" "$WORK/calibration.json" --out "$WORK/i80-evaluation"
```

For the overnight I-210 HOV comparison, verify the May archive, station description and district files in the [PeMS acquisition manifest](../../experiments/paper1_field_evidence_v1/ACQUISITION.json). Put `i210/` and `CalTrans/` below `UC_PEMS_INPUT_ROOT`. Set `UC_PEMS_CALIBRATION_LOCK="$WORK/pems-lock.json"`. In `experiments/paper1_field_evidence_v1`, run `pems_inventory.py development`, then `execute.py freeze` using the development export, then `pems_inventory.py evaluation`, and finally `execute.py evaluate` using the held-out export and a fresh `--output` directory. Every inventory subcommand takes an output JSON path. Verify that acquired files match the expected release hashes before making a scientific comparison. The field methods and release inputs remain subject to the source access conditions in [THIRD_PARTY.md](../../THIRD_PARTY.md).

## Historical comparison files

The v2 source tree excludes the v1 Cork cordon-count CSV, three historical digitised-literature comparison records for Figures 7a, 9a and 9d, and an Anaheim ladder report that recorded local paths. None is needed for the v2 Paper I results.

- Obtain Cork survey data under the source terms from the [2024 NTA Cork City Cordon Survey Report](https://www.nationaltransport.ie/wp-content/uploads/2025/10/2024-Cork-City-Cordon-Survey-Report.pdf) or from the NTA data service. Verify the source table and reuse terms before creating or sharing an extraction.
- For an authorised historical audit, use a separate v1.0.0 checkout with the v1 evidence manifest. The historical verifier expects the original files and hashes. The local Figure 7 export and Figure 9 comparison scripts can recreate their results in a private scratch checkout. Use independently acquired digitised curves with permission when a reference comparison requires them. The archive-only regression assertions skip when their historical comparison summaries are absent. The independent UC execution assertions still run.
- With licensed Anaheim inputs in the paths specified by the [Anaheim acquisition instructions](../../data/benchmarks/anaheim/README.md), run `python scripts/run_anaheim_scale_ladder.py --help` and direct all output flags to a private scratch directory. New report bytes and timing depend on the execution host.
