"""Measure the ALNS post-optimiser against the VROOM baseline, day by day."""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grid.config import Assumptions
from grid.data import load_network
from grid.improve import improve_day
from grid.matrix import build_matrix
from grid.routing import day_base_deadline
from grid.run import run_scenario

if __name__ == "__main__":
    net = load_network(str(Path(__file__).resolve().parents[1] / "data_pack.xlsx"))
    M = build_matrix(net)
    a = Assumptions()
    r = run_scenario(net, M, net.default_controls(), a)
    for wd, plan in r.day_plans.items():
        jw = r.jobs[r.jobs.wd == wd].reset_index(drop=True)
        dl = {k.job_key: day_base_deadline(net, k.strict) / 60 for k in jw.itertuples()}
        routes = [(t.origin, t.vehicle, [s.job_keys[0] for s in t.stops if s.kind == "DELIVERY"])
                  for t in plan.tours if t.kind == "LASTMILE" and not t.late_pass]
        for secs in (20, 60):
            t0 = time.time()
            out, gain, it = improve_day(jw, routes, plan.origins, M, net, dl, 1440.0, secs)
            print(f"wd {wd}: {secs:>3}s  gain EUR {gain:8.2f}  routes {len(routes)} -> {len(out)}  iterations {it}  ({time.time()-t0:.0f}s)", flush=True)
