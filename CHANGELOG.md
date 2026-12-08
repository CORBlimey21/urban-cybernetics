# Changelog

## 2.0.0

- Provide the frozen Rust reference and an explicit `ltm_corrected_v1` selection. Corrected bootstrap admission uses the floor of configured opening credit. Origin admissions and transfers share one tick receiving budget and lagged storage. Post-step admissions consume residual service and debit closing credit immediately.
- Order diagnostic queue membership by physical link-entry order and enforce the declared movement coupling on bypass. Corrected event histories can differ in origin waiting, admission and transfer order, occupancy, queue episodes, throughput, and finite-horizon completion under identical input declarations.
- Preserve the compatibility profile and the gate-aware V2 rule. Add opt-in bounded open sending to remove repeated first-service delay in its supported domain. Keep the bounded executable separate from the corrected reference binary.
- Include independent physical-history checks, checked junction translation, external-data acquisition recipes, and source-build reproduction runners. Frozen histories and deterministic reruns answer different verification questions.
- Update the workbench dependency lock and keep its existing replay protocol. No migration of historical Git releases or archives is required.

The changed physical semantics and reference acceptance criteria justify a major version for scientific results, even where an input schema remains usable.

## 1.0.0

The first archived software release remains available under [v1.0.0](https://github.com/CORBlimey21/urban-cybernetics/releases/tag/v1.0.0) and [the v1 software DOI](https://doi.org/10.5281/zenodo.23111562).
