# Bounded open sending

Policy ID `uc.bounded-open-sending.v1`.

Paper I §5 validates V2's gate-aware accrual under periodically interrupted,
saturated demand. That result leaves a separate question about empty,
uncontrolled links. V2 begins its sending phase when a packet becomes
free-flow eligible, so the time from eligibility to the first whole service
opportunity can be repeated at every link boundary. That delay depends on
how the same road is partitioned.

## Rule

Use the open sending clock for a link with constant rate `0 < c < 1` packets
per tick and no controlled discharge movements. The link starts with one
packet of readiness. For its most recently evaluated tick `j`, retain the
closing balance `b_j` in `[0,1]`. At tick `t` with eligible demand, compute:

```text
b_open = min(1, b_j + (t - j - 1) * c)
x      = b_open + c
q      = 1 if x >= 1, otherwise 0
b_t    = min(1, x - y)
```

Here `y` is the actual number of physical discharges, constrained by
`0 <= y <= q` and by the existing allocator. Service is debited on the
canonical exit of a transferring or completing packet. Out-of-step
cancellations do not spend the allowance. The implementation snaps
floating-point sums just below one within a roundoff tolerance of
`min(10^-15, 10^-8 * c)`.

An initially empty link with available downstream supply can send its
first vehicle at the existing free-flow eligibility tick. After service,
the balance must recover before another packet can use it. Across any
interval of `n` ticks, discharge is at most `floor(n*c + 1)` in exact
arithmetic. A continuously eligible stream with available downstream
supply emits one packet per unit of accrued service, up to the initial
one-packet offset, and converges to rate `c`. Each tick can expose at most
one slot on these links. Unused fractional overflow above one is discarded
when no discharge occurs. The clock is an open-link headway constraint.
It neither moves packets earlier than their free-flow eligibility nor
changes the credit a downstream link makes available.

Signal-bound and resource-bound sending domains retain the V2 fractional
accumulator. Red, governance-closed movements and declared resources
with zero available capacity contribute no enabled demand. Closing any
movement in an otherwise uncontrolled domain removes its open clock.
After the last movement reopens, the clock starts from the retained
fractional phase of any other movement that was allowed to discharge.
Closed time contributes no idle credit. Links with rates of one or more
already have a whole opportunity at the first uncontrolled eligible tick
and use the V2 rule.

## Execution and evidence

The dense Python class and the sparse city class are
`BoundedOpenSendingLoadingEngine` and `BoundedOpenSendingCityEngine` in
`urban_cybernetics.extensions.bounded_open_sending`. They take the
existing constant-rate V2 input configuration and expose a separate
`sending_policy_id`. The sparse class evaluates the clock only on the
existing eligible-link frontier. Idle time is recovered arithmetically
from the last evaluated tick. Runtime controls use the existing movement,
signal and resource APIs.

The native bridge exposes the same sending policy independently of
the receiving/kernel identity (`python_v1_compat` or
`ltm_corrected_v1`). Its build stages a verified copy of the historical
sources, applies the local integration patch and builds a separate
shared library. The frozen authority binary, sources and default
workbench selections retain their existing meaning.

Both new paths support canonical physical events and their derived counts.
The historical V2 fractional-service ledger does not describe the open
clock, so it is disabled for this profile. The current sending view reports
the physical budget. Native canonical replay provides read-only physical
history with its source run's provenance. Resumable sending-clock
checkpoints and composition with V3's time-varying multiplier are outside
this policy.

## Reproduction

```sh
.venv/bin/python -B experiments/bounded_open_sending_v1/build.py /tmp/uc-open-sending
UC_BOUNDED_OPEN_SENDING_LIBRARY=/tmp/uc-open-sending/release/libuc_rust_parity_prototype.dylib \
  .venv/bin/python -B -m pytest -q tests/test_bounded_open_sending.py
.venv/bin/python -B experiments/bounded_open_sending_v1/benchmark.py \
  canonical /path/to/verified/abmmeso_benchmark_csv \
  /tmp/uc-open-sending/release/libuc_rust_parity_prototype.dylib /tmp/canonical.json --reps 11
```

The benchmark also accepts `sioux`, `cork` and `isolated-cork` with the
shared scenario JSONs from the corresponding pilots. The physical
parameters and offered demand are held constant within each comparison.
A fixed-horizon wall time includes fresh engine setup and network
evolution. Routing, canonical-event extraction and validation are
outside that timer. Verified author CSVs and third-party model source
are external inputs.
