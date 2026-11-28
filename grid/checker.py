"""Independent checker. Re-walks the EXPORTED tables (not solver internals) against the data pack's rules."""
from __future__ import annotations

import math

import pandas as pd

from .data import DAY_KEYS, Network
from .matrix import Matrix


def run_checks(tables: dict[str, pd.DataFrame], net: Network, M: Matrix, res) -> pd.DataFrame:
    L, S, P = tables["Output_Legs"], tables["Output_Stops"], tables["Output_Packets"]
    R = net.rules
    out = []

    def add(check, violations, detail, info=False):
        out.append(dict(check=check, status=("INFO" if info else ("PASS" if violations == 0 else "FAIL")),
                        violations=int(violations), detail=detail))

    # 1 volume reconciliation against the data pack (avg x weekday shares x demand_scale)
    expected = float((net.branches.avg_load_week_syn * res.controls.demand_scale
                      * net.branches[[f"appointment_share_{d}" for d in DAY_KEYS]].sum(axis=1)).sum())
    total = float(P.volume_units.sum())
    served, on_time = float(P.served_volume.sum()), float(P.on_time_volume.sum())
    add("Volume reconciliation", int(abs(total - expected) > 1e-6),
        f"packets {total:.4f} = demand {expected:.4f}; on time {on_time:.4f} + late {served - on_time:.4f} "
        f"+ unserved {total - served:.4f}")
    stop_vol = float(S.loc[S.node_type == "BRANCH", "unloaded_volume"].sum())
    add("Delivered volume = served packets", int(abs(stop_vol - served) > 1e-3),
        f"branch unloads {stop_vol:.4f} vs served packets {served:.4f}")

    # 2 capacity per leg, recomputed from the stops of each tour
    viol, viol_cons = 0, 0
    for tid, st in S.groupby("tour_id"):
        veh = net.vehicles[st.vehicle_id.iloc[0]]
        st = st.sort_values("stop_no")
        drops = st[st.stop_kind.isin(["DELIVERY", "HUB_UNLOAD"])]
        vols = list(drops.unloaded_volume)
        lg = L[L.tour_id == tid].sort_values("leg_no")
        for i, leg in enumerate(lg.itertuples()):
            onboard = sum(vols[i:])
            if veh.slot_based:
                need = sum(math.ceil(v / veh.slot_volume - 1e-6) for v in vols[i:])
                if need > veh.capacity or leg.occupied_slots > veh.capacity or leg.occupied_slots + 1e-9 < need:
                    viol += 1
            elif onboard > veh.capacity + 1e-6:
                viol += 1
            if abs(onboard - leg.volume_units) > 1e-3:
                viol_cons += 1
    add("Capacity per leg (VAN volume, TRUCK Supplainer slots)", viol,
        "TRUCK slots = sum of ceil(volume) per drop group; VAN <= 5 units on every leg")
    add("Leg load consistent with stops", viol_cons, "volume_units on each leg equals the remaining drops")

    # 3 truck access
    tb = S[(S.vehicle_id == "TRUCK") & (S.node_type == "BRANCH")]
    bad = tb[~tb.node_id.map(net.branches.truck_access)]
    add("Truck access", len(bad), "no TRUCK stop at a branch with truck_access = False")

    # 4 connection matrix
    nt = lambda n: net.node_type(n)
    badc = sum((nt(r.from_id), nt(r.to_id), r.vehicle_id) not in net.connections for r in L.itertuples())
    add("Connection matrix", badc, "every leg (from type, to type, vehicle) is allowed")

    # 5 distance traceability + cost reconciliation
    badd = sum(abs(M.km(r.from_id, r.to_id) - r.distance_km) > 0.01 for r in L.itertuples())
    add("Leg distance = road matrix", badd, f"matrix: {M.provider}")
    badk = sum(abs(r.distance_km * net.vehicles[r.vehicle_id].eur_km - r.distance_cost_eur) > 0.011 for r in L.itertuples())
    cost = float(L.distance_cost_eur.sum() + S.stop_cost_eur.sum())
    add("Cost reconciliation", badk + int(abs(cost - res.summary["modeled_cost_eur"]) > 0.05),
        f"EUR {L.distance_cost_eur.sum():,.2f} distance + EUR {S.stop_cost_eur.sum():,.2f} charged stops = "
        f"EUR {cost:,.2f}")

    # 6 timing: driving limit, breaks, dwell, return to origin
    maxd, maxc, brk, unload = R["max_daily_drive"], R["max_continuous_drive"], R["break_duration"], R["unload_minutes"]
    bad_drive = bad_break = bad_dwell = bad_ret = bad_time = 0
    worst = 0.0
    for tid, st in S.groupby("tour_id"):
        st = st.sort_values("stop_no")
        lg = L[L.tour_id == tid]
        drive = float(lg.driving_minutes.sum())
        worst = max(worst, drive)
        bad_drive += drive > maxd + 1e-6
        if st.node_id.iloc[0] != st.node_id.iloc[-1] or st.stop_kind.iloc[0] != "START" or st.stop_kind.iloc[-1] != "END":
            bad_ret += 1
        cont, seg_total, prev_dep = 0.0, 0.0, None
        legs = list(lg.sort_values("leg_no").driving_minutes)
        li, leg_left = 0, legs[0] if legs else 0
        nstops = len(st)
        for r in st.itertuples():
            if prev_dep is not None:
                gap = (r.arrival_datetime - prev_dep).total_seconds() / 60
                drv = min(gap, leg_left)        # driving part of the gap; the rest is waiting
                seg_total += drv
                leg_left -= drv
                cont += drv
                if gap - drv >= brk - 1e-6:     # waiting long enough counts as a break
                    cont = 0.0
                if cont > maxc + 0.05:          # timestamps are exported to whole seconds
                    bad_break += 1
                if r.stop_kind != "BREAK":
                    li += 1
                    leg_left = legs[li] if li < len(legs) else 0
            if r.stop_kind == "BREAK":
                if (r.departure_datetime - r.arrival_datetime).total_seconds() / 60 < brk - 1e-6:
                    bad_break += 1
                cont = 0.0
            if r.charged_delivery_stop and abs((r.departure_datetime - r.arrival_datetime).total_seconds() / 60 - unload) > 0.01:
                bad_dwell += 1
            prev_dep = r.departure_datetime
        bad_time += abs(seg_total - drive) > 0.1 + 0.02 * nstops
    add("Daily driving limit (R011)", bad_drive, f"longest tour drives {worst:.0f} of {maxd} min")
    add("Breaks (R009/R010)", bad_break, f"never more than {maxc} min continuous driving; breaks {brk} min")
    add("Unload dwell (R008)", bad_dwell, f"{unload} min at every charged stop")
    add("Return to origin (R012)", bad_ret, "every tour starts and ends at its EDC/hub origin")
    add("Timestamps consistent with driving", bad_time, "arrival/departure gaps match leg driving minutes")

    # 7 delivery calendar + cutoff + readiness
    br = S[S.node_type == "BRANCH"]
    cal_bad = sum((r.arrival_datetime.weekday()) not in res.calendars[r.node_id] for r in br.itertuples())
    add("Delivery calendar (R004 / scenario days)", cal_bad, "every branch arrival falls on a selected delivery day")
    ot = P[P.on_time_volume > 0]
    late_bad = int((ot.actual_arrival > ot.latest_arrival).sum())
    add("On-time packets meet latest arrival (R003/R005/R006)", late_bad, "latest arrival = 08:00 on the deadline day")
    srv = P[P.served_volume > 0]
    starts = S[S.stop_kind == "START"].set_index("tour_id").departure_datetime
    stop_arr = S[S.node_type == "BRANCH"].groupby(["tour_id", "node_id"]).arrival_datetime.max()
    rb = 0
    for r in srv.itertuples():
        for t in str(r.tour_id).split(","):
            if not t or starts.get(t) is None:
                continue
            # tours repeat weekly: shift the reference-week tour to the week the packet actually travels in
            weeks = round((r.actual_arrival - stop_arr[(t, r.branch_id)]).total_seconds() / (7 * 86400))
            if starts[t] + pd.Timedelta(days=7 * weeks) < r.ready_datetime:
                rb += 1
    add("Freight readiness (R001)", rb, "no packet leaves its origin before it is ready")
    lh = S[(S.tour_kind == "LINEHAUL") & (S.stop_kind == "HUB_UNLOAD")]
    hb = 0
    for tid, st in S[(S.tour_kind == "LASTMILE") & (S.stop_kind == "START") & (S.node_type == "HUB")].groupby("tour_id"):
        r = st.iloc[0]
        arr = lh[(lh.node_id == r.node_id) & (lh.delivery_day == r.delivery_day)]
        if len(arr) == 0:
            hb += 1
            continue
        need = arr.departure_datetime.max() + pd.Timedelta(minutes=int(net.hubs.at[r.node_id, "transfer_minutes"]))
        hb += r.departure_datetime < need
    add("Hub transfer timing", hb, "hub tours leave after linehaul unload + transfer_minutes")

    # 8 transparency
    late_v, uns_v = served - on_time, total - served
    add("Late / unserved shown explicitly", 0, f"late {late_v:.4f} u, unserved {uns_v:.4f} u (see Unserved_Late)", info=True)
    return pd.DataFrame(out)
