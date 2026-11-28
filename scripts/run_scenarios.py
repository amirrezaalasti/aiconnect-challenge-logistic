"""Run the pitch scenario set, export each to Excel and write a JSON digest (used for the architecture page)."""
from __future__ import annotations

import json
import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from grid.config import Assumptions  # noqa: E402
from grid.data import load_network  # noqa: E402
from grid.export import write_excel  # noqa: E402
from grid.matrix import build_matrix  # noqa: E402
from grid.run import run_scenario  # noqa: E402

KEYS = ["demand_scale", "units_delivered", "units_via_hubs", "units_from_edc_direct", "linehaul_truck_trips", "result_status", "modeled_cost_eur", "distance_km", "empty_km", "tour_count", "lastmile_tours",
        "linehaul_tours", "linehaul_cost_eur", "average_leg_utilization", "capacity_violations", "appointment_volume",
        "served_volume", "on_time_share", "late_volume", "unserved_volume", "affected_volume",
        "average_added_wait_days", "removed_delivery_days", "vans_required_peak_day", "trucks_required_peak_day",
        "branch_visits_week", "runtime_seconds"]


def main():
    root = Path(__file__).resolve().parents[1]
    net = load_network(str(root / "data_pack.xlsx"))
    M = build_matrix(net)
    c0 = net.default_controls()
    out = {"matrix": f"{M.provider}: {M.note}", "scenarios": []}
    for mode in ["R005", "R006"]:
        a = Assumptions(short_notice_mode=mode)
        base = run_scenario(net, M, replace(c0, run_id=f"BASELINE_{mode}"), a)
        runs = [("Baseline", base)]
        specs = [
            ("Day removal, optimiser picks the day (service)", dict(delivery_day_playground=True, day_choice="best", removal_objective="service")),
            ("Day removal, optimiser picks the day (max saving)", dict(delivery_day_playground=True, day_choice="best", removal_objective="saving")),
            ("Day removal, test day Wed only", dict(delivery_day_playground=True, day_choice="test_day")),
            ("Hub mode EDC_ONLY", dict(hub_mode="EDC_ONLY")),
            ("Demand scale 1.3", dict(demand_scale=1.3)),
            ("Demand scale 0.7", dict(demand_scale=0.7)),
        ]
        if mode == "R005":
            specs.append(("Travel time x1.15 (traffic buffer)", "tt"))
        for name, kw in specs:
            if kw == "tt":
                r = run_scenario(net, M, replace(c0, run_id=f"TT115_{mode}"), Assumptions(short_notice_mode=mode, travel_time_factor=1.15))
            else:
                r = run_scenario(net, M, replace(c0, run_id=f"S{len(runs)}_{mode}", **kw), a, reference=base)
            runs.append((name, r))
        for name, r in runs:
            write_excel(r, net, root / "results" / f"{r.controls.run_id}.xlsx")
            fails = int((r.checks.status == "FAIL").sum())
            d = r.decisions
            days = d.removed_delivery_day.value_counts().to_dict() if len(d) else {}
            days.pop("", None)
            out["scenarios"].append(dict(timing=mode, name=name, run_id=r.controls.run_id, checks_failed=fails,
                                         checks_total=int(len(r.checks)), removed_days=days,
                                         hubs=r.tables["Day_Plans"].hubs_used.tolist(),
                                         **{k: r.summary.get(k) for k in KEYS}))
            print(f"{mode} | {name:52s} | EUR {r.summary['modeled_cost_eur']:>10,.2f} | {r.summary['result_status']:18s} "
                  f"| on-time {r.summary['on_time_share']:.4f} | aff {r.summary['affected_volume']:.3f} "
                  f"| checks failed {fails} | {r.summary['runtime_seconds']} s", flush=True)
    (root / "results" / "scenarios.json").write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
