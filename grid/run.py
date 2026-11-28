"""Orchestrates one scenario run: demand -> calendars -> day assignment -> daily routing (+hub choice) -> linehaul ->
tables, KPIs and the independent checker."""
from __future__ import annotations

import itertools
import math
import os
import time
from dataclasses import dataclass, field, replace

import pandas as pd

from .config import DAY_IDX, Assumptions, Controls
from .data import Network, weekday_name
from .demand import apply_calendars, assign_days, build_jobs, generate_packets
from .linehaul import hub_ready_times, plan_linehaul
from .matrix import Matrix
from .routing import day_base_deadline, day_base_earliest, diagnose, reachable, solve_lastmile
from .schedule import Tour, Visit, simulate


@dataclass
class DayPlan:
    wd: int
    hubs_used: tuple[str, ...]
    origins: dict[str, float]
    tours: list[Tour]
    unserved: list[tuple[str, str]]        # (job_key, reason)
    late_keys: set[str]
    cost: float
    method: str                             # full_solve | local_edit
    linehaul_cost: float = 0.0
    repairs: int = 0
    subsets_tried: int = 0
    notes: str = ""


@dataclass
class Result:
    controls: Controls
    assumptions: Assumptions
    packets: pd.DataFrame
    jobs: pd.DataFrame
    calendars: dict[str, frozenset[int]]
    day_plans: dict[int, DayPlan]
    decisions: pd.DataFrame
    hub_info: dict
    runtime_s: float = 0.0
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    summary: dict = field(default_factory=dict)
    checks: pd.DataFrame | None = None
    matrix_note: str = ""

    @property
    def tours(self) -> list[Tour]:
        return [t for d in self.day_plans.values() for t in d.tours]


def _score(unserved_vol: float, late_vol: float, cost: float) -> tuple:
    return (round(unserved_vol, 6), round(late_vol, 6), round(cost, 2))


def _plan_cost(tours: list[Tour], net: Network) -> float:
    return sum(sum(t.cost_parts(net)) for t in tours)


def _finish_day(wd, subset, origins, lm_tours, unserved, late_keys, jobs_wd, M, net, ready, opts, start_s, method,
                repairs=0):
    hub_vol = {h: 0.0 for h in ready}
    for t in lm_tours:
        if t.origin in hub_vol:
            hub_vol[t.origin] += sum(s.unloaded_volume for s in t.stops if s.kind == "DELIVERY")
    lh, lh_cost = plan_linehaul(net, M, wd, weekday_name(wd), hub_vol, {h: r[0] for h, r in ready.items()}, opts, start_s)
    tours = lm_tours + lh
    vol = jobs_wd.set_index("job_key")["volume"]
    uv = sum(vol[k] for k, _ in unserved)
    lv = sum(vol[k] for k in late_keys if k in vol.index)
    cost = _plan_cost(tours, net)
    return DayPlan(wd, tuple(subset), origins, tours, unserved, late_keys, cost, method, lh_cost, repairs), _score(uv, lv, cost)


def _solve_subset(wd, jobs_wd, s, net, M, a, start_s, ready, opts, forced=None):
    """Strict pass (break headroom) -> exact pass -> late pass -> linehaul, for one set of active hubs."""
    origins = {net.edc_id: start_s, **{h: ready[h][0] for h in s}}
    lm = solve_lastmile(wd, jobs_wd, origins, M, net, a.exploration_level, a.threads, strict=True, forced=forced)
    tours, late = list(lm.tours), set(lm.late_keys)
    unserved = []
    repairs = lm.repairs
    if lm.unassigned:   # second strict pass without break headroom (exact schedule check + repair)
        rest = jobs_wd[jobs_wd.job_key.isin(lm.unassigned)]
        lmx = solve_lastmile(wd, rest, origins, M, net, a.exploration_level, a.threads, strict=True, tag="X",
                             break_headroom=False)
        tours += lmx.tours
        late |= lmx.late_keys
        repairs += lmx.repairs
        lm.unassigned = lmx.unassigned
    if lm.unassigned:
        rest = jobs_wd[jobs_wd.job_key.isin(lm.unassigned)]
        lm2 = solve_lastmile(wd, rest, origins, M, net, a.exploration_level, a.threads, strict=False, tag="L")
        for t in lm2.tours:
            t.late_pass = True
            late |= {k for st in t.stops for k in st.job_keys}
        tours += lm2.tours
        unserved = [(k, diagnose(k.split("|")[0], origins, M, net, False)) for k in lm2.unassigned]
    return _finish_day(wd, s, origins, tours, unserved, late, jobs_wd, M, net, ready, opts, start_s,
                       "full_solve", repairs)


def trim_linehaul(wd, jobs_wd, plan: DayPlan, score, net, M, a, start_s, ready, opts):
    """Linehaul right-sizing. Hub freight travels in 38-slot trucks, so a hub load just above a multiple of 38
    pays for an almost empty truck. Move the cheapest hub-served deliveries to another origin and keep the
    re-solve only if service is unchanged and total cost falls."""
    truck = net.vehicles["TRUCK"]
    notes = []
    for _ in range(2):
        hub_jobs: dict[str, list] = {}
        for t in plan.tours:
            if t.kind == "LASTMILE" and t.origin in plan.hubs_used:
                for st in t.stops:
                    if st.kind == "DELIVERY":
                        hub_jobs.setdefault(t.origin, []).append((st.job_keys[0], st.node_id, st.unloaded_volume))
        forced, gain_hubs = {}, []
        for h, js in hub_jobs.items():
            vol = sum(v for _, _, v in js)
            slots = math.ceil(vol / truck.slot_volume - 1e-9)
            full = (slots // int(truck.capacity)) * int(truck.capacity)
            excess = vol - full * truck.slot_volume
            if full == 0 or excess <= 1e-9 or excess > a.trim_max_units:
                continue
            others = [o for o in plan.origins if o != h]
            cand = []
            for k, b, v in js:
                alt = min(others, key=lambda o: M.drive_min(o, b, 1.0))
                cand.append((M.drive_min(alt, b, 1.0) - M.drive_min(h, b, 1.0), k, alt, v))
            moved = 0.0
            for pen, k, alt, v in sorted(cand):
                if moved >= excess - 1e-9:
                    break
                forced[k] = alt
                moved += v
            gain_hubs.append(f"{h} {vol:.1f}u -> {vol - moved:.1f}u")
        if not forced:
            break
        new_plan, new_score = _solve_subset(wd, jobs_wd, plan.hubs_used, net, M, a, start_s, ready, opts, forced)
        if new_score < score:
            new_plan.method = plan.method + "+trim"
            notes.append("; ".join(gain_hubs) + f" saves EUR {score[2] - new_score[2]:.0f}")
            plan, score = new_plan, new_score
        else:
            break
    plan.notes = " | ".join(notes)
    return plan, score


def solve_day(wd: int, jobs_wd: pd.DataFrame, net: Network, M: Matrix, a: Assumptions, start_s: float,
              ready: dict, opts: dict, edit_from: DayPlan | None = None) -> DayPlan:
    usable = [h for h, r in ready.items() if r[0] is not None]
    subsets = [s for k in range(len(usable) + 1) for s in itertools.combinations(usable, k)]
    # service first: only subsets that reach the most volume are worth solving
    def unreach(s):
        org = {net.edc_id: start_s, **{h: ready[h][0] for h in s}}
        return sum(r.volume for r in jobs_wd.itertuples() if not reachable(r.branch_id, org, M, net, r.strict))
    ur = {s: unreach(s) for s in subsets}
    best_ur = min(ur.values()) if ur else 0
    subsets = [s for s in subsets if ur[s] <= best_ur + 1e-9]
    best: tuple[tuple, DayPlan] | None = None
    for s in subsets:
        plan, sc = _solve_subset(wd, jobs_wd, s, net, M, a, start_s, ready, opts)
        plan.subsets_tried = len(subsets)
        if best is None or sc < best[0]:
            best = (sc, plan)
    if a.linehaul_trim and best[1].hubs_used:
        plan, sc = trim_linehaul(wd, jobs_wd, best[1], best[0], net, M, a, start_s, ready, opts)
        plan.subsets_tried = best[1].subsets_tried
        best = (sc, plan)
    if edit_from is not None:
        edited = local_edit(wd, jobs_wd, edit_from, M, net, a, ready, opts, start_s)
        if edited is not None and edited[1] <= best[0]:     # _finish_day returns (plan, score)
            edited[0].subsets_tried = best[1].subsets_tried
            best = (edited[1], edited[0])
    if a.improve_seconds > 0 and not best[1].method.startswith("local_edit"):
        best = polish_day(wd, jobs_wd, best, net, M, a, start_s, ready, opts)
    return best[1]


def polish_day(wd, jobs_wd, best, net, M, a, start_s, ready, opts):
    """Exact-rule ALNS on the chosen plan; kept only when the official re-simulation is better."""
    from .improve import improve_day
    sc, plan = best
    lm = [t for t in plan.tours if t.kind == "LASTMILE" and not t.late_pass]
    rest = [t for t in plan.tours if t.kind == "LASTMILE" and t.late_pass]
    keys = [s.job_keys[0] for t in lm for s in t.stops if s.kind == "DELIVERY"]
    if not keys:
        return best
    jw = jobs_wd[jobs_wd.job_key.isin(keys)].reset_index(drop=True)
    exact = {r.job_key: day_base_deadline(net, r.strict) / 60 for r in jw.itertuples()}
    routes = [(t.origin, t.vehicle, [s.job_keys[0] for s in t.stops if s.kind == "DELIVERY"]) for t in lm]
    res = improve_day(jw, routes, plan.origins, M, net, exact, day_base_earliest() / 60, a.improve_seconds, seed=wd)
    if res is None:
        return best
    out, gain, iters = res
    if gain <= 0.5:
        return best
    tours = _tours_from_routes(wd, out, jw, plan.origins, M, net)
    new_plan, new_sc = _finish_day(wd, plan.hubs_used, plan.origins, tours + rest, plan.unserved, plan.late_keys,
                                   jobs_wd, M, net, ready, opts, start_s, plan.method + "+alns", plan.repairs)
    if new_sc < sc:
        new_plan.subsets_tried = plan.subsets_tried
        new_plan.notes = "; ".join(x for x in [plan.notes, f"ALNS {iters} iterations saves EUR {sc[2] - new_sc[2]:.0f}"] if x)
        return new_sc, new_plan
    return best


def _solve_day_task(args):
    return solve_day(*args)


_POOL = None


def _pool(workers: int):
    global _POOL
    if _POOL is None:
        import multiprocessing as mp
        from concurrent.futures import ProcessPoolExecutor
        _POOL = ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"))
    return _POOL


def _tours_from_routes(wd, routes, jobs_df, origins, M, net):
    row = jobs_df.set_index("job_key")
    tours, counters = [], {}
    for o, vt, ks in routes:
        k = counters[(o, vt)] = counters.get((o, vt), 0) + 1
        short = "E" if o == net.edc_id else o.replace("HUB_", "H")
        visits = [Visit(row.at[j, "branch_id"], float(row.at[j, "volume"]), int(row.at[j, "slots"]), "DELIVERY", [j],
                        day_base_deadline(net, bool(row.at[j, "strict"])), day_base_earliest()) for j in ks]
        tours.append(simulate(f"{weekday_name(wd)}-{short}-{vt[0]}-{k:02d}", wd, vt, o, "LASTMILE", visits,
                              origins[o], M, net))
    return tours


def local_edit(wd, jobs_wd, base: DayPlan, M, net, a, ready, opts, start_s):
    """Start from the reference routes: drop removed branch-days, update volumes, move overflowing drops and
    re-insert them under the exact rules (ALNS), then polish. None when not applicable."""
    from .improve import improve_day
    if base.unserved or base.late_keys:
        return None
    keys = set(jobs_wd.job_key)
    routes = [(t.origin, t.vehicle, [s.job_keys[0] for s in t.stops if s.kind == "DELIVERY" and s.job_keys[0] in keys])
              for t in base.tours if t.kind == "LASTMILE"]
    routes = [r for r in routes if r[2]]
    exact = {r.job_key: day_base_deadline(net, r.strict) / 60 for r in jobs_wd.itertuples()}
    res = improve_day(jobs_wd.reset_index(drop=True), routes, base.origins, M, net, exact, day_base_earliest() / 60,
                      a.improve_seconds, seed=100 + wd)
    if res is None:
        return None
    tours = _tours_from_routes(wd, res[0], jobs_wd, base.origins, M, net)
    for t in tours:
        for s in t.stops:
            if s.kind == "DELIVERY" and s.arrival_s > day_base_deadline(net, bool(jobs_wd.set_index("job_key").at[s.job_keys[0], "strict"])) + 0.5:
                return None
    return _finish_day(wd, base.hubs_used, base.origins, tours, [], set(), jobs_wd, M, net, ready, opts, start_s,
                       "local_edit+alns")


def run_scenario(net: Network, M: Matrix, controls: Controls, a: Assumptions, reference: Result | None = None,
                 progress=None) -> Result:
    t0 = time.time()
    M = M.scaled(a.travel_time_factor)
    from .wp2 import decide_removals            # local import: wp2 uses run helpers
    base_cals = {b: frozenset(d) for b, d in net.branches["delivery_days"].items()}
    cals = dict(base_cals)
    decisions = pd.DataFrame()
    edit_ref = None
    if controls.delivery_day_playground:
        ref_controls = replace(controls, delivery_day_playground=False, run_id=controls.run_id + "_REF")
        if reference is None or not _comparable(reference, ref_controls, a):
            reference = run_scenario(net, M, ref_controls, a, progress=progress)
        removals, decisions = decide_removals(net, M, reference, controls, a)
        for b, d in removals.items():
            cals[b] = frozenset(x for x in cals[b] if x != d)
        edit_ref = reference
    packets = generate_packets(net, controls, a)
    packets = apply_calendars(packets, net, a, cals, base_cals)
    from .demand import bulk_days
    packets = assign_days(packets, a, bulk_days(net, a) if a.packet_assignment == "bulk" else None)
    jobs = build_jobs(packets, net)

    start_s = float(net.branches["edc_ready_min"].max()) * 60
    active = net.hub_ids if controls.hub_mode == "ALL_ACTIVE" else []
    ready, opts = hub_ready_times(net, M, active, start_s)
    day_plans = {}
    days = [int(wd) for wd in sorted(jobs.wd.unique())]
    workers = min(len(days), max(1, (os.cpu_count() or 2) // 2)) if a.parallel_days else 1
    if workers > 1:
        a_w = replace(a, threads=max(2, (os.cpu_count() or 4) // workers))
        tasks = [(wd, jobs[jobs.wd == wd].reset_index(drop=True), net, M, a_w, start_s, ready, opts,
                  edit_ref.day_plans.get(wd) if edit_ref is not None else None) for wd in days]
        if progress:
            progress(f"Routing {len(days)} delivery days in parallel ({workers} workers)")
        try:
            for wd, plan in zip(days, _pool(workers).map(_solve_day_task, tasks)):
                day_plans[wd] = plan
        except Exception as e:                       # e.g. a broken pool: fall back to sequential
            if progress:
                progress(f"Parallel routing failed ({e}); running sequentially")
            day_plans = {}
    for wd in days:
        if wd in day_plans:
            continue
        if progress:
            progress(f"Routing {weekday_name(wd)}")
        jw = jobs[jobs.wd == wd].reset_index(drop=True)
        base_day = edit_ref.day_plans.get(wd) if edit_ref is not None else None
        day_plans[wd] = solve_day(wd, jw, net, M, a, start_s, ready, opts, edit_from=base_day)

    res = Result(controls, a, packets, jobs, cals, day_plans, decisions,
                 {h: dict(ready_s=r[0], mode=(r[1].mode if r[1] else None), via=(r[1].via if r[1] else None),
                          reason=r[2]) for h, r in ready.items()},
                 matrix_note=f"{M.provider}: {M.note}")
    from .export import build_tables
    from .checker import run_checks
    res.runtime_s = time.time() - t0
    build_tables(res, net, M)
    res.checks = run_checks(res.tables, net, M, res)
    res.summary["capacity_violations"] = int(res.checks.loc[res.checks.check.str.startswith("Capacity"), "violations"].sum())
    res.tables["PITCH_SUMMARY"] = pd.DataFrame(list(res.summary.items()), columns=["PITCH MODEL SUMMARY", "VALUE"])
    res.runtime_s = time.time() - t0
    res.summary["runtime_seconds"] = round(res.runtime_s, 1)
    res.tables["PITCH_SUMMARY"] = pd.DataFrame(list(res.summary.items()), columns=["PITCH MODEL SUMMARY", "VALUE"])
    return res


def _comparable(ref: Result, ref_controls: Controls, a: Assumptions) -> bool:
    c = ref.controls
    return (abs(c.demand_scale - ref_controls.demand_scale) < 1e-9 and c.hub_mode == ref_controls.hub_mode
            and not c.delivery_day_playground and ref.assumptions == a)
