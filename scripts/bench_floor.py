"""Diagnostic: daily cost if van capacity did not bind (visit-only floor) vs the real plan."""
import sys, time, copy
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
    org = {net.edc_id: start, "HUB_02": ready["HUB_02"][0]}
    for cap in (5, 1000):
        net2 = copy.deepcopy(net); net2.vehicles["VAN"].capacity = cap
        tot = 0; tours = 0; lm_cost = 0
        for wd in (1, 3, 5):
            jw = jobs[jobs.wd == wd].reset_index(drop=True)
            lm = solve_lastmile(wd, jw, org, M, net2, 4, 8, True)
            lmc = sum(sum(t.cost_parts(net2)) for t in lm.tours)
            plan, sc = _finish_day(wd, ("HUB_02",), org, lm.tours, [], set(), jw, M, net2, ready, opts, start, "x")
            print(f"van cap {cap:>4}: wd {wd} tours {len(lm.tours):>2} lastmile EUR {lmc:9.0f}  day EUR {plan.cost:9.0f} unassigned {len(lm.unassigned)}", flush=True)
