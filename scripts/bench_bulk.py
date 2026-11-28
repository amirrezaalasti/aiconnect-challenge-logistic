"""Bulk-day assignment experiment: one consolidated delivery day per truck-access branch (sector sweep)."""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grid.config import Assumptions
from grid.data import load_network
from grid.matrix import build_matrix
from grid.run import run_scenario

if __name__ == "__main__":
    net = load_network(str(Path(__file__).resolve().parents[1] / "data_pack.xlsx"))
    M = build_matrix(net)
    for kw in [dict(packet_assignment="level"),
               dict(packet_assignment="bulk", bulk_min_km=0),
               dict(packet_assignment="bulk", bulk_min_km=200),
               dict(packet_assignment="bulk", bulk_min_km=300)]:
        t = time.time()
        r = run_scenario(net, M, net.default_controls(), Assumptions(improve_seconds=0, **kw))
        s = r.summary; D = r.tables["Day_Plans"]
        print(f"{kw}: EUR {s['modeled_cost_eur']:,.0f} {s['result_status']} fails {(r.checks.status=='FAIL').sum()} "
              f"tours {s['tour_count']} trucks/day {D.trucks.tolist()} vans/day {D.vans.tolist()} "
              f"units/day {[round(x) for x in D.units_delivered]} ({time.time()-t:.0f}s)", flush=True)
