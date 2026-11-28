"""EDC -> hub supply: legality, hub freight-ready times, and the cheapest linehaul plan for given hub volumes."""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from .data import Network
from .matrix import Matrix
from .schedule import Tour, Visit, drive_with_breaks, simulate


@dataclass
class LHOption:
    hub: str
    mode: str                 # TRUCK_DIRECT | TRUCK_RELAY | VAN_DIRECT
    via: str | None
    arrival_s: float          # arrival at hub (day base)
    legal: bool
    reason: str

    @property
    def ready_s(self) -> float:  # filled by caller with unload + transfer
        return self.arrival_s


def _rt_ok(M: Matrix, net: Network, a: str, b: str, vehicle: str) -> tuple[bool, float]:
    sf = net.vehicles[vehicle].speed_factor
    rt = M.drive_min(a, b, sf) + M.drive_min(b, a, sf)
    return rt <= net.rules["max_daily_drive"] + 1e-6, rt


def hub_options(net: Network, M: Matrix, active_hubs: list[str], start_s: float) -> dict[str, list[LHOption]]:
    E = net.edc_id
    unload = net.rules["unload_minutes"]
    opts: dict[str, list[LHOption]] = {}
    for h in active_hubs:
        lst = []
        for veh, mode in (("TRUCK", "TRUCK_DIRECT"), ("VAN", "VAN_DIRECT")):
            ok, rt = _rt_ok(M, net, E, h, veh)
            arr = start_s + drive_with_breaks(M.drive_min(E, h, net.vehicles[veh].speed_factor), net) * 60
            lst.append(LHOption(h, mode, None, arr, ok, f"{veh} round trip EDC-{h} = {rt:.0f} min"))
        for g in active_hubs:
            if g == h:
                continue
            ok1, rt1 = _rt_ok(M, net, E, g, "TRUCK")
            ok2, rt2 = _rt_ok(M, net, g, h, "TRUCK")
            arr_g = start_s + drive_with_breaks(M.drive_min(E, g, net.vehicles["TRUCK"].speed_factor), net) * 60
            dep_g = arr_g + (unload + int(net.hubs.at[g, "transfer_minutes"])) * 60
            arr = dep_g + drive_with_breaks(M.drive_min(g, h, net.vehicles["TRUCK"].speed_factor), net) * 60
            lst.append(LHOption(h, "TRUCK_RELAY", g, arr, ok1 and ok2,
                                f"TRUCK relay via {g}: round trips {rt1:.0f} / {rt2:.0f} min"))
        opts[h] = lst
    return opts


def hub_ready_times(net: Network, M: Matrix, active_hubs: list[str], start_s: float):
    """Freight-ready time per hub. Trucks are preferred (cheapest per unit); vans only if no truck route is legal.
    Returns {hub: (ready_s | None, option | None, reason)}."""
    unload = net.rules["unload_minutes"]
    opts = hub_options(net, M, active_hubs, start_s)
    out = {}
    for h, lst in opts.items():
        trucks = sorted([o for o in lst if o.legal and o.mode != "VAN_DIRECT"], key=lambda o: o.arrival_s)
        vans = [o for o in lst if o.legal and o.mode == "VAN_DIRECT"]
        pick = trucks[0] if trucks else (vans[0] if vans else None)
        if pick is None:
            out[h] = (None, None, "; ".join(o.reason for o in lst) + " -> no legal linehaul")
        else:
            ready = pick.arrival_s + (unload + int(net.hubs.at[h, "transfer_minutes"])) * 60
            out[h] = (ready, pick, pick.reason)
    return out, opts


def plan_linehaul(net: Network, M: Matrix, wd: int, wdname: str, volumes: dict[str, float],
                  ready: dict[str, float], opts: dict[str, list[LHOption]], start_s: float) -> tuple[list[Tour], float]:
    """Cheapest legal combination of linehaul options that delivers each hub's volume by its ready time."""
    E = net.edc_id
    unload = net.rules["unload_minutes"]
    truck, van = net.vehicles["TRUCK"], net.vehicles["VAN"]
    used = [h for h, v in volumes.items() if v > 1e-9]
    if not used:
        return [], 0.0
    choices = []
    for h in used:
        trf = int(net.hubs.at[h, "transfer_minutes"])
        c = [o for o in opts[h] if o.legal and o.arrival_s + (unload + trf) * 60 <= ready[h] + 1]
        choices.append(c)
    best: tuple[float, list[Tour]] | None = None
    for combo in itertools.product(*choices):
        tours: list[Tour] = []
        counter = itertools.count(1)
        sel = dict(zip(used, combo))
        # freight that must be trucked EDC -> g (own volume + relay volume passing through g)
        to_g_slots: dict[str, list[tuple[str, float, int]]] = {}
        for h, o in sel.items():
            v = volumes[h]
            s = math.ceil(v / truck.slot_volume - 1e-9)
            if o.mode == "TRUCK_DIRECT":
                to_g_slots.setdefault(h, []).append((h, v, s))
            elif o.mode == "TRUCK_RELAY":
                to_g_slots.setdefault(o.via, []).append((h, v, s))
        for g, parts in to_g_slots.items():
            tot_slots = sum(p[2] for p in parts)
            tot_vol = sum(p[1] for p in parts)
            n = math.ceil(tot_slots / truck.capacity)
            for k in range(n):
                ss = tot_slots // n + (1 if k < tot_slots % n else 0)
                vs = tot_vol * ss / tot_slots
                tours.append(simulate(f"{wdname}-LH-TRK-{next(counter):02d}", wd, "TRUCK", E, "LINEHAUL",
                                      [Visit(g, vs, ss, "HUB_UNLOAD")], start_s, M, net))
        for h, o in sel.items():
            v = volumes[h]
            if o.mode == "VAN_DIRECT":
                n = math.ceil(v / van.capacity - 1e-9)
                for _ in range(n):
                    tours.append(simulate(f"{wdname}-LH-VAN-{next(counter):02d}", wd, "VAN", E, "LINEHAUL",
                                          [Visit(h, v / n, 0, "HUB_UNLOAD")], start_s, M, net))
            elif o.mode == "TRUCK_RELAY":
                g = o.via
                arr_g = start_s + drive_with_breaks(M.drive_min(E, g, truck.speed_factor), net) * 60
                dep_g = arr_g + (unload + int(net.hubs.at[g, "transfer_minutes"])) * 60
                s = math.ceil(v / truck.slot_volume - 1e-9)
                n = math.ceil(s / truck.capacity)
                for _ in range(n):
                    tours.append(simulate(f"{wdname}-LH-TRK-{next(counter):02d}", wd, "TRUCK", g, "LINEHAUL",
                                          [Visit(h, v / n, math.ceil(s / n), "HUB_UNLOAD")], dep_g, M, net))
        cost = sum(sum(t.cost_parts(net)) for t in tours)
        if best is None or cost < best[0] - 1e-9:
            best = (cost, tours)
    if best is None:
        raise RuntimeError(f"{wdname}: no legal linehaul for hubs {used}")
    return best[1], best[0]
