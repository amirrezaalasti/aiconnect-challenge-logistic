"""Spread of VROOM results across vehicle-pool sizes (different search starts), per day."""
import sys, math
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grid.routing as R
from grid.config import Assumptions
from grid.data import load_network
from grid.demand import generate_packets, apply_calendars, assign_days, build_jobs
from grid.linehaul import hub_ready_times
from grid.matrix import build_matrix
from grid.run import _finish_day

if __name__ == "__main__":
    net = load_network(str(Path(__file__).resolve().parents[1] / "data_pack.xlsx"))
    M = build_matrix(net); a = Assumptions(); c = net.default_controls()
    cals = {b: frozenset(d) for b, d in net.branches.delivery_days.items()}
    p = assign_days(apply_calendars(generate_packets(net, c, a), net, a, cals, cals), a); jobs = build_jobs(p, net)
    start = 72000.0; ready, opts = hub_ready_times(net, M, net.hub_ids, start)
    org = {net.edc_id: start, "HUB_02": ready["HUB_02"][0]}
    orig = math.ceil
    week = {}
    for mult in (0.2, 0.25, 0.35, 0.5, 0.7):
        costs = []
        for wd in (1, 2, 3, 4, 5):
            jw = jobs[jobs.wd == wd].reset_index(drop=True)
            n = len(jw)
            # same as solve_lastmile, but with a different initial vehicle pool
            exact = {r.job_key: R.day_base_deadline(net, r.strict) for r in jw.itertuples()}
            dl = {k: v - 2700 for k, v in exact.items()}
            fleet = {"VAN": max(8, math.ceil(n / 2 * mult)), "TRUCK": 3}
            routes, un, used = R._solve_once(jw, org, M, net, 5, 12, dl, fleet)
            from grid.schedule import Visit, simulate
            tours = [simulate("t", wd, vt, o, "LASTMILE", [Visit(r.branch_id, r.volume, int(r.slots), "DELIVERY", [r.job_key], exact[r.job_key], 86400) for r in js], org[o], M, net) for o, vt, js in routes]
            late = sum(1 for t in tours for s in t.stops if s.kind == "DELIVERY" and s.arrival_s > exact[s.job_keys[0]] + .5)
            plan, sc = _finish_day(wd, ("HUB_02",), org, tours, [], set(), jw, M, net, ready, opts, start, "x")
            costs.append((round(plan.cost), len(un), late, any(c2 >= fleet[vt] for (o, vt), c2 in used.items())))
        print(f"pool x{mult}: {costs}  week {sum(c[0] for c in costs)}", flush=True)
