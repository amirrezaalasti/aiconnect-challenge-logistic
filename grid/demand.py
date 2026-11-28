"""Demand packets, delivery windows, day removal rescheduling and packet-to-day assignment.

Day axis: absolute integer days, 0 = Monday of the planning week (negative = preceding weeks).
Time axis: absolute minutes = day * 1440 + minute of day.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .config import Assumptions, Controls
from .data import DAY_KEYS, Network


# ---------------------------------------------------------------------------------------------
# Calendar helpers
# ---------------------------------------------------------------------------------------------
def prev_delivery(day: int, cal: frozenset[int]) -> int:
    """Latest delivery day strictly before `day`."""
    d = day - 1
    for _ in range(21):
        if d % 7 in cal:
            return d
        d -= 1
    raise ValueError("empty delivery calendar")


def first_delivery_after(abs_min: int, cal: frozenset[int]) -> int:
    """First delivery day whose overnight run can carry freight ready at abs_min (ready on the evening before)."""
    d = abs_min // 1440 + 1
    for _ in range(21):
        if d % 7 in cal:
            return d
        d += 1
    raise ValueError("empty delivery calendar")


def deadline_day(appt: int, cal: frozenset[int], short: bool, net: Network, a: Assumptions) -> int:
    """Delivery day on which glass must arrive (by branch_delivery_cutoff) for an appointment on `appt`."""
    if a.short_notice_mode == "R006" and short:
        k = int(net.rules.get("glass_arrival_lead_days_exception", 0))
    else:
        k = int(net.rules.get("glass_arrival_lead_days", 1))
    if k <= 0:
        return appt if appt % 7 in cal else prev_delivery(appt, cal)
    d = appt
    for _ in range(k):
        d = prev_delivery(d, cal)
    return d


def window(ready_min: int, appt: int, cal: frozenset[int], short: bool, net: Network, a: Assumptions) -> list[int]:
    lo = first_delivery_after(ready_min, cal)
    hi = deadline_day(appt, cal, short, net, a)
    return [d for d in range(lo, hi + 1) if d % 7 in cal]


# ---------------------------------------------------------------------------------------------
# Packets
# ---------------------------------------------------------------------------------------------
def generate_packets(net: Network, controls: Controls, a: Assumptions) -> pd.DataFrame:
    """One packet per branch x appointment weekday x lead bucket, timed against the BASELINE calendar.

    The order readiness is fixed by the baseline: freight is ready on the evening before the first of the
    `lead` available delivery days. Scenario calendars re-use the same packets (same underlying demand).
    """
    rows = []
    for bid, b in net.branches.iterrows():
        cal = frozenset(b.delivery_days)
        shares = net.lead_shares.loc[bid]
        for ai, key in enumerate(DAY_KEYS):
            share = float(b[f"appointment_share_{key}"])
            if share <= 0:
                continue
            for lead, ls in shares.items():
                ls = float(ls)
                if ls <= 0:
                    continue
                L = a.tail_lead_days if lead == 0 else int(lead)
                short = L == 1
                dl = deadline_day(ai, cal, short, net, a)
                earliest = dl
                for _ in range(L - 1):
                    earliest = prev_delivery(earliest, cal)
                ready = (earliest - 1) * 1440 + int(b.edc_ready_min)
                rows.append(dict(branch_id=bid, appt=ai, lead=L, lead_label="10+" if lead == 0 else str(lead),
                                 short=short, volume=float(b.avg_load_week_syn) * controls.demand_scale * share * ls,
                                 ready_min=ready, order_min=ready - 8 * 60))
    p = pd.DataFrame(rows)
    p.insert(0, "packet_id", [f"P{i:05d}" for i in range(len(p))])
    return p


def apply_calendars(p: pd.DataFrame, net: Network, a: Assumptions, cals: dict[str, frozenset[int]],
                    base_cals: dict[str, frozenset[int]]) -> pd.DataFrame:
    """Compute baseline and scenario windows. Packets with no feasible day under the scenario calendar move to the
    earliest later appointment that is feasible (brief, WP2)."""
    p = p.copy()
    out = {k: [] for k in ("base_deadline", "window", "appt_s", "deadline_s", "affected", "wait_days", "infeasible")}
    shares = {bid: [float(net.branches.at[bid, f"appointment_share_{k}"]) for k in DAY_KEYS] for bid in net.branches.index}
    for r in p.itertuples(index=False):
        bc, sc = base_cals[r.branch_id], cals[r.branch_id]
        bd = deadline_day(r.appt, bc, r.short, net, a)
        w = window(r.ready_min, r.appt, sc, r.short, net, a)
        appt_s, dl_s, aff, wait, inf = r.appt, deadline_day(r.appt, sc, r.short, net, a), False, 0, False
        if not w:
            aff = True
            for a2 in range(r.appt + 1, r.appt + 22):
                if shares[r.branch_id][a2 % 7] <= 0:
                    continue
                w2 = window(r.ready_min, a2, sc, r.short, net, a)
                if w2:
                    w, appt_s, dl_s, wait = w2, a2, deadline_day(a2, sc, r.short, net, a), a2 - r.appt
                    break
            else:
                inf = True
        out["base_deadline"].append(bd)
        out["window"].append(w)
        out["appt_s"].append(appt_s)
        out["deadline_s"].append(dl_s)
        out["affected"].append(aff)
        out["wait_days"].append(wait)
        out["infeasible"].append(inf)
    for k, v in out.items():
        p[k] = v
    return p


def bulk_days(net: Network, a: Assumptions) -> dict[str, int]:
    """Bulk weekday per truck-access branch: sweep the branches by bearing from the EDC into as many sectors as there
    are delivery days, balanced by volume, so each sector's bulk drops travel together on one day."""
    import math as _m
    e = net.hubs.loc[net.edc_id]
    days = list(net.rules["delivery_days"])
    b = net.branches[net.branches.truck_access].copy()
    if a.bulk_min_km > 0:
        km = b.apply(lambda r: 111 * _m.hypot(r.lat - e.lat, (r.lon - e.lon) * _m.cos(_m.radians(e.lat))), axis=1)
        b = b[km >= a.bulk_min_km]
    if b.empty:
        return {}
    b["ang"] = [_m.atan2(r.lat - e.lat, (r.lon - e.lon) * _m.cos(_m.radians(e.lat))) for r in b.itertuples()]
    b = b.sort_values("ang")
    cum = b.avg_load_week_syn.cumsum() / b.avg_load_week_syn.sum()
    return {bid: days[min(len(days) - 1, int(c * len(days) - 1e-9))] for bid, c in zip(b.index, cum)}


def assign_days(p: pd.DataFrame, a: Assumptions, bulk: dict[str, int] | None = None) -> pd.DataFrame:
    """Pick the delivery day for each packet inside its window.
    level: even out each branch's daily load. latest: deliver at the deadline.
    bulk: packets whose window contains the branch's bulk weekday travel that day; the rest are levelled."""
    p = p.copy()
    day = np.zeros(len(p), dtype=int)
    if a.packet_assignment == "latest":
        day = np.array([max(w) if w else 10**6 for w in p["window"]])
    else:
        pos = {i: k for k, i in enumerate(p.index)}
        for bid, idx in p.groupby("branch_id").groups.items():
            order = sorted(idx, key=lambda i: (len(p.at[i, "window"]), -p.at[i, "volume"]))
            load: dict[int, float] = {}
            bd = (bulk or {}).get(bid) if a.packet_assignment == "bulk" else None
            for i in order:
                w = p.at[i, "window"]
                if not w:
                    day[pos[i]] = 10**6
                    continue
                if bd is not None and len(w) >= a.bulk_min_window:
                    hit = [d for d in w if d % 7 == bd]
                    if hit:
                        day[pos[i]] = max(hit)
                        continue
                best = min(w, key=lambda d: (round(load.get(d % 7, 0.0), 9), -d))
                load[best % 7] = load.get(best % 7, 0.0) + p.at[i, "volume"]
                day[pos[i]] = best
    p["deliv_day"] = day
    p["deliv_wd"] = [d % 7 if d < 10**5 else -1 for d in day]
    return p


def build_jobs(p: pd.DataFrame, net: Network) -> pd.DataFrame:
    """Aggregate packets into branch-day jobs, split above VAN capacity."""
    van_cap = net.vehicles["VAN"].capacity
    truck = net.vehicles["TRUCK"]
    rows = []
    ok = p[p.deliv_wd >= 0]
    for (bid, wd), g in ok.groupby(["branch_id", "deliv_wd"]):
        vol = float(g.volume.sum())
        strict = bool((g.deadline_s == g.deliv_day).any())
        n = max(1, math.ceil(vol / van_cap - 1e-9))
        for k in range(n):
            v = vol / n
            rows.append(dict(job_key=f"{bid}|{wd}|{k}", branch_id=bid, wd=int(wd), chunk=k, n_chunks=n, volume=v,
                             slots=math.ceil(v / truck.slot_volume - 1e-9), strict=strict,
                             truck_ok=bool(net.branches.at[bid, "truck_access"])))
    return pd.DataFrame(rows)
