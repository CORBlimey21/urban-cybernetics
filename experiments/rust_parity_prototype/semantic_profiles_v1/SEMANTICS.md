# Semantic profiles and correction specification

These immutable scientific identifiers are independent of service/evidence mode:

* `python_v1_compat`: the archived standalone Python base/V2/V3 execution
  contracts, plus its distinct city V2 contract, including documented rejections.
* `ltm_corrected_v1`: the rules below. Python agreement is evidence of unchanged
  behaviour where applicable, never the acceptance criterion for corrections.

An explicit bridge profile argument is required. Native legacy callers default
to compatibility; an explicit native selection is one-shot, before execution.
Neither selection nor profile identity can change during a run or on a replay.
New physical rules require a new identifier. Run manifests must record both
semantic identity and execution/service/evidence configuration; a generic
`parity_ltm_v1` configuration label alone is insufficient.

## Queue cause and rules (specified before the queue correction)

Investigation of the strict MIMO rejection shows physical order P10,P13,P14,
but diagnostic queue order P10,P14,P13. Rejected candidates are not all enqueued
on the same tick: a later packet can become a queue member before an earlier
packet. Appending later queue entries therefore makes enrollment chronology
disagree with physical FIFO order. Requiring the chronological queue head
rejects an otherwise legal physical head departure. This is a queue
representation/validation defect, not evidence that strict physical FIFO should
be relaxed. The minimal `strict-inversion` example uses three packets and three
links: block B, then release B while blocking C, then release C.

A second, distinct case uses two packets requesting A->B and A->C. Queue both,
keep B closed and release C. Movement-partial FIFO permits C's packet to bypass
the blocked B request only if the movements are uncoupled. The existing aggregate
queue-head assertion rejects that admissible departure. Shared downstream,
conflict resource or lane group couples the requests and prohibits that bypass.
Strict FIFO also prohibits it. This is a validator/domain mismatch, not proof of
an illegal physical overtaking event. `investigation.json` retains larger
counterexamples; `fixtures.py` supplies compact independent cases.

Corrected diagnostic queues are the subset of current physical link membership
that has joined a boundary queue, ordered by link entry order, irrespective of
when a QUEUE_ENTRY annotation occurred. Boundary queues use that same order.
Queue exit must remove an enrolled member. Under strict FIFO it must be the
queue head; under movement-partial FIFO every queued member ahead must have an
uncoupled movement. Actual link exit independently requires the physical FIFO
rule, including all nonqueued packets ahead and the tick's approved prefix.
Thus changing diagnostic membership cannot authorize physical movement.
Replay derives the same ordered subset from entry/queue events and independently
enforces physical exit eligibility and coupling. It must still reject missing
queue membership, strict overtaking, coupled bypass and malformed transitions.

Explicit lane-group queue partitioning in the Python lane-group loader is a
different model from general-allocator lane-resource masks. It is not silently
treated as strict or partial FIFO here. That loader subclass remains refused
by the bridge and is listed as a Paper I integration gap.

## Receiving temporal specification (specified before accounting correction)

This corrected profile models each link's upstream receiving boundary as one
physical cut. External origins wait outside storage until admitted. Entries
from external origins and junctions must share finite storage and that cut's
receiving allowance. This does not assert that every conceivable origin model
has identical service to a junction: a separately modelled entrance connector
or source process would need an additional explicit capability/profile.

The following stages define this particular model without stale observations:

1. At bootstrap tick 0, opening credit is the configured initial receiving
   credit, integer allowance is its floor, and each admitted origin debits that
   credit. There is no artificial tick-0 accrual. Initial physical population
   seeded independently of inflow is not a capability of this profile.
2. On advancing to tick t>=1, freeze each link's opening credit C(t) from the
   previous closing credit and integer allowance floor(C(t)); reset only the
   current tick's consumed-entry count. Retry eligible pending origins first.
   Junction allocation receives the remaining allowance after origin admissions.
3. At the end of the physical step, closing credit is
   min(C(t) + r - entries_during_step, ceil(r)+1). The new r accrual is available
   in the next tick's opening, not borrowed by current-tick inflow.
4. Runtime origin submissions after that step still have canonical tick t.
   They may consume only the remainder of tick t's frozen integer allowance and
   vacancy; successful admissions immediately debit the already-computed closing
   credit. They do not borrow next tick's allowance. Deferred submissions consume
   nothing. This avoids both double charging and forgetting late admissions.
5. A closed receiving gate permits zero entries. Every entry must satisfy
   N_in(t) < storage + N_out(t-backward_lag) immediately before entry. Cancellation
   creates an exit and obeys the same lagged storage release; it does not refund
   consumed receiving service.

The archived city failure mixes last-exposed integer origin allowances with a
later lazy refresh based on credit that did not consistently record those
origin entries. Two origins can be accepted against two stored slots before a
junction query exposes one slot and the finalizer rejects two>one. In addition,
bootstrap and runtime post-step admissions do not consistently debit the carry
used by later steps. Corrected origin timing is therefore an intentional change,
not a claim that every origin/source model must use the archived finalizer.

The corrected city execution refreshes and finalizes receiving accounts eagerly
using the same step recurrence as dense execution. This deliberately favours a
simple testable temporal rule over preserving the sparse optimization. It retains
sparse sending work. A later sparse implementation must establish equivalence
to this corrected specification before sharing this semantic identifier.

## Independent acceptance expectations

The three-packet strict inversion case must complete all three in physical
order, with queue membership remaining the ordered subset. The two-packet
uncoupled partial case must transfer P2 while P1 remains blocked; strict,
shared-lane and shared-conflict variants must keep P2 behind P1. Shared resource
capacities and per-link sending allowances must never be exceeded.

For every link and tick, entries are bounded by the frozen receiving allowance,
every admission/transfer reduces the same residual count, carry is nonnegative
and bounded, and the opening/closing recurrence above must hold including late
submissions. Independently folded event histories must satisfy conservation,
route continuity, free-flow eligibility, backward-wave storage, and the selected
FIFO/coupling rule. Known analytic fractional-service and readiness expectations
remain required. Reference failures are not successful corrected outcomes.

The divergence report records normalized fixture identity, first differing
boundary/tick, affected state/events/accounts, exact representative values,
reason, expected corrected outcome and both terminal statuses. Unexplained
differences fail the regression; corrected success is not defined by finishing
the 100k stress run.
