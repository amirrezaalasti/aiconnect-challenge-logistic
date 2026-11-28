"""Output tables in the data pack's own schema (Output_Legs / Output_Stops / Output_Packets / Output_Branch_Delivery /
PITCH_SUMMARY) and the Excel export into a copy of the original workbook."""
from __future__ import annotations

import datetime as dt
import math
import shutil
from pathlib import Path

import pandas as pd

from .config import WEEKDAYS
from .data import Network, weekday_name
from .matrix import Matrix


def _ref(res) -> dt.datetime:
    return dt.datetime.fromisoformat(res.assumptions.reference_monday)


def _dt_day_base(res, wd: int, s: float) -> dt.datetime:
    """Day-base seconds of delivery weekday wd -> datetime in the reference week."""
    return _ref(res) + dt.timedelta(days=wd - 1, seconds=round(s))


def _dt_abs_min(res, m: float) -> dt.datetime:
    return _ref(res) + dt.timedelta(minutes=round(m))


def build_tables(res, net: Network, M: Matrix) -> None:
    sid = res.controls.run_id
    legs, stops = [], []
    job_arrival: dict[str, tuple[str, float, int]] = {}
    for t in res.tours:
        v = net.vehicles[t.vehicle]
        for l in t.legs:
            util = (l.occupied_slots / v.capacity) if v.slot_based else (l.volume_units / v.capacity)
            load_ok = (l.occupied_slots if v.slot_based else l.volume_units) <= v.capacity + 1e-9
            legs.append(dict(scenario_id=sid, tour_id=t.tour_id, leg_no=l.leg_no, vehicle_id=t.vehicle,
                             from_id=l.from_id, to_id=l.to_id, distance_km=round(l.distance_km, 3),
                             empty_km=round(l.distance_km, 3) if l.volume_units <= 1e-9 else 0.0,
                             driving_minutes=round(l.driving_minutes, 2), volume_units=l.volume_units,
                             occupied_slots=int(l.occupied_slots) if v.slot_based else 0, eur_per_km=v.eur_km,
                             distance_cost_eur=round(l.distance_km * v.eur_km, 2),
                             capacity_utilization=round(util, 4), capacity_check="OK" if load_ok else "VIOLATION",
                             delivery_day=weekday_name(t.wd), tour_kind=t.kind, origin_id=t.origin,
                             late_pass=t.late_pass))
        for s in t.stops:
            a = _dt_day_base(res, t.wd, s.arrival_s)
            stops.append(dict(scenario_id=sid, tour_id=t.tour_id, stop_no=s.stop_no, node_id=s.node_id,
                              node_type=s.node_type, vehicle_id=t.vehicle, arrival_datetime=a,
                              departure_datetime=_dt_day_base(res, t.wd, s.departure_s),
                              unloaded_volume=s.unloaded_volume, charged_delivery_stop=bool(s.charged),
                              eur_per_stop=v.eur_stop if s.charged else 0.0,
                              stop_cost_eur=v.eur_stop if s.charged else 0.0, arrival_weekday_no=a.isoweekday(),
                              stop_kind=s.kind, delivery_day=weekday_name(t.wd), tour_kind=t.kind,
                              job_keys=",".join(s.job_keys)))
            for k in s.job_keys:
                job_arrival[k] = (t.tour_id, s.arrival_s, t.wd)
    L, S = pd.DataFrame(legs), pd.DataFrame(stops)

    # ---- packets ---------------------------------------------------------------------------------
    jobs = res.jobs
    chunks = jobs.groupby(["branch_id", "wd"])["job_key"].apply(list).to_dict()
    late_keys = set().union(*[d.late_keys for d in res.day_plans.values()]) if res.day_plans else set()
    unserved_keys = {k for d in res.day_plans.values() for k, _ in d.unserved}
    cutoff = net.rules["branch_delivery_cutoff"]
    rows = []
    for p in res.packets.itertuples(index=False):
        keys = chunks.get((p.branch_id, p.deliv_wd), []) if p.deliv_wd >= 0 else []
        served_keys = [k for k in keys if k in job_arrival]
        served_frac = len(served_keys) / len(keys) if keys else 0.0
        arr_abs = None
        tour = ""
        if served_keys:
            arr_s = max(job_arrival[k][1] for k in served_keys)
            tour = ",".join(sorted({job_arrival[k][0] for k in served_keys}))
            arr_abs = (p.deliv_day - 1) * 1440 + arr_s / 60.0
        latest_abs = p.deadline_s * 1440 + cutoff
        served_v = p.volume * served_frac
        on_time = served_v if (arr_abs is not None and arr_abs <= latest_abs + 0.5) else 0.0
        rows.append(dict(scenario_id=sid, packet_id=p.packet_id, branch_id=p.branch_id, volume_units=p.volume,
                         order_datetime=_dt_abs_min(res, p.order_min), ready_datetime=_dt_abs_min(res, p.ready_min),
                         baseline_appointment=(_ref(res) + dt.timedelta(days=int(p.appt))).date(),
                         scenario_appointment=(_ref(res) + dt.timedelta(days=int(p.appt_s))).date(),
                         baseline_lead_days=int(p.lead), scenario_lead_days=len(p.window),
                         latest_arrival=_dt_abs_min(res, latest_abs),
                         actual_arrival=_dt_abs_min(res, arr_abs) if arr_abs is not None else None,
                         served_volume=served_v, on_time_volume=on_time,
                         affected_volume=p.volume if p.affected else 0.0,
                         waiting_volume_days=p.volume * p.wait_days, lead_bucket=p.lead_label,
                         short_notice=bool(p.short), delivery_day=weekday_name(p.deliv_wd) if p.deliv_wd >= 0 else "",
                         tour_id=tour, status=("UNSERVED" if served_v < p.volume - 1e-12 else
                                               "LATE" if on_time < served_v - 1e-12 else "ON_TIME")))
    P = pd.DataFrame(rows)

    # ---- branch delivery --------------------------------------------------------------------------
    visits = S[(S.node_type == "BRANCH")].groupby("node_id")["delivery_day"].nunique().to_dict() if len(S) else {}
    if res.decisions is not None and len(res.decisions):
        B = res.decisions.copy()
        B["run_id"] = sid
    else:
        B = pd.DataFrame([dict(run_id=sid, branch_id=b, selected_delivery_days=",".join(WEEKDAYS[d] for d in sorted(res.calendars[b])),
                               removed_delivery_day="", selected_visits_week=0, affected_volume=0.0,
                               added_wait_days=0.0, decision_reason="Baseline calendar (playground off)")
                          for b in net.branches.index])
    B["selected_visits_week"] = B.branch_id.map(lambda b: int(visits.get(b, 0)))

    # ---- unserved / late ----------------------------------------------------------------------------
    U = []
    for d in res.day_plans.values():
        for k, reason in d.unserved:
            r = jobs.set_index("job_key").loc[k]
            U.append(dict(delivery_day=weekday_name(d.wd), job_key=k, branch_id=r.branch_id, volume=r.volume,
                          status="UNSERVED", reason=reason))
        for k in d.late_keys:
            r = jobs.set_index("job_key").loc[k]
            U.append(dict(delivery_day=weekday_name(d.wd), job_key=k, branch_id=r.branch_id, volume=r.volume,
                          status="LATE", reason="no on-time route found; served later the same delivery day"))
    for p in res.packets[res.packets.infeasible].itertuples():
        U.append(dict(delivery_day="", job_key=p.packet_id, branch_id=p.branch_id, volume=p.volume,
                      status="UNSERVED", reason="no feasible delivery day within 3 weeks under the scenario calendar"))
    U = pd.DataFrame(U, columns=["delivery_day", "job_key", "branch_id", "volume", "status", "reason"])

    # ---- day plans ------------------------------------------------------------------------------------
    D = []
    for d in res.day_plans.values():
        lm = [t for t in d.tours if t.kind == "LASTMILE"]
        lh = [t for t in d.tours if t.kind == "LINEHAUL"]
        dv = lambda ts, cond: sum(s.unloaded_volume for t in ts if cond(t) for s in t.stops if s.kind == "DELIVERY")
        via = {h: dv(lm, lambda t, h=h: t.origin == h) for h in net.hub_ids}
        D.append(dict(delivery_day=weekday_name(d.wd), hubs_used="+".join(d.hubs_used) or "EDC only",
                      units_delivered=round(dv(lm, lambda t: True), 3),
                      units_from_edc=round(dv(lm, lambda t: t.origin == net.edc_id), 3),
                      **{f"units_via_{h}": round(v, 3) for h, v in via.items()},
                      linehaul_units=round(sum(s.unloaded_volume for t in lh for s in t.stops if s.kind == "HUB_UNLOAD"), 3),
                      linehaul_trucks=sum(t.vehicle == "TRUCK" for t in lh), linehaul_vans=sum(t.vehicle == "VAN" for t in lh),
                      method=d.method, subsets_solved=d.subsets_tried, lastmile_tours=len(lm),
                      vans=sum(t.vehicle == "VAN" for t in d.tours), trucks=sum(t.vehicle == "TRUCK" for t in d.tours),
                      linehaul_tours=len(lh), linehaul_cost_eur=round(d.linehaul_cost, 2), cost_eur=round(d.cost, 2),
                      break_repairs=d.repairs, unserved_jobs=len(d.unserved), late_jobs=len(d.late_keys),
                      optimisation_note=getattr(d, "notes", "")))
    D = pd.DataFrame(D)

    # ---- summary --------------------------------------------------------------------------------------
    dist_cost = float(L.distance_cost_eur.sum()) if len(L) else 0.0
    stop_cost = float(S.stop_cost_eur.sum()) if len(S) else 0.0
    total = float(P.volume_units.sum())
    served = float(P.served_volume.sum())
    on_time = float(P.on_time_volume.sum())
    aff = float(P.affected_volume.sum())
    wait = float(P.waiting_volume_days.sum())
    late_v = served - on_time
    unserved_v = total - served
    status = "FEASIBLE" if unserved_v < 1e-9 and late_v < 1e-9 else ("FEASIBLE_WITH_LATE" if unserved_v < 1e-9 else "PARTIAL_UNSERVED")
    lh_cost = float(sum(d.linehaul_cost for d in res.day_plans.values()))
    res.summary = {
        "run_id": sid, "result_status": status, "modeled_cost_eur": round(dist_cost + stop_cost, 2),
        "distance_km": round(float(L.distance_km.sum()), 1), "empty_km": round(float(L.empty_km.sum()), 1),
        "tour_count": int(L.tour_id.nunique()) if len(L) else 0,
        "average_leg_utilization": round(float(L.capacity_utilization.mean()), 4) if len(L) else 0.0,
        "capacity_violations": int((L.capacity_check != "OK").sum()) if len(L) else 0,
        "appointment_volume": round(total, 4), "served_volume": round(served, 4),
        "on_time_share": round(on_time / total, 6) if total else 0.0, "affected_volume": round(aff, 4),
        "average_added_wait_days": round(wait / aff, 3) if aff > 0 else 0.0,
        # extras
        "distance_cost_eur": round(dist_cost, 2), "stop_cost_eur": round(stop_cost, 2),
        "linehaul_cost_eur": round(lh_cost, 2), "charged_stops": int(S.charged_delivery_stop.sum()) if len(S) else 0,
        "lastmile_tours": int((L.groupby("tour_id").tour_kind.first() == "LASTMILE").sum()) if len(L) else 0,
        "linehaul_tours": int((L.groupby("tour_id").tour_kind.first() == "LINEHAUL").sum()) if len(L) else 0,
        "vans_required_peak_day": int(D.vans.max()) if len(D) else 0,
        "trucks_required_peak_day": int(D.trucks.max()) if len(D) else 0,
        "loaded_leg_utilization": round(float(L.loc[L.volume_units > 0, "capacity_utilization"].mean()), 4) if len(L) else 0.0,
        "late_volume": round(late_v, 4), "unserved_volume": round(unserved_v, 4),
        "units_delivered": round(float(D.units_delivered.sum()), 3) if len(D) else 0.0,
        "units_from_edc_direct": round(float(D.units_from_edc.sum()), 3) if len(D) else 0.0,
        "units_via_hubs": round(float(sum(D[c].sum() for c in D.columns if c.startswith("units_via_"))), 3) if len(D) else 0.0,
        "linehaul_truck_trips": int(D.linehaul_trucks.sum()) if len(D) else 0,
        "linehaul_van_trips": int(D.linehaul_vans.sum()) if len(D) else 0,
        "branch_visits_week": int(S[S.node_type == "BRANCH"].groupby(["node_id", "delivery_day"]).ngroups) if len(S) else 0,
        "removed_delivery_days": int((B.removed_delivery_day != "").sum()) if "removed_delivery_day" in B else 0,
        "demand_scale": res.controls.demand_scale, "hub_mode": res.controls.hub_mode,
        "delivery_day_playground": res.controls.delivery_day_playground, "day_choice": res.controls.day_choice,
        "removal_objective": res.controls.removal_objective,
        "short_notice_mode": res.assumptions.short_notice_mode, "packet_assignment": res.assumptions.packet_assignment,
        "travel_time_factor": res.assumptions.travel_time_factor, "matrix": res.matrix_note,
        "network_edits": len(net.edits), "branches_in_network": int(len(net.branches)),
        "runtime_seconds": round(res.runtime_s, 1),
    }
    A = pd.DataFrame(res.assumptions.describe(), columns=["parameter", "value", "meaning"])
    if net.edits:
        A = pd.concat([A, pd.DataFrame([dict(parameter=f"network_edit:{e['point']}", value=e["change"], meaning=e["detail"])
                                        for e in net.edits])], ignore_index=True)
    H = pd.DataFrame([dict(hub_id=h, freight_ready=(_dt_day_base(res, 1, i["ready_s"]).strftime("%H:%M") if i["ready_s"] else "unusable"),
                           linehaul_mode=i["mode"], via=i["via"], detail=i["reason"]) for h, i in res.hub_info.items()])
    res.tables = {"Output_Legs": L, "Output_Stops": S, "Output_Packets": P, "Output_Branch_Delivery": B,
                  "Unserved_Late": U, "Day_Plans": D, "Assumptions": A, "Hub_Linehaul": H}


def write_excel(res, net: Network, out_path: str | Path) -> Path:
    """Write results into a copy of the original data pack (template sheets filled) plus extra sheets."""
    from openpyxl import load_workbook

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(net.source_path, out)
    wb = load_workbook(out)
    # controls used
    if "PITCH_CONTROLS" in wb.sheetnames:
        ws = wb["PITCH_CONTROLS"]
        cmap = {"run_id": res.controls.run_id, "demand_scale": res.controls.demand_scale,
                "hub_mode": res.controls.hub_mode, "delivery_day_playground": str(res.controls.delivery_day_playground),
                "test_delivery_day": res.controls.test_delivery_day,
                "comparison_tolerance_eur": res.controls.comparison_tolerance_eur}
        for row in ws.iter_rows(min_row=2):
            if row[0].value in cmap:
                row[1].value = cmap[row[0].value]
    for name in ["Output_Legs", "Output_Stops", "Output_Packets", "Output_Branch_Delivery"]:
        df = res.tables[name]
        if name in wb.sheetnames:
            ws = wb[name]
            header = [c.value for c in ws[1] if c.value]
        else:
            ws = wb.create_sheet(name)
            header = []
        cols = header + [c for c in df.columns if c not in header]
        ws.delete_rows(1, ws.max_row)
        ws.append(cols)
        for r in df[cols].itertuples(index=False):
            ws.append([None if (isinstance(x, float) and math.isnan(x)) else x for x in r])
    ws = wb["PITCH_SUMMARY"] if "PITCH_SUMMARY" in wb.sheetnames else wb.create_sheet("PITCH_SUMMARY")
    seen = set()
    for row in ws.iter_rows(min_row=2):
        k = row[0].value
        if k in res.summary:
            row[1].value = res.summary[k]
            seen.add(k)
    for k, v in res.summary.items():
        if k not in seen:
            ws.append([k, v])
    extra = {"Unserved_Late": res.tables["Unserved_Late"], "Day_Plans": res.tables["Day_Plans"],
             "Hub_Linehaul": res.tables["Hub_Linehaul"], "Assumptions": res.tables["Assumptions"],
             "Checker": res.checks}
    if net.edits:
        extra["Network_Edits"] = pd.DataFrame(net.edits, columns=["point", "type", "change", "detail"])
    for name, df in extra.items():
        if name in wb.sheetnames:
            del wb[name]
        ws = wb.create_sheet(name)
        ws.append(list(df.columns))
        for r in df.itertuples(index=False):
            ws.append(list(r))
    wb.save(out)
    return out
