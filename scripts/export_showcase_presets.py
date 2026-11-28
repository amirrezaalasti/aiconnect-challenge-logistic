"""Write the eight pitch presets as JSON the published site serves without the solver.

Each file is the same payload as POST /api/run, plus export_file pointing at the workbook
already in results/.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from server import RunRequest  # noqa: E402

# (slug, workbook, control overrides, assumption overrides) — same deltas as web/app.js PRESETS.
PRESETS = [
    ("baseline", "BASELINE_R005", {}, {}),
    ("drop-a-day", "S1_R005", {"delivery_day_playground": True, "day_choice": "best", "removal_objective": "service"}, {}),
    ("wednesday", "S3_R005", {"delivery_day_playground": True, "day_choice": "test_day", "test_delivery_day": "Wed"}, {}),
    ("edc-only", "S4_R005", {"hub_mode": "EDC_ONLY"}, {}),
    ("demand-up", "S5_R005", {"demand_scale": 1.3}, {}),
    ("demand-down", "S6_R005", {"demand_scale": 0.7}, {}),
    ("traffic", "TT115_R005", {}, {"travel_time_factor": 1.15}),
    ("r006", "BASELINE_R006", {}, {"short_notice_mode": "R006"}),
]


def _body(controls: dict, assumptions: dict) -> dict:
    """Match the JSON the showcase UI posts for this preset (no point edits)."""
    c = server.NET.default_controls()
    return {
        "controls": {
            "run_id": "SHOWCASE",
            "demand_scale": controls.get("demand_scale", c.demand_scale),
            "hub_mode": controls.get("hub_mode", "ALL_ACTIVE"),
            "delivery_day_playground": controls.get("delivery_day_playground", False),
            "day_choice": controls.get("day_choice", "best"),
            "test_delivery_day": controls.get("test_delivery_day", c.test_delivery_day),
            "removal_objective": controls.get("removal_objective", "service"),
            "comparison_tolerance_eur": controls.get("comparison_tolerance_eur", c.comparison_tolerance_eur),
        },
        "assumptions": {
            "short_notice_mode": assumptions.get("short_notice_mode", "R005"),
            "packet_assignment": "level",
            "travel_time_factor": assumptions.get("travel_time_factor", 1.0),
            "linehaul_trim": True,
            "exploration_level": 5,
            "improve_seconds": 5,
        },
        "network": {},
    }


def main() -> None:
    out_dir = ROOT / "web" / "presets"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = server.meta()
    meta["geometry"] = True
    meta["published"] = True
    (ROOT / "web" / "meta.json").write_text(json.dumps(meta))
    print("wrote web/meta.json", flush=True)
    for slug, xlsx, controls, assumptions in PRESETS:
        dest = out_dir / f"{slug}.json"
        print(f"solving {slug}…", flush=True)
        resp = server.run(RunRequest(**_body(controls, assumptions)))
        raw = resp.body
        data = json.loads(raw if isinstance(raw, str) else bytes(raw))
        data["export_file"] = f"exports/{xlsx}.xlsx"
        dest.write_text(json.dumps(data))
        s = data["summary"]
        print(f"  {slug}: EUR {s['modeled_cost_eur']:,.2f}  {s['result_status']}  {dest.stat().st_size // 1024} KB", flush=True)


if __name__ == "__main__":
    main()
