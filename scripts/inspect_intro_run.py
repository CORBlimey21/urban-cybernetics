# SPDX-License-Identifier: MPL-2.0
"""Print and replay the physical events in the introductory diverge export."""

import argparse
from pathlib import Path

from urban_cybernetics.core import Event, EventType
from urban_cybernetics.visualisation.contract import VRunBundle
from urban_cybernetics.visualisation.replay import build_replay_states


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    bundle = VRunBundle.model_validate_json(args.export.read_bytes())
    events = tuple(
        Event(
            sequence_number=row.sequence_number,
            packet_id=row.packet_id,
            event_type=EventType(row.event_type),
            entity_id=row.entity_id,
            physical_tick=row.physical_tick,
        )
        for row in bundle.event_stream.events
    )
    states = build_replay_states(
        events=events,
        packets=bundle.packets,
        link_ids=(link.link_id for link in bundle.topology.links),
        start_tick=bundle.run.start_tick,
        end_tick=bundle.run.end_tick,
    )
    if states != bundle.replay_states:
        raise SystemExit("Reconstructed state differs from the saved tick states")

    print("tick  packet  event         entity")
    for event in events:
        print(
            f"{event.physical_tick:4}  {event.packet_id:6}  "
            f"{event.event_type.value:12}  {event.entity_id}"
        )
    final = states[-1]
    print(
        f"Replayed {len(events)} events through tick {final.tick}: "
        f"{final.counts.completed} completed, {final.counts.queued} queued, "
        f"{final.counts.in_transit} in transit."
    )


if __name__ == "__main__":
    main()
