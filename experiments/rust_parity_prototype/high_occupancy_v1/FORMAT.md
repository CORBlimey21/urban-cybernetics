# Scientific archive format v1

Each directory's `report.json` identifies its input case, immutable semantic
profile, executed library hash, horizon, measurement start and output hashes.
`cases/<case>.json` describes parameters/units and hashes `cases/<case>.npz`.
The NPZ contains explicit typed configuration, topology, immutable route tables
and origin order. It contains no physical run state. No pickle is required.

The retained measured NPZ files use the inherited 32-byte `PhysicsInit` ABI:
`lag` u32 at offset 0, four padding bytes, then `sending`, `receiving` and `initial`
f64 at offsets 8, 16 and 24. Legacy NumPy copies can leave the padding unspecified;
it is not read by the engine or used as a scientific parameter. Field-equivalent
aliases under `cases/canonical/` name it `_padding` u32 and require it to be zero,
so serialization names every byte. Both file identities and their mapping are
retained; the measured legacy archives have not been rewritten.

Binary outputs are **little-endian**, with no file header or implicit struct
padding. Counts/layout are provided here and by the case/run JSON. Field names
and NumPy dtypes are executable declarations in `support.py`.

* `events.bin`: 32 bytes per event, `<QQIIII`: sequence number, physical tick,
  packet ordinal, link ordinal, downstream link ordinal, event kind.
* `demands.bin`: 16 bytes per declaration, `<QII`: actual current-tick release,
  route-catalog source ordinal, reserved zero. The file ordinal is its demand ID.
* `packets.bin`: 32 bytes per admitted packet, `<IIIIQQ`: demand ordinal,
  route position, lifecycle status, queued flag, most recent link-entry tick,
  most recent link-entry event sequence.
* `members.bin` and `queues.bin`: `(number_of_links + 1)` unsigned 64-bit offsets,
  followed by unsigned 32-bit packet ordinals. Each adjacent offset pair slices
  the ordered member/queue sequence for that link. Offsets count packet IDs,
  not bytes. Queue order is the enrolled subset of physical entry order.
* `pending.bin`: unsigned 32-bit demand ordinals, normally empty in this protocol.
* `physics.bin`: 72 bytes per link. Four f64 values (sending-in/out,
  receiving-in/out), two u64 values (cumulative entries/exits), one i64 raw
  lagged vacancy, then four u32 values (sending allowance, receiving allowance,
  residual receiving slots, backward-wave lag). Sending preparation is sparse:
  some sending diagnostic fields refer to the last preparation; the independent
  audit derives per-tick sending bounds and compares final carry explicitly.
* `ticks.bin`: 20 unsigned 64-bit columns, 160 bytes per tick. Order is
  `tick, active_before_refill, active, admitted, completed, pending, queued,
  transfers, exits, origins, events, occupied_links, transfer_links,
  transfer_nodes, sending_domains, candidates, trace_records, step_ns,
  refill_ns, observer_ns`. Includes warmup. Timing columns are excluded from
  deterministic-output equality; all other columns are included.

Event kinds: 0 instantiated, 1 link_entry, 2 link_exit, 3 queue_entry,
4 queue_exit, 5 completed, 6 cancelled. Lifecycle statuses: 1 in_transit,
2 queued, 3 completed, 4 cancelled. Unused link ordinals are `2**32 - 1`.
This benchmark has no cancellations. A transfer is the sealed consecutive
`link_exit`/`link_entry` pair of the same packet at the same tick; terminal exits
are followed by completion instead.

Canonical packet identity is `P{ordinal + 1}`. Benchmark declaration identity is
`D{ordinal}`. Since every release is immediately admitted from an empty initial
state, packet and demand ordinals coincide; the context and independent checker
both enforce this protocol rather than silently generalizing it to pending demand.
For Cork, link/node ordinal-to-ID tables are in case JSON. Synthetic IDs are
`L{link ordinal}` and `N{node ordinal}`. For queue events the canonical entity is
`boundary:<upstream link ID>-><downstream link ID>`.

The immutable route of declaration `d` is
`routes[route_offsets[demands[d].source]:route_offsets[source + 1]]` from the case
NPZ. The catalog has one finite route starting at each link. These routes are
never rewritten during loading.

For example, independent inspection after decompression is:

```python
import struct
with open('events.bin', 'rb') as f:
    for sequence, tick, packet, link, downstream, kind in struct.iter_unpack('<QQIIII', f.read()):
        print(sequence, tick, f'P{packet + 1}', link, downstream, kind)
```

For large files, use `np.memmap(..., dtype=EVENT_DTYPE)` or stream fixed 32-byte
records, as the verifier does. The illustrative `f.read()` above loads the file.
Gzip compression is an archival step after timings; `archives.json` records raw
byte counts/digests and compressed digests. Decompress a copied directory to
re-run `audit.py` without altering the sealed artifact.
