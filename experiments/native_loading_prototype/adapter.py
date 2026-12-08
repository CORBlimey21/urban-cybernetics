# SPDX-License-Identifier: MPL-2.0
"""Isolated ctypes adapter. Does not patch, subclass, or replace the Python engine."""
from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
import hashlib
from pathlib import Path
import platform
import subprocess

HERE = Path(__file__).resolve().parent
NONE = 2**32 - 1
KINDS = ("instantiated", "link_entry", "link_exit", "queue_entry", "queue_exit", "completed", "cancelled")
STATES = {1: "in_transit", 2: "queued", 3: "completed", 4: "cancelled"}


@dataclass(frozen=True)
class LinkSpec:
    link_id: str
    lag: int = 1
    sending: int = 1
    receiving: int = 1
    storage: int = 100


@dataclass(frozen=True)
class DemandSpec:
    demand_id: str
    departure: int
    route: tuple[str, ...]


class CLink(ct.Structure):
    _fields_ = [(key, ct.c_uint32) for key in ("lag", "sending", "receiving", "storage")]


class CDemand(ct.Structure):
    _fields_ = [("departure", ct.c_uint64), ("offset", ct.c_uint32), ("length", ct.c_uint32)]


class CRouteStep(ct.Structure):
    _fields_ = [("link", ct.c_uint32), ("boundary", ct.c_uint32)]


class CEvent(ct.Structure):
    _fields_ = [("sequence", ct.c_uint64), ("tick", ct.c_uint64)] + [
        (key, ct.c_uint32) for key in ("packet", "link", "downstream", "kind")]


class CPacket(ct.Structure):
    _fields_ = [("entry_tick", ct.c_uint64), ("entry_sequence", ct.c_uint64)] + [
        (key, ct.c_uint32) for key in ("demand", "position", "previous", "next", "status", "queued", "queue_previous", "queue_next")]


def build() -> dict:
    directory = HERE / "build"
    directory.mkdir(exist_ok=True)
    library = directory / ("native.dylib" if platform.system() == "Darwin" else "native.so")
    flags = ["-std=c11", "-O3", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared"]
    sources = [HERE / "native.c", HERE / "native.h"]
    # Content-based build identity; no dependence on timestamp resolution.
    identity = hashlib.sha256(("clang " + " ".join(flags)).encode() + b"".join(p.read_bytes() for p in sources)).hexdigest()
    stamp = directory / "build.sha256"
    if not library.exists() or not stamp.exists() or stamp.read_text().strip() != identity:
        subprocess.run(["clang", *flags, str(sources[0]), "-o", str(library)], check=True)
        stamp.write_text(identity + "\n")
    return {"library": str(library), "compiler": subprocess.check_output(["clang", "--version"], text=True).splitlines()[0],
            "flags": flags, "build_identity": identity}


def load_library(path: str | None = None):
    library = ct.CDLL(path or build()["library"])
    signatures = {
        "np_create": ([ct.POINTER(CLink), ct.c_uint32, ct.POINTER(CDemand), ct.c_uint32,
                       ct.POINTER(CRouteStep), ct.c_uint32, ct.c_uint32], ct.c_void_p),
        "np_destroy": ([ct.c_void_p], None), "np_start": ([ct.c_void_p], ct.c_int),
        "np_advance": ([ct.c_void_p, ct.c_uint64], ct.c_int),
        "np_gate": ([ct.c_void_p, ct.c_uint32, ct.c_int], ct.c_int),
        "np_cancel": ([ct.c_void_p, ct.c_uint32], ct.c_int),
        "np_error": ([ct.c_void_p], ct.c_char_p),
        "np_tick": ([ct.c_void_p], ct.c_uint64),
        "np_event_count": ([ct.c_void_p], ct.c_size_t),
        "np_events": ([ct.c_void_p], ct.POINTER(CEvent)),
        "np_packet_count": ([ct.c_void_p], ct.c_uint32),
        "np_packets": ([ct.c_void_p], ct.POINTER(CPacket)),
        "np_demand_packet": ([ct.c_void_p, ct.c_uint32], ct.c_uint32),
        "np_link_head": ([ct.c_void_p, ct.c_uint32], ct.c_uint32),
        "np_occupancy": ([ct.c_void_p, ct.c_uint32], ct.c_uint32),
        "np_queue_head": ([ct.c_void_p, ct.c_uint32], ct.c_uint32),
    }
    for name, (args, result) in signatures.items():
        function = getattr(library, name)
        function.argtypes, function.restype = args, result
    return library


def _uint(value, bits, label, minimum=0):
    if type(value) is not int or not minimum <= value < 2**bits:
        raise ValueError(f"{label} must be an integer in [{minimum}, 2**{bits})")


class NativeRun:
    """Own a native run; all memory is released at context-manager exit.

    Supported: declared integer capacities, implicit global FIFO, static routes,
    initial demand submission, receiving gates, cancellation. No parity profile,
    explicit node policies, dynamic instructions or service-credit extensions.
    """

    def __init__(self, links, demands, *, library=None):
        self._engine = None
        self.links = tuple(sorted(links, key=lambda item: item.link_id))
        self.demands = tuple(demands)
        if not self.links or len({x.link_id for x in self.links}) != len(self.links):
            raise ValueError("links must be non-empty and uniquely named")
        if len({d.demand_id for d in self.demands}) != len(self.demands):
            raise ValueError("demand IDs must be unique")
        self.link_index = {link.link_id: i for i, link in enumerate(self.links)}
        for link in self.links:
            if not isinstance(link.link_id, str) or not link.link_id or "->" in link.link_id:
                raise ValueError("link IDs must be non-empty strings without the boundary delimiter")
            for field in ("lag", "sending", "receiving", "storage"):
                _uint(getattr(link, field), 32, field, 1 if field in ("lag", "storage") else 0)
        for demand in self.demands:
            if not isinstance(demand.demand_id, str) or not demand.demand_id:
                raise ValueError("demand IDs must be non-empty strings")
            _uint(demand.departure, 64, "departure")
            if not demand.route or not set(demand.route).issubset(self.link_index):
                raise ValueError("routes must be non-empty and reference known links")
        pairs = sorted({pair for d in self.demands for pair in zip(d.route, d.route[1:])})
        boundaries = {pair: i for i, pair in enumerate(pairs)}
        routes, pooled, cdemands = [], {}, []
        for demand in self.demands:
            route = tuple(demand.route)
            if route not in pooled:
                pooled[route] = len(routes)
                routes.extend(CRouteStep(self.link_index[link], boundaries[(link, route[i+1])] if i+1<len(route) else NONE)
                              for i, link in enumerate(route))
            cdemands.append(CDemand(demand.departure, pooled[route], len(route)))
        for length in (len(routes), len(self.demands), len(self.links), len(pairs)):
            _uint(length, 32, "input length")
        self.lib = library or load_library()
        self._engine = self.lib.np_create((CLink*len(self.links))(*(CLink(x.lag,x.sending,x.receiving,x.storage) for x in self.links)),
                                         len(self.links), (CDemand*len(cdemands))(*cdemands), len(cdemands),
                                         (CRouteStep*len(routes))(*routes), len(routes), len(pairs))
        if not self._engine:
            raise RuntimeError("native allocation or configuration failed")

    def _call(self, name, *args):
        if not self._engine:
            raise RuntimeError("native run is closed")
        if getattr(self.lib, name)(self._engine, *args):
            error = self.lib.np_error(self._engine).decode()
            raise ValueError(error or f"{name}: operation rejected")

    def start(self):
        self._call("np_start")

    def advance(self, ticks=1):
        _uint(ticks, 64, "ticks")
        self._call("np_advance", ticks)

    def gate(self, link_id, is_open):
        if type(is_open) is not bool:
            raise ValueError("is_open must be a bool")
        self._call("np_gate", self.link_index[link_id], is_open)

    def cancel(self, packet_id):
        if not isinstance(packet_id, str) or not packet_id.startswith("P") or not packet_id[1:].isdigit():
            raise ValueError("expected a packet ID P<number>")
        number = int(packet_id[1:])
        _uint(number, 32, "packet number", 1)
        self._call("np_cancel", number-1)

    @property
    def tick(self):
        if not self._engine:
            raise RuntimeError("native run is closed")
        return self.lib.np_tick(self._engine)

    def events(self):
        self.tick  # enforce lifetime before pointer access
        pointer = self.lib.np_events(self._engine)
        result = []
        for i in range(self.lib.np_event_count(self._engine)):
            event = pointer[i]
            entity = self.links[event.link].link_id
            if event.kind in (3, 4):
                entity = "boundary:" + entity + "->" + self.links[event.downstream].link_id
            result.append((event.sequence, f"P{event.packet+1}", KINDS[event.kind], entity, event.tick))
        return result

    def snapshot(self):
        self.tick
        pointer = self.lib.np_packets(self._engine)
        packets, membership = {}, {}
        for i in range(self.lib.np_packet_count(self._engine)):
            p = pointer[i]
            d = self.demands[p.demand]
            packets[f"P{i+1}"] = {"demand": d.demand_id, "position": p.position, "state": STATES[p.status]}
        for i, link in enumerate(self.links):
            ids, p = [], self.lib.np_link_head(self._engine, i)
            while p != NONE:
                ids.append(f"P{p+1}")
                p = pointer[p].next
            assert len(ids) == self.lib.np_occupancy(self._engine, i)
            membership[link.link_id] = ids
        pending = [d.demand_id for i,d in enumerate(self.demands) if self.lib.np_demand_packet(self._engine,i)==NONE]
        queues, upstream = {}, {}
        for i,link in enumerate(self.links):
            p=self.lib.np_queue_head(self._engine,i)
            ids=[]
            while p!=NONE:
                packet=pointer[p]
                route=self.demands[packet.demand].route
                boundary="boundary:"+route[packet.position]+"->"+route[packet.position+1]
                queues.setdefault(boundary,[]).append(f"P{p+1}")
                ids.append(f"P{p+1}")
                p=packet.queue_next
            if ids:upstream[link.link_id]=ids
        return {"tick": self.tick, "packets": packets, "links": membership, "pending": pending,
                "queues": queues,"upstream_queues":upstream}

    def close(self):
        if self._engine:
            self.lib.np_destroy(self._engine)
            self._engine = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def __del__(self):
        self.close()
