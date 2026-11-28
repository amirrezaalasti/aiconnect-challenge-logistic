"""Tour timing: driving, R009/R010 breaks, R008 unloading. Shared by last-mile and linehaul tours.

Time base for one delivery day: seconds since 00:00 of the calendar day BEFORE the delivery day
(so EDC readiness 20:00 = 72000 s and the 08:00 cutoff = 115200 s).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .data import Network
from .matrix import Matrix


@dataclass
class Visit:
    node: str
    volume: float
    slots: int
    kind: str = "DELIVERY"          # DELIVERY | HUB_UNLOAD
    job_keys: list[str] = field(default_factory=list)
    deadline_s: int | None = None
    earliest_s: int | None = None


@dataclass
class Stop:
    stop_no: int
    node_id: str
    node_type: str                  # EDC | HUB | BRANCH | BREAK
    kind: str                       # START | DELIVERY | HUB_UNLOAD | BREAK | END
    arrival_s: float
    departure_s: float
    unloaded_volume: float = 0.0
    charged: bool = False
    job_keys: list[str] = field(default_factory=list)


@dataclass
class Leg:
    leg_no: int
    from_id: str
    to_id: str
    distance_km: float
    driving_minutes: float
    volume_units: float
    occupied_slots: int


@dataclass
class Tour:
    tour_id: str
    wd: int
    vehicle: str
    origin: str
    kind: str                       # LASTMILE | LINEHAUL
    stops: list[Stop]
    legs: list[Leg]
    late_pass: bool = False

    def cost_parts(self, net: Network) -> tuple[float, float]:
        v = net.vehicles[self.vehicle]
        dist = sum(l.distance_km for l in self.legs) * v.eur_km
        stops = sum(1 for s in self.stops if s.charged) * v.eur_stop
        return dist, stops

    @property
    def drive_minutes(self) -> float:
        return sum(l.driving_minutes for l in self.legs)


def drive_with_breaks(minutes: float, net: Network, cont0: float = 0.0) -> float:
    """Elapsed minutes for a drive of `minutes`, inserting breaks after max_continuous_drive."""
    maxc, brk = net.rules["max_continuous_drive"], net.rules["break_duration"]
    elapsed, cont, rem = 0.0, cont0, minutes
    while cont + rem > maxc + 1e-9:
        part = maxc - cont
        elapsed += part + brk
        rem -= part
        cont = 0.0
    return elapsed + rem


def simulate(tour_id: str, wd: int, vehicle: str, origin: str, kind: str, visits: list[Visit], start_s: float,
             M: Matrix, net: Network) -> Tour:
    v = net.vehicles[vehicle]
    maxc, brk = net.rules["max_continuous_drive"], net.rules["break_duration"]
    unload = net.rules["unload_minutes"]
    t, cont = float(start_s), 0.0
    stops = [Stop(1, origin, net.node_type(origin), "START", t, t)]
    legs: list[Leg] = []
    vol = sum(x.volume for x in visits)
    slots = sum(x.slots for x in visits)
    prev = origin
    seq = visits + [Visit(origin, 0.0, 0, "END")]
    for x in seq:
        d = M.drive_min(prev, x.node, v.speed_factor)
        legs.append(Leg(len(legs) + 1, prev, x.node, M.km(prev, x.node), d, max(vol, 0.0), max(slots, 0)))
        rem = d
        while cont + rem > maxc + 1e-9:
            part = maxc - cont
            t += part * 60
            rem -= part
            stops.append(Stop(len(stops) + 1, "BREAK", "BREAK", "BREAK", t, t + brk * 60))
            t += brk * 60
            cont = 0.0
        t += rem * 60
        cont += rem
        if x.earliest_s is not None and t < x.earliest_s:
            wait = x.earliest_s - t          # wait before arriving (e.g. delivery day starts at 00:00)
            t = float(x.earliest_s)
            if wait >= brk * 60:
                cont = 0.0
        if x.kind == "END":
            stops.append(Stop(len(stops) + 1, origin, net.node_type(origin), "END", t, t))
        else:
            dep = t + unload * 60
            stops.append(Stop(len(stops) + 1, x.node, net.node_type(x.node), x.kind, t, dep, x.volume, True,
                              list(x.job_keys)))
            t = dep
            vol -= x.volume
            slots -= x.slots
        prev = x.node
    return Tour(tour_id, wd, vehicle, origin, kind, stops, legs)
