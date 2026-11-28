"""Command line run:  python -m grid.cli --demand-scale 1.2 --hub-mode EDC_ONLY --playground --out results/x.xlsx"""
from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from .config import Assumptions
from .data import load_network
from .export import write_excel
from .matrix import build_matrix
from .run import run_scenario


def main() -> None:
    p = argparse.ArgumentParser(description="AI Grid weekly delivery plan")
    p.add_argument("--data", default="data_pack.xlsx")
    p.add_argument("--run-id", default=None)
    p.add_argument("--demand-scale", type=float)
    p.add_argument("--hub-mode", choices=["ALL_ACTIVE", "EDC_ONLY"])
    p.add_argument("--playground", action="store_true", help="enable delivery-day removal for eligible branches")
    p.add_argument("--day-choice", choices=["best", "test_day"], default="best")
    p.add_argument("--test-day", default=None)
    p.add_argument("--objective", choices=["service", "saving"], default="service")
    p.add_argument("--tolerance", type=float)
    p.add_argument("--short-notice", choices=["R005", "R006"], default="R005")
    p.add_argument("--assignment", choices=["level", "latest"], default="level")
    p.add_argument("--travel-time-factor", type=float, default=1.0)
    p.add_argument("--matrix", choices=["auto", "ors", "haversine"], default="auto")
    p.add_argument("--out", default=None)
    args = p.parse_args()

    net = load_network(args.data)
    for issue in net.issues:
        print("[data]", issue)
    M = build_matrix(net, args.matrix)
    c = net.default_controls()
    kw = {k: v for k, v in dict(run_id=args.run_id, demand_scale=args.demand_scale, hub_mode=args.hub_mode,
                                test_delivery_day=args.test_day, comparison_tolerance_eur=args.tolerance).items() if v is not None}
    c = replace(c, delivery_day_playground=args.playground or c.delivery_day_playground, day_choice=args.day_choice,
                removal_objective=args.objective, **kw)
    a = Assumptions(short_notice_mode=args.short_notice, packet_assignment=args.assignment,
                    travel_time_factor=args.travel_time_factor)
    r = run_scenario(net, M, c, a, progress=lambda m: print("..", m))
    for k, v in r.summary.items():
        print(f"{k:28s} {v}")
    print(r.checks[["check", "status", "violations"]].to_string(index=False))
    out = write_excel(r, net, args.out or Path("results") / f"{c.run_id}.xlsx")
    print("written", out)


if __name__ == "__main__":
    main()
