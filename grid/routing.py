"""Daily last-mile routing with VROOM: multi-depot (EDC + active hubs), VAN/TRUCK, time windows, skills,
two capacity dimensions [van volume, truck Supplainer slots], 540 min max driving. Breaks are simulated afterwards
and deadline overruns repaired by tightening the affected job windows."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import vroom

from .data import Network, weekday_name
from .matrix import Matrix
from .schedule import Tour, Visit, drive_with_breaks, simulate

BIG = 10**7
VOL_SCALE = 1000          # van volume in thousandths of a unit
_MAT_CACHE: dict = {}


def _matrices(M: Matrix, net: Network):
    key = (M.note, M.dur_s.shape, round(float(M.dur_s.sum()), 3), round(float(M.dist_m.sum()), 3))  # content-based
    if key not in _MAT_CACHE:
        n = len(M.ids)
        is_branch = np.array([net.node_type(x) == "BRANCH" for x in M.ids])
        out = {}
        for vid, v in net.vehicles.items():
            dur = np.rint(M.dur_s / v.speed_factor).astype(int)
            dist = np.rint(M.dist_m).astype(int)
            cost = np.rint(M.dist_m / 1000.0 * v.eur_km * 100).astype(int) + np.where(is_branch, int(round(v.eur_stop * 100)), 0)[None, :]
            np.fill_diagonal(cost, 0)
            cost[:, ~is_branch] = np.rint(M.dist_m[:, ~is_branch] / 1000.0 * v.eur_km * 100).astype(int)
            out[vid] = (dur.tolist(), dist.tolist(), cost.tolist())
        _MAT_CACHE[key] = out
    return _MAT_CACHE[key]


@dataclass
class LastMileResult:
    tours: list[Tour]
    unassigned: list[str]
    late_keys: set[str] = field(default_factory=set)
    repairs: int = 0


def day_base_earliest() -> int:
    """Branch arrivals must fall on the delivery day itself (Tue-Sat calendar), i.e. from 00:00."""
    return 1440 * 60


def day_base_deadline(net: Network, strict: bool) -> int:
    cutoff = net.rules["branch_delivery_cutoff"]
    return (1440 + cutoff) * 60 if strict else (2 * 1440) * 60 - 60


def _solve_once(jobs: pd.DataFrame, origins: dict[str, float], M: Matrix, net: Network, level: int, threads: int,
                deadlines: dict[str, int], fleet: dict[str, int], forced: dict[str, str] | None = None,
                hub_fixed: float = 0.0):
    """forced: job_key -> origin that must serve it (encoded as a VROOM skill per origin)."""
    forced = forced or {}
    inp = vroom.Input()
    for vid, (dur, dist, cost) in _matrices(M, net).items():
        inp.set_durations_matrix(vid, dur)
        inp.set_distances_matrix(vid, dist)
        inp.set_costs_matrix(vid, cost)
    meta = {}
    vid_counter = 0
    max_drive = int(net.rules["max_daily_drive"] * 60)
    for o, start in origins.items():
        for vt, cnt in fleet.items():
            v = net.vehicles[vt]
            cap = [int(v.capacity * VOL_SCALE), BIG] if not v.slot_based else [BIG, int(v.capacity)]
            for _ in range(cnt):
                vid_counter += 1
                meta[vid_counter] = (o, vt)
                inp.add_vehicle(vroom.Vehicle(
                    vid_counter, start=M.index[o], end=M.index[o], profile=vt, capacity=cap,
                    skills=({1} if vt == "VAN" else set()) | {1000 + M.index[o]}, time_window=vroom.TimeWindow(int(start), int(start) + 86400),
                    max_travel_time=max_drive,
                    costs=vroom.VehicleCosts(fixed=int(round(hub_fixed * 100)) if o != net.edc_id else 0)))
    jmeta = {}
    for k, r in enumerate(jobs.itertuples(index=False), start=1):
        jmeta[k] = r
        inp.add_job(vroom.Job(
            k, location=M.index[r.branch_id], default_service=int(net.rules["unload_minutes"] * 60),
            delivery=[int(math.ceil(r.volume * VOL_SCALE - 1e-6)), int(r.slots)],
            skills=(set() if r.truck_ok else {1}) | ({1000 + M.index[forced[r.job_key]]} if r.job_key in forced else set()) or None,
            time_windows=[vroom.TimeWindow(day_base_earliest(), int(deadlines[r.job_key]))]))
    sol = inp.solve(exploration_level=level, nb_threads=threads)
    routes = []
    df = sol.routes
    for vid, g in df.groupby("vehicle_id"):
        jobs_in = [jmeta[int(i)] for t, i in zip(g["type"], g["id"]) if str(t) == "job"]
        if jobs_in:
            o, vt = meta[int(vid)]
            routes.append((o, vt, jobs_in))
    assigned = {r.job_key for _, _, js in routes for r in js}
    unassigned = [r.job_key for r in jobs.itertuples() if r.job_key not in assigned]
    used = {}
    for o, vt, _ in routes:
        used[(o, vt)] = used.get((o, vt), 0) + 1
    return routes, unassigned, used


def solve_lastmile(wd: int, jobs: pd.DataFrame, origins: dict[str, float], M: Matrix, net: Network,
                   level: int = 5, threads: int = 8, strict: bool = True, tag: str = "",
                   break_headroom: bool = True, forced: dict[str, str] | None = None,
                   hub_fixed: float = 0.0) -> LastMileResult:
    if jobs.empty:
        return LastMileResult([], [])
    wdn = weekday_name(wd)
    exact = {r.job_key: day_base_deadline(net, strict and r.strict) for r in jobs.itertuples()}
    # A tour needs at most one R010 break before its last drop (<= 540 min driving in total), so solving against
    # cutoff - break_duration makes the simulated schedule (with breaks) on time by construction.
    headroom = int(net.rules["break_duration"] * 60) if break_headroom else 0
    deadlines = {k: v - headroom if (strict and v == day_base_deadline(net, True)) else v for k, v in exact.items()}
    n = len(jobs)
    per_origin = max(1, len(origins))
    fleet = {"VAN": max(8, math.ceil(n / per_origin * 0.35)), "TRUCK": max(3, math.ceil(n / per_origin * 0.08))}
    repairs = 0
    for attempt in range(4):
        routes, unassigned, used = _solve_once(jobs, origins, M, net, level, threads, deadlines, fleet, forced,
                                               hub_fixed)
        if any(c >= fleet[vt] for (o, vt), c in used.items()):
            fleet = {k: v * 2 for k, v in fleet.items()}       # unlimited fleet: never let the cap bind
            continue
        tours, overrun = [], {}
        counters: dict[tuple, int] = {}
        for o, vt, js in routes:
            k = counters[(o, vt)] = counters.get((o, vt), 0) + 1
            short = "E" if o == net.edc_id else o.replace("HUB_", "H")
            tid = f"{wdn}-{short}-{vt[0]}-{k:02d}{tag}"
            visits = [Visit(r.branch_id, r.volume, int(r.slots), "DELIVERY", [r.job_key], exact[r.job_key],
                            day_base_earliest()) for r in js]
            t = simulate(tid, wd, vt, o, "LASTMILE", visits, origins[o], M, net)
            for s in t.stops:
                if s.kind == "DELIVERY":
                    dl = exact[s.job_keys[0]]
                    if s.arrival_s > dl + 0.5:
                        overrun[s.job_keys[0]] = s.arrival_s - dl
            tours.append(t)
        if not overrun:
            return LastMileResult(tours, unassigned, repairs=repairs)
        repairs += 1
        for jk, over in overrun.items():
            deadlines[jk] = int(min(deadlines[jk], exact[jk] - over) - 60)
    # repair budget exhausted: keep last plan, overruns are reported as late (never hidden)
    late = set(overrun)
    return LastMileResult(tours, unassigned, late, repairs)


def diagnose(job_branch: str, origins: dict[str, float], M: Matrix, net: Network, strict: bool) -> str:
    """Plain-language reason why a branch could not be served from any active origin."""
    if not origins:
        return "no active origin"
    van = net.vehicles["VAN"]
    deadline = day_base_deadline(net, strict)
    parts = []
    for o, start in origins.items():
        out, back = M.drive_min(o, job_branch, van.speed_factor), M.drive_min(job_branch, o, van.speed_factor)
        rt = out + back
        arr = max(start + drive_with_breaks(out, net) * 60, day_base_earliest())
        if rt > net.rules["max_daily_drive"]:
            parts.append(f"round trip from {o} = {rt:.0f} min > {net.rules['max_daily_drive']}")
        elif arr > deadline:
            parts.append(f"earliest arrival from {o} {int(arr // 3600) % 24:02d}:{int(arr % 3600 // 60):02d} after cutoff")
        else:
            parts.append(f"reachable from {o} but did not fit")
    return "; ".join(parts)


def reachable(job_branch: str, origins: dict[str, float], M: Matrix, net: Network, strict: bool = True) -> bool:
    van = net.vehicles["VAN"]
    deadline = day_base_deadline(net, strict)
    for o, start in origins.items():
        out, back = M.drive_min(o, job_branch, van.speed_factor), M.drive_min(job_branch, o, van.speed_factor)
        if out + back <= net.rules["max_daily_drive"] and max(start + drive_with_breaks(out, net) * 60, day_base_earliest()) <= deadline:
            return True
    return False
