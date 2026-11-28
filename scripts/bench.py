"""Time the baseline and the drop-a-day scenario with the full pipeline (parallel days + ALNS)."""
import sys, time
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
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 15
    a = Assumptions(improve_seconds=secs)
    t = time.time()
    base = run_scenario(net, M, net.default_controls(), a)
    print(f"baseline  EUR {base.summary['modeled_cost_eur']:,.2f} {base.summary['result_status']} "
          f"fails {(base.checks.status == 'FAIL').sum()} {time.time() - t:.1f} s")
    print(base.tables["Day_Plans"][["delivery_day", "method", "cost_eur", "linehaul_trucks", "optimisation_note"]].to_string())
    t = time.time()
    c = replace(net.default_controls(), run_id="DROP", delivery_day_playground=True)
    r = run_scenario(net, M, c, a, reference=base)
    print(f"drop-day  EUR {r.summary['modeled_cost_eur']:,.2f} {r.summary['result_status']} "
          f"fails {(r.checks.status == 'FAIL').sum()} {time.time() - t:.1f} s")
    print(r.tables["Day_Plans"][["delivery_day", "method", "cost_eur", "optimisation_note"]].to_string())
