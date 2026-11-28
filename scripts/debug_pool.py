import sys, time, pickle
from dataclasses import replace
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grid.config import Assumptions
from grid.data import load_network
from grid.matrix import build_matrix
from grid.run import run_scenario

if __name__ == "__main__":
    net = load_network(str(Path(__file__).resolve().parents[1] / "data_pack.xlsx"))
    M = build_matrix(net)
    a = Assumptions(improve_seconds=5)
    base = run_scenario(net, M, net.default_controls(), a, progress=print)
    for wd, d in base.day_plans.items():
        try:
            pickle.dumps(d)
        except Exception as e:
            print("pickle fail", wd, repr(e)[:300])
    t = time.time()
    r = run_scenario(net, M, replace(net.default_controls(), run_id="DROP", delivery_day_playground=True), a,
                     reference=base, progress=print)
    print(f"{time.time()-t:.0f}s", r.summary["modeled_cost_eur"], r.tables["Day_Plans"].method.tolist())
