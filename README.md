# Urban Cybernetics

Urban Cybernetics is research software for studying how traffic moves through a network under capacity, storage, and junction constraints. It represents vehicles as unit packets in a discretised Link Transmission Model (LTM). Each packet retains its identity and route while the loader calculates sending and receiving at link boundaries. This makes individual journeys and queue membership inspectable within an aggregate flow model, without modelling car-following or lane-changing trajectories.

The project focuses on auditable loading. Canonical physical events record when a packet enters or leaves a link, joins or leaves a queue, or completes its journey. Event histories can be folded back into physical state, and independent checks can compare transfers with the declared capacity, storage and queue rules. Network compilation separates sourced topology from the assumptions and control rules needed for execution. Earlier discrete LTM work, including [ABMMeso](https://github.com/felasouza/abmmeso), is a numerical comparison reference.

## First simulation

From the source archive or a checkout, use Python 3.13 with pip and access to PyPI. These commands run a three-vehicle synthetic diverge. One branch is temporarily blocked, causing a vehicle headed for the open branch to wait behind the head of the shared FIFO queue. The example uses the Python compatibility loader and needs no external data, Rust or Node.js.

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -c constraints-v2.txt '.[paper1]'
uc-visualisation export-fixture --output outputs/intro-diverge.json
python scripts/inspect_intro_run.py outputs/intro-diverge.json
```

The inspector prints the canonical events and rebuilds the tick-by-tick state from them. Compare the queue entries, transfer order and eventual three completions. The JSON also contains the topology, routes, configuration and saved states. Reconstruction checks the saved states against events. It does not by itself establish that the transfers obey the physical model.

For graphical inspection, see the [local workbench](docs/visualisation/v2_workbench_architecture.md) and [installation and verification options](docs/paper1/REPRODUCTION_V2.md). Native Paper I reproduction requires a source checkout and an edition-2024 Rust toolchain. The native bridge was verified on arm64 macOS.

## Paper I

Version 2.0.0 is the scientific reference for *An auditable packetised link transmission model with canonical physical-event histories*, a manuscript in preparation for submission to *Transportmetrica B: Transport Dynamics*. The corrected Rust profile is `ltm_corrected_v1`. Its main sending policy is constant-rate gate-aware V2. Bounded open sending is a separately selected policy for eligible uncontrolled links at positive sub-unit rates.

Controlled tests exercise receiving and storage accounting, FIFO, junction representation and discrete sending. The research compares numerical results with ABMMeso and investigates measured traffic with a conditional I-80 holdout and a supplementary overnight I-210 PeMS comparison. The I-80 run uses observed outlet service, and both empirical studies are tied to the measured sites and windows. Synthetic scaling and sustained-occupancy runs characterise computational behaviour for their declared workloads.

- [Reference model and limitations](docs/paper1/REFERENCE_V2.md) describes the sending policies, event semantics and interpretation limits.
- [Reproduction and input acquisition](docs/paper1/REPRODUCTION_V2.md) leads to configurations, independent checks, historical evidence and experiment commands.
- [Scientific release identity](docs/paper1/SCIENTIFIC_RELEASE.md) explains how to identify and cite the exact software, supporting evidence and archived network.

## Source and reuse

The Python loader, topology, compiler and audit modules are under `src/urban_cybernetics/`. The locked Rust sources and experiment entry points are under `experiments/`. The local browser workbench is under `web/`.

Cite the software version using [CITATION.cff](CITATION.cff). The [changelog](CHANGELOG.md) explains compatibility boundaries. Project-authored software is licensed under [MPL-2.0](LICENSE). Data and dependencies have the separate terms in [THIRD_PARTY.md](THIRD_PARTY.md).
