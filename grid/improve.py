"""Exact-constraint ALNS post-optimiser for one delivery day.

VROOM cannot model the R009/R010 break rule, so the routing step solves against deadlines with 45 min of headroom.
This module starts from that plan and improves it with ruin-and-recreate + simulated annealing, checking every
candidate route against the exact rules: capacity (van volume / truck slots), truck access, delivery-day window
(00:00 to cutoff), R008 dwell, R009/R010 breaks, R011 540 min driving and return to origin.
"""
from __future__ import annotations

import math
import random
import time

import numpy as np
import pandas as pd

from .data import Network
from .matrix import Matrix

_MCACHE: dict = {}


def _mats(M: Matrix, net: Network):
    key = (M.note, M.dur_s.shape, round(float(M.dur_s.sum()), 3))
    if key not in _MCACHE:
        _MCACHE[key] = (
            {vt: (M.dur_s / v.speed_factor / 60.0).tolist() for vt, v in net.vehicles.items()},
            (M.dist_m / 1000.0).tolist())
    return _MCACHE[key]


class DayProblem:
    def __init__(self, jobs: pd.DataFrame, origins: dict[str, float], M: Matrix, net: Network, deadline_min: dict,
                 earliest_min: float):
        self.D, self.KM = _mats(M, net)
        self.net = net
        self.vt = {vt: v for vt, v in net.vehicles.items()}
        self.R = net.rules
        self.keys = list(jobs.job_key)
        self.node = [M.index[b] for b in jobs.branch_id]
        self.vol = list(jobs.volume.astype(float))
        self.slots = list(jobs.slots.astype(int))
        self.truck_ok = list(jobs.truck_ok.astype(bool))
        self.deadline = [deadline_min[k] for k in self.keys]
        self.earliest = earliest_min
        self.origins = {M.index[o]: s / 60.0 for o, s in origins.items()}
        self.origin_name = {M.index[o]: o for o in origins}
        self.n = len(self.keys)
        # nearest neighbours for related removal
        # linehaul awareness: each hub origin pays ceil(slots/38) direct truck round trips for its volume
        tr = net.vehicles["TRUCK"]
        edc = M.index[net.edc_id]
        self.truck = tr
        self.hub_trip = {oi: (self.KM[edc][oi] + self.KM[oi][edc]) * tr.eur_km + tr.eur_stop
                         for oi in self.origins if oi != edc}
        km = np.array(self.KM)[np.ix_(self.node, self.node)]
        self.near = np.argsort(km + km.T, axis=1).tolist()

    def route_cost(self, o: int, vt: str, seq: list[int]) -> float:
        """Exact cost of a route, or +inf when any rule is violated."""
        if not seq:
            return 0.0
        v = self.vt[vt]
        if v.slot_based:
            if sum(self.slots[j] for j in seq) > v.capacity:
                return math.inf
            if not all(self.truck_ok[j] for j in seq):
                return math.inf
        elif sum(self.vol[j] for j in seq) > v.capacity + 1e-9:
            return math.inf
        D, KM = self.D[vt], self.KM
        maxc, brk, unload = self.R["max_continuous_drive"], self.R["break_duration"], self.R["unload_minutes"]
        t, cont, drive, km = self.origins[o], 0.0, 0.0, 0.0
        prev = o
        for j in seq:
            nd = self.node[j]
            d = D[prev][nd]
            rem = d
            while cont + rem > maxc + 1e-9:
                part = maxc - cont
                t += part + brk
                rem -= part
                cont = 0.0
            t += rem
            cont += rem
            drive += d
            km += KM[prev][nd]
            if t < self.earliest:
                if self.earliest - t >= brk:
                    cont = 0.0
                t = self.earliest
            if t > self.deadline[j] + 1e-6:
                return math.inf
            t += unload
            prev = nd
        drive += D[prev][o]
        km += KM[prev][o]
        if drive > self.R["max_daily_drive"] + 1e-6:
            return math.inf
        return km * v.eur_km + len(seq) * v.eur_stop


def _total(prob, routes):
    cost = sum(r[3] for r in routes)
    for oi, trip in prob.hub_trip.items():
        vol = sum(prob.vol[j] for r in routes if r[0] == oi for j in r[2])
        if vol > 1e-9:
            slots = math.ceil(vol / prob.truck.slot_volume - 1e-9)
            cost += math.ceil(slots / prob.truck.capacity) * trip
    return cost


def improve_day(jobs: pd.DataFrame, routes_in: list[tuple[str, str, list[str]]], origins: dict[str, float],
                M: Matrix, net: Network, deadline_min: dict, earliest_min: float, seconds: float, seed: int = 7,
                pending: list[str] | None = None):
    """routes_in: [(origin, vehicle, [job_key, ...])]; pending: job keys still to insert.
    Routes that break a rule are repaired by moving their largest drops to `pending`, which are then inserted exactly.
    Returns (routes, gain_vs_repaired_start, iterations) or None when some job cannot be placed legally."""
    prob = DayProblem(jobs, origins, M, net, deadline_min, earliest_min)
    kidx = {k: i for i, k in enumerate(prob.keys)}
    oidx = {n: i for i, n in prob.origin_name.items()}
    rnd = random.Random(seed)
    vts = list(net.vehicles)

    def insert_all(rs, pool):
        rnd.shuffle(pool)
        pool.sort(key=lambda j: -prob.vol[j] if rnd.random() < 0.5 else 0)
        for j in pool:
            bestd, bestp = math.inf, None
            for ri, r in enumerate(rs):
                if prob.vt[r[1]].slot_based and not prob.truck_ok[j]:
                    continue
                seq = r[2]
                for p in range(len(seq) + 1):
                    if rnd.random() < 0.02:     # blinks (SISR) diversify the greedy insertion
                        continue
                    c = prob.route_cost(r[0], r[1], seq[:p] + [j] + seq[p:])
                    d = c - r[3]
                    if d < bestd:
                        bestd, bestp = d, (ri, p, c)
            for oi in prob.origins:
                for vt in vts:
                    if prob.vt[vt].slot_based and not prob.truck_ok[j]:
                        continue
                    c = prob.route_cost(oi, vt, [j])
                    if c < bestd:
                        bestd, bestp = c, (-1, oi, vt, c)
            if bestp is None:
                return False
            if bestp[0] == -1:
                rs.append([bestp[1], bestp[2], [j], bestp[3]])
            else:
                ri, p, c = bestp
                rs[ri][2].insert(p, j)
                rs[ri][3] = c
        return True

    routes, todo = [], [kidx[k] for k in (pending or []) if k in kidx]
    for o, vt, ks in routes_in:
        seq = [kidx[k] for k in ks if k in kidx]
        oi = oidx[o]
        c = prob.route_cost(oi, vt, seq)
        while seq and math.isinf(c):
            j = max(seq, key=lambda x: prob.vol[x])
            seq.remove(j)
            todo.append(j)
            c = prob.route_cost(oi, vt, seq)
        if seq:
            routes.append([oi, vt, seq, c])
    placed = {j for r in routes for j in r[2]} | set(todo)
    todo += [j for j in range(prob.n) if j not in placed]
    if todo and not insert_all(routes, todo):
        return None
    start_cost = best_cost = cur_cost = _total(prob, routes)
    best = [[r[0], r[1], list(r[2]), r[3]] for r in routes]

    t_end = time.time() + seconds
    T0 = 0.004 * start_cost / max(1, len(routes))
    it = 0
    while time.time() < t_end:
        it += 1
        temp = T0 * max(0.02, (t_end - time.time()) / seconds)
        rs = [[r[0], r[1], list(r[2]), r[3]] for r in routes]
        removed: list[int] = []
        if rnd.random() < 0.15 and len(rs) > 1:      # route removal: try to save a whole tour
            ri = min(range(len(rs)), key=lambda i: len(rs[i][2]) + rnd.random() * 3)
            removed += rs[ri][2]
            rs[ri][2] = []
        else:                                         # related (string) removal around a random seed
            q = rnd.randint(4, min(14, prob.n))
            for j in prob.near[rnd.randrange(prob.n)][: q * 2]:
                if len(removed) >= q:
                    break
                for r in rs:
                    if j in r[2]:
                        r[2].remove(j)
                        removed.append(j)
                        break
        for r in rs:
            r[3] = prob.route_cost(r[0], r[1], r[2])
        rs = [r for r in rs if r[2]]
        if not insert_all(rs, removed):
            continue
        new_cost = _total(prob, rs)
        if new_cost < cur_cost - 1e-6 or rnd.random() < math.exp(-(new_cost - cur_cost) / max(temp, 1e-9)):
            routes, cur_cost = rs, new_cost
            if new_cost < best_cost - 1e-6:
                best_cost = new_cost
                best = [[r[0], r[1], list(r[2]), r[3]] for r in rs]
    out = [(prob.origin_name[r[0]], r[1], [prob.keys[j] for j in r[2]]) for r in best if r[2]]
    return out, start_cost - best_cost, it
