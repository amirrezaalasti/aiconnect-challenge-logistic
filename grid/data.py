"""Load and validate the synthetic data pack. Every rule is read by parameter, never hard-coded."""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

import pandas as pd

from .config import DAY_IDX, WEEKDAYS, Controls

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _bool(x) -> bool:
    return str(x).strip().lower() in ("true", "1", "yes", "y")


def _minutes(x) -> int:
    """Excel time / 'HH:MM' / fraction-of-day -> minutes after midnight."""
    if isinstance(x, dt.time):
        return x.hour * 60 + x.minute
    if isinstance(x, dt.datetime):
        return x.hour * 60 + x.minute
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return int(round(float(x) * 1440)) if float(x) < 1.5 else int(x)
    s = str(x).strip()
    h, m = s.split(":")[:2]
    return int(h) * 60 + int(m)


def parse_days(spec: str) -> list[int]:
    """'Tue-Sat' or 'Tue,Wed,Thu' -> sorted weekday indices (Mon=0)."""
    spec = str(spec).strip()
    if "-" in spec and "," not in spec:
        a, b = [s.strip()[:3].title() for s in spec.split("-")]
        return list(range(DAY_IDX[a], DAY_IDX[b] + 1))
    return sorted(DAY_IDX[s.strip()[:3].title()] for s in spec.split(",") if s.strip())


@dataclass
class Vehicle:
    vid: str
    capacity: float
    eur_km: float
    eur_stop: float
    speed_factor: float
    slot_based: bool            # TRUCK: capacity counted in Supplainer slots
    slot_volume: float = 1.0    # volume held by one Supplainer


@dataclass
class Network:
    branches: pd.DataFrame                 # index branch_id
    hubs: pd.DataFrame                     # index hub_id (EDC included)
    edc_id: str
    vehicles: dict[str, Vehicle]
    rules: dict
    lead_shares: pd.DataFrame              # index branch_id, columns = lead in delivery days (int; tail coded as 0)
    controls: dict
    connections: set[tuple[str, str, str]]
    weekly_demand_sheet: pd.DataFrame
    source_path: str
    issues: list[str] = field(default_factory=list)
    edits: list[dict] = field(default_factory=list)   # what-if point edits applied on top of the data pack

    @property
    def hub_ids(self) -> list[str]:
        return [h for h in self.hubs.index if h != self.edc_id]

    def node_ids(self) -> list[str]:
        return [self.edc_id] + self.hub_ids + list(self.branches.index)

    def node_type(self, node: str) -> str:
        if node == self.edc_id:
            return "EDC"
        if node in self.hubs.index:
            return "HUB"
        return "BRANCH"

    def default_controls(self) -> Controls:
        c = self.controls
        return Controls(
            run_id=str(c.get("run_id", "BASELINE")),
            demand_scale=float(c.get("demand_scale", 1.0)),
            hub_mode=str(c.get("hub_mode", "ALL_ACTIVE")),
            delivery_day_playground=_bool(c.get("delivery_day_playground", False)),
            test_delivery_day=str(c.get("test_delivery_day", "Wed"))[:3].title(),
            comparison_tolerance_eur=float(c.get("comparison_tolerance_eur", 10)),
            runtime_target_seconds=int(float(c.get("runtime_target_seconds", 120))),
        )


def load_network(path: str) -> Network:
    xl = pd.ExcelFile(path)
    issues: list[str] = []

    # --- Branches -------------------------------------------------------------------------
    b = pd.read_excel(xl, "Branches").dropna(subset=["branch_id"])
    b["branch_id"] = b["branch_id"].astype(str).str.strip()
    b = b.set_index("branch_id")
    if b.index.duplicated().any():
        issues.append("Duplicate branch_id values")
    b["lat"] = b["lat"].astype(float)
    b["lon"] = b["lon"].astype(float)
    b["avg_load_week_syn"] = b["avg_load_week_syn"].astype(float)
    b["truck_access"] = b["truck_access"].map(_bool)
    b["service_lead_extension_allowed"] = b["service_lead_extension_allowed"].map(_bool)
    share_cols = [f"appointment_share_{d}" for d in DAY_KEYS]
    b[share_cols] = b[share_cols].astype(float)
    bad = (b[share_cols].sum(axis=1) - 1).abs() > 1e-6
    if bad.any():
        issues.append(f"{bad.sum()} branches: appointment shares do not sum to 1")
    b["delivery_days"] = b["baseline_delivery_days"].map(parse_days)
    b["edc_ready_min"] = b["edc_ready_time"].map(_minutes)

    # --- Hubs -----------------------------------------------------------------------------
    h = pd.read_excel(xl, "Hubs").dropna(subset=["hub_id"])
    h["hub_id"] = h["hub_id"].astype(str).str.strip()
    h = h.set_index("hub_id")
    h["lat"] = h["lat"].astype(float)
    h["lon"] = h["lon"].astype(float)
    h["transfer_minutes"] = h["transfer_minutes"].astype(float).fillna(0).astype(int)
    h["capacity_limited"] = h["capacity_limited"].map(_bool)
    edc = next((i for i in h.index if "EDC" in i.upper()), h.index[0])
    if h["capacity_limited"].any():
        issues.append("A hub is capacity_limited=True; hub throughput limits are not modelled in this version")

    # --- Vehicles -------------------------------------------------------------------------
    t = pd.read_excel(xl, "Transport_Options").dropna(subset=["vehicle_id"])
    vehicles = {}
    for _, r in t.iterrows():
        slot = str(r.get("capacity_unit", "")).lower().startswith("supplainer")
        su = r.get("supplainer_volume_units")
        vehicles[str(r.vehicle_id)] = Vehicle(
            vid=str(r.vehicle_id), capacity=float(r.capacity_max), eur_km=float(r.eur_per_km),
            eur_stop=float(r.eur_per_stop), speed_factor=float(r.speed_factor_relative), slot_based=slot,
            slot_volume=float(su) if su is not None and not (isinstance(su, float) and math.isnan(su)) else 1.0)

    # --- Rules ----------------------------------------------------------------------------
    r = pd.read_excel(xl, "Delivery_Rules").dropna(subset=["parameter"])
    rules: dict = {}
    for _, row in r.iterrows():
        p, v, unit = str(row.parameter), row.value, str(row.unit)
        if "time of day" in unit:
            rules[p] = _minutes(v)
        elif p == "delivery_days":
            rules[p] = parse_days(v)
        elif unit.lower().startswith("boolean"):
            rules[p] = _bool(v)
        else:
            rules[p] = int(float(v))
    required = ["default_edc_ready_time", "branch_delivery_cutoff", "delivery_days", "glass_arrival_lead_days",
                "glass_arrival_lead_days_exception", "max_delivery_days_removed", "unload_minutes",
                "max_continuous_drive", "break_duration", "max_daily_drive", "return_to_origin_required"]
    for k in required:
        if k not in rules:
            issues.append(f"Delivery_Rules missing {k}")
    allowed_days = set(rules.get("delivery_days", []))
    for bid, days in b["delivery_days"].items():
        if not set(days) <= allowed_days:
            issues.append(f"{bid}: baseline delivery days outside R004 calendar")
    lo, hi = rules.get("earliest_edc_ready_time", 0), rules.get("default_edc_ready_time", 1440)
    out = b[(b.edc_ready_min < lo) | (b.edc_ready_min > hi)]
    if len(out):
        issues.append(f"{len(out)} branches with edc_ready_time outside {lo}-{hi} min")

    # --- Urgency --------------------------------------------------------------------------
    s = pd.read_excel(xl, "Speed_of_Delivery").dropna(subset=["branch_id"])
    s["branch_id"] = s["branch_id"].astype(str).str.strip()
    s = s.set_index("branch_id")
    lead = pd.DataFrame(index=s.index)
    for c in s.columns:
        tag = c.replace("speed_", "").replace("d", "")
        lead[0 if tag.endswith("+") else int(tag)] = s[c].astype(float)
    if ((lead.sum(axis=1) - 1).abs() > 1e-6).any():
        issues.append("Speed_of_Delivery shares do not sum to 1 for some branches")
    missing = set(b.index) - set(lead.index)
    if missing:
        issues.append(f"{len(missing)} branches without urgency profile")

    # --- Controls, connections, demand sheet ----------------------------------------------
    pc = pd.read_excel(xl, "PITCH_CONTROLS").dropna(subset=["parameter"])
    controls = {str(k): v for k, v in zip(pc.parameter, pc.value)}
    cm = pd.read_excel(xl, "Connection_Matrix").dropna(subset=["from_type"])
    conns = {(str(x.from_type), str(x.to_type), str(x.vehicle_id)) for x in cm.itertuples() if _bool(x.allowed)}
    wd = pd.read_excel(xl, "Weekly_Demand").dropna(subset=["branch_id"]).set_index("branch_id")

    return Network(branches=b, hubs=h, edc_id=edc, vehicles=vehicles, rules=rules, lead_shares=lead,
                   controls=controls, connections=conns, weekly_demand_sheet=wd, source_path=path, issues=issues)


def weekday_name(i: int) -> str:
    return WEEKDAYS[i % 7]
