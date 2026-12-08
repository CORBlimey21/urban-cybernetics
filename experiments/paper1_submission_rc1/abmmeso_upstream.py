# SPDX-License-Identifier: MPL-2.0
"""Run the pinned ABMMeso modules as a separately acquired comparison model."""

from importlib import import_module
import subprocess
import sys

UPSTREAM_COMMIT = "80ac0fa290a45ba024829b2f47283cad98c55157"
_CLASSES = {
    "Trip": "demand.trip",
    "Link": "discrete.link",
    "OriginNode": "discrete.originNode",
    "DestinationNode": "discrete.destinationNode",
    "OneToOneNode": "discrete.oneToOneNode",
    "DivergeNode": "discrete.divergeNode",
    "MergeNode": "discrete.mergeNode",
    "SimulationRunner": "simulationengine.simulationRunner",
}


def models(checkout):
    checkout = checkout.resolve()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

    if git("rev-parse", "HEAD") != UPSTREAM_COMMIT or git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"Use a clean ABMMeso checkout at {UPSTREAM_COMMIT}")
    sys.path.insert(0, str(checkout))
    imported = {}
    for name, path in _CLASSES.items():
        module = import_module(path)
        if not checkout.joinpath(*path.split(".")).with_suffix(".py").samefile(module.__file__):
            raise ValueError(f"Unexpected origin for ABMMeso module {path}")
        imported[name] = getattr(module, name)
    return imported


def curves(model, case, rows, end, dt, *, routes=None, ceil_lag=False):
    base = model["Link"]

    class CeilLag(base):
        def start(self, time_step, total_time):
            from math import ceil

            super().start(time_step, total_time)
            self.T1 = max(1, ceil(self.length / (self.vf * time_step)))
            self.T2 = max(1, ceil(self.length / (self.w * time_step)))

    link_class = CeilLag if ceil_lag else base
    lane_drop = case.startswith("lane_drop")
    diverge = case.startswith("diverge")
    count = 2 if lane_drop else 3
    links = [
        link_class(link_id=i, length=150, vf=30.0, w=6.0,
                   kj=0.2 if i == 1 and (lane_drop or diverge) else 0.1, initial_capacity=0)
        for i in range(1, count + 1)
    ]
    trips = {1: [], 2: []}
    for index, row in enumerate(rows):
        if routes is not None:
            route = [1, int(routes[index][1:])]
        else:
            route = [int(link) for link in row["route"].split("-")] if row["route"] else None
        trips[int(row["origin"])].append(model["Trip"](
            trip_id=int(row["trip_id"]), start=float(row["start_s"]), route=route,
        ))
    a, b = links[:2]
    first = model["OriginNode"](1, a, trips[1])
    if lane_drop:
        nodes = [first, model["OneToOneNode"](2, a, b), model["DestinationNode"](3, b)]
    elif diverge:
        c = links[2]
        nodes = [first, model["DivergeNode"](2, a, [b, c]),
                 model["DestinationNode"](3, b), model["DestinationNode"](4, c)]
    else:
        c = links[2]
        priority = [0, 1] if "equal" in case and "unequal" not in case else [0, 0, 0, 1]
        nodes = [first, model["OriginNode"](2, b, trips[2]),
                 model["MergeNode"](3, c, [a, b], priority), model["DestinationNode"](4, c)]
    model["SimulationRunner"](links=links, nodes=nodes, time_step=dt, total_time=end).run()
    values = {}
    for i, link in enumerate(links, start=1):
        values[f"F{i}"] = [int(value) for value in link.cumulative_inflows]
        values[f"G{i}"] = [int(value) for value in link.cumulative_outflows]
        if lane_drop:
            values[f"N{i}"] = [a - b for a, b in zip(values[f"F{i}"], values[f"G{i}"], strict=True)]
    return values
