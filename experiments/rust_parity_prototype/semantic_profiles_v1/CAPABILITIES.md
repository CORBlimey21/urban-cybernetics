# Equivalence domain and Paper I integration inventory

This is a standalone research implementation, not an installed framework backend.
Profile IDs are required by `SemanticRun`/`SemanticCityRun`. Unknown IDs, custom
loader/allocator types, unsupported provider compositions and non-pristine
reference configurations are refused by the bridge, rather than approximated.
The corrected bridge also refuses legacy non-LTM configuration labels.

| Feature | This implementation | Boundary |
| --- | --- | --- |
| Unit packets; immutable routes; dynamic admissions; terminal completion | Supported | Positive-storage resolved physical inputs; canonical events |
| Fractional base LTM sending/receiving; free-flow and backward-wave receiving | Supported | Corrected temporal rule differs intentionally from compatibility |
| General junction allocation; priority deficits; strict and movement-partial FIFO | Supported | Declared movements, resources and exact integer limits |
| Signal gates, governance closures, receiving gates, conflict/lane-resource capacities | Supported | Controls supplied explicitly by the caller |
| Gate-aware fractional service V2 | Supported | Exact standalone engine and constant-one multiplier |
| Exponential discharge-readiness V3 | Supported | Standalone general allocator; forensic/compact/summary output identities |
| Sparse city sending | Supported | City V2 constant provider only; corrected receiving is eager |
| Read-only physical reconstruction | Supported | Explicit demand identity/prefix metadata; credits/readiness/allocator history unavailable |
| Historical allocator deficit diagnostic | Refused on replay | Returns unavailable (`NaN`); live diagnostics remain available |
| Explicit lane-group FIFO loader | Refused; Paper I gap | General-allocator lane-resource masks are not group assignment/queues |
| Fixed-time plan execution and override evaluation | Refused; Paper I gap | Manual equivalent gates do not establish plan-evaluator parity |
| FractionalServiceCreditLoadingEngine V1 shell | Refused; separate gap | Base fractional LTM carry is not certification of this extension's policies |
| Executable routing and observation/authority orchestration | Refused here; integration gap | Existing Python extensions are preserved for later connection |
| Arbitrary mixin combinations or custom multiplier providers | Refused | Individual supported extensions do not imply composition support |
| Resumable full-engine checkpoints | Unsupported | Event reconstruction is read-only physical evidence |
| Memory-bounded summary execution | Unimplemented | V3 still retains internal numerical records/caches during the run |
| Cross-platform exponential bit identity | Unestablished | Host/toolchain exactness only |

The Paper I closure inventory explicitly includes lane-group partitioning,
fixed-time signals, fractional-service V1, V2 and V3, and routing architecture.
Therefore this milestone does **not** claim the entire Paper I execution profile
is available in Rust. Relevant primary repository contracts are
`docs/architecture/paper1_closure_boundary.md`,
`docs/architecture/paper1_lane_group_extension_v1.md`,
`docs/paper1/evidence_manifest_v1.json` and the corresponding source classes.

The selected matrix is inspectable in `divergences.json`: base analytic/small
composition, fractional rates/initial credit, backward lags, loops, cancellation,
general junctions, all previously retained rejection seeds, V2 controls, V3
parameters/evidence modes, city cases and minimal corrected counterexamples.
One legacy-profile fixture is explicitly refused by corrected semantics. The
real-network addition is the pinned full Cork topology under synthetic demand,
not a calibrated traffic case or a paired corrected-versus-Python equivalence claim.

The six checkpoint archives are development evidence. Checkpoint 01 deliberately
introduces labels before corrections; its corrected candidate does not yet satisfy
the final specification. Only the completed milestone is an implementation claim
for `ltm_corrected_v1`. Changes to its specified rules require a new semantic ID.
