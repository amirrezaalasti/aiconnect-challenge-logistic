"""Linehaul-aware pricing: fixed cost per hub-based vehicle so VROOM sees the linehaul it causes."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grid.config import Assumptions
from grid.data import load_network
from grid.demand import generate_packets, apply_calendars, assign_days, build_jobs
from grid.linehaul import hub_ready_times
from grid.matrix import build_matrix
from grid.routing import solve_lastmile
from grid.run import _finish_day

if __name__ == "__main__":
    net = load_network(str(Path(__file__).resolve().parents[1] / "data_pack.xlsx"))
    M = build_matrix(net); a = Assumptions(); c = net.default_controls()
    cals = {b: frozenset(d) for b, d in net.branches.delivery_days.items()}
    p = assign_days(apply_calendars(generate_packets(net, c, a), net, a, cals, cals), a); jobs = build_jobs(p, net)
    start = 72000.0; ready, opts = hub_ready_times(net, M, net.hub_ids, start)
    for subset in (("HUB_02",), ("HUB_01", "HUB_02")):
        org = {net.edc_id: start, **{h: ready[h][0] for h in subset}}
        for fixed in (0, 120, 255, 400, 600):
            tot = 0; info = []
            for wd in (1, 2, 3, 4, 5):
                jw = jobs[jobs.wd == wd].reset_index(drop=True)
                lm = solve_lastmile(wd, jw, org, M, net, 5, 12, True, hub_fixed=fixed)
                plan, sc = _finish_day(wd, subset, org, lm.tours, [], set(), jw, M, net, ready, opts, start, "x")
                hv = sum(s.unloaded_volume for t in plan.tours if t.kind == "LINEHAUL" for s in t.stops if s.kind == "HUB_UNLOAD")
                tot += plan.cost; info.append(f"{hv:.0f}u/{sum(t.kind=='LINEHAUL' for t in plan.tours)}T/{len(lm.unassigned)}")
            print(f"{'+'.join(subset):14s} hub van fixed EUR {fixed:>3}: week EUR {tot:9.0f}   hub units/trucks/unassigned per day {info}", flush=True)
