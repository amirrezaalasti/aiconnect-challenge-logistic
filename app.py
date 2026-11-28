"""Playable pitch layer: change controls -> rerun -> see routes and KPI deltas.  Run:  streamlit run app.py"""
from __future__ import annotations

import io
import tempfile
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pydeck as pdk
import streamlit as st

from grid.config import WEEKDAYS, Assumptions
from grid.data import load_network
from grid.export import write_excel
from grid.matrix import build_matrix
from grid.run import run_scenario

ROOT = Path(__file__).resolve().parent
st.set_page_config(page_title="AI Grid weekly plan", layout="wide")


@st.cache_resource
def load():
    net = load_network(str(ROOT / "data_pack.xlsx"))
    return net, build_matrix(net)


@st.cache_resource(show_spinner="Solving baseline…")
def baseline(short_notice_mode: str, packet_assignment: str, tt: float):
    net, M = load()
    a = Assumptions(short_notice_mode=short_notice_mode, packet_assignment=packet_assignment, travel_time_factor=tt)
    return run_scenario(net, M, net.default_controls(), a)


net, M = load()
c0 = net.default_controls()

with st.sidebar:
    st.header("Scenario controls")
    demand = st.slider("Demand scale", 0.5, 2.0, float(c0.demand_scale), 0.1, key="demand")
    hub_mode = st.radio("Hub mode", ["ALL_ACTIVE", "EDC_ONLY"], index=0 if c0.hub_mode == "ALL_ACTIVE" else 1, key="hub")
    play = st.toggle("Delivery-day playground", value=c0.delivery_day_playground, key="play",
                     help="Eligible branches (service_lead_extension_allowed) may drop at most one weekday when it saves >= tolerance.")
    day_choice = st.radio("Which day may be removed", ["best", "test_day"], key="daychoice",
                          format_func=lambda x: "Optimiser picks the day" if x == "best" else "Only the test day",
                          disabled=not play)
    test_day = st.selectbox("Test day", WEEKDAYS[1:6], index=WEEKDAYS[1:6].index(c0.test_delivery_day), key="testday",
                            disabled=not play)
    objective = st.radio("Removal objective", ["service", "saving"], key="objective", disabled=not play,
                         format_func=lambda x: "Least added waiting (among days >= tolerance)" if x == "service" else "Largest saving")
    tol = st.number_input("Comparison tolerance (EUR/week)", 0.0, 500.0, float(c0.comparison_tolerance_eur), 5.0,
                          key="tol", disabled=not play)
    st.divider()
    st.header("Assumptions")
    mode = st.radio("Short-notice timing", ["R005", "R006"], key="mode",
                    format_func=lambda x: "R005: arrive 1 delivery day before" if x == "R005" else "R006: short notice may arrive on appointment morning")
    assign = st.radio("Packet-to-day assignment", ["level", "latest"], key="assign",
                      format_func=lambda x: "Level each branch's daily load" if x == "level" else "Deliver at the deadline")
    tt = st.slider("Travel-time buffer (traffic sensitivity)", 1.0, 1.4, 1.0, 0.05, key="tt",
                   help="Multiplies the free-flow road matrix times. Tours run overnight; use >1 to test robustness.")
    run = st.button("Run scenario", type="primary", use_container_width=True)

base = baseline(mode, assign, tt)
controls = replace(c0, run_id="SCENARIO", demand_scale=demand, hub_mode=hub_mode, delivery_day_playground=play,
                   day_choice=day_choice, test_delivery_day=test_day, removal_objective=objective,
                   comparison_tolerance_eur=tol)
a = Assumptions(short_notice_mode=mode, packet_assignment=assign, travel_time_factor=tt)
if run:
    with st.spinner("Rerunning model…"):
        st.session_state["res"] = run_scenario(net, M, controls, a, reference=base)
res = st.session_state.get("res")
if res is None or res.assumptions != a:
    res = base

s, b = res.summary, base.summary
fails = int((res.checks.status == "FAIL").sum())
st.title("Weekly delivery plan")
st.caption(f"{s['run_id']} · {s['result_status']} · checker {len(res.checks) - fails}/{len(res.checks)} passed · "
           f"runtime {s['runtime_seconds']} s · {s['matrix']}")
if fails:
    st.error("The independent checker found violations. See the Checker tab.")
if s["unserved_volume"] > 0:
    st.warning(f"{s['unserved_volume']:.2f} units cannot be served in this scenario. Reasons are in the 'Late & unserved' tab.")

def kpi(col, label, key, fmt="{:,.0f}", inverse=False):
    v, bv = s[key], b[key]
    delta = None if res is base else (fmt.format(v - bv) if isinstance(v, (int, float)) else None)
    col.metric(label, fmt.format(v), delta, delta_color="inverse" if inverse else "normal")

c = st.columns(7)
kpi(c[0], "Modelled cost (EUR)", "modeled_cost_eur", inverse=True)
kpi(c[1], "Distance (km)", "distance_km", inverse=True)
kpi(c[2], "Tours / week", "tour_count", inverse=True)
kpi(c[3], "Leg utilisation", "average_leg_utilization", "{:.1%}")
kpi(c[4], "On-time share", "on_time_share", "{:.2%}")
kpi(c[5], "Affected volume", "affected_volume", "{:.3f}", inverse=True)
kpi(c[6], "Added wait (days)", "average_added_wait_days", "{:.2f}", inverse=True)

# ------------------------------------------------------------------ map
L, S = res.tables["Output_Legs"], res.tables["Output_Stops"]
day = st.segmented_control("Delivery day", ["Tue", "Wed", "Thu", "Fri", "Sat"], default="Tue", key="day")
only_changed = st.toggle("Highlight tours that changed vs baseline", value=res is not base, key="chg")

def tour_signatures(r):
    S2 = r.tables["Output_Stops"]
    sig = S2[S2.node_type == "BRANCH"].groupby("tour_id").node_id.apply(tuple)
    return set(sig.values), sig

base_sigs, _ = tour_signatures(base)
_, sigs = tour_signatures(res)
coords = {n: (float(net.hubs.at[n, "lon"]), float(net.hubs.at[n, "lat"])) if n in net.hubs.index else
          (float(net.branches.at[n, "lon"]), float(net.branches.at[n, "lat"])) for n in M.ids}
palette = {"EDC_Start_Hub": [42, 120, 214], "HUB_01": [27, 175, 122], "HUB_02": [235, 104, 52]}
paths = []
for tid, g in S[(S.delivery_day == day) & (S.stop_kind != "BREAK")].groupby("tour_id"):
    g = g.sort_values("stop_no")
    origin = g.node_id.iloc[0]
    kind = g.tour_kind.iloc[0]
    changed = res is not base and tid in sigs.index and sigs[tid] not in base_sigs
    col = palette.get(origin, [120, 120, 120])
    if kind == "LINEHAUL":
        col = [40, 40, 40]
    alpha = 230 if (not only_changed or changed or res is base) else 50
    paths.append(dict(tour=tid, path=[list(coords[n]) for n in g.node_id], color=col + [alpha],
                      width=5 if kind == "LINEHAUL" else (4 if changed else 2.5),
                      info=f"{tid} · {g.vehicle_id.iloc[0]} · {len(g) - 2} stops"))
removed = set(res.decisions.loc[res.decisions.removed_delivery_day != "", "branch_id"]) if len(res.decisions) else set()
pts = [dict(id=bid, lon=r.lon, lat=r.lat, vol=r.avg_load_week_syn,
            color=[217, 59, 59, 230] if bid in removed else ([60, 60, 60, 200] if r.truck_access else [140, 140, 140, 200]),
            info=f"{bid} · {r.avg_load_week_syn:.2f} u/wk · {'truck' if r.truck_access else 'van only'}"
                 + (" · day removed" if bid in removed else ""))
       for bid, r in net.branches.iterrows()]
hubs = [dict(id=h, lon=r.lon, lat=r.lat, info=h) for h, r in net.hubs.iterrows()]
deck = pdk.Deck(
    map_provider="carto", map_style=pdk.map_styles.CARTO_LIGHT,
    initial_view_state=pdk.ViewState(latitude=52.6, longitude=8.2, zoom=5.8),
    layers=[pdk.Layer("PathLayer", paths, get_path="path", get_color="color", get_width="width", width_units="pixels", pickable=True),
            pdk.Layer("ScatterplotLayer", pts, get_position=["lon", "lat"], get_fill_color="color",
                      get_radius="vol * 900 + 1500", pickable=True),
            pdk.Layer("ScatterplotLayer", hubs, get_position=["lon", "lat"], get_fill_color=[20, 20, 20, 255],
                      get_radius=6000, pickable=True)],
    tooltip={"text": "{info}"})
st.pydeck_chart(deck, use_container_width=True, height=560)
st.caption("Blue = EDC tours · orange = HUB_02 · green = HUB_01 · black thick = linehaul · red dots = branches with a removed day")

# ------------------------------------------------------------------ tabs
tabs = st.tabs(["Day plans", "Tours", "Branch decisions", "Affected packets", "Late & unserved", "Checker", "Assumptions", "Compare"])
with tabs[0]:
    st.dataframe(res.tables["Day_Plans"], use_container_width=True, hide_index=True)
    st.dataframe(res.tables["Hub_Linehaul"], use_container_width=True, hide_index=True)
with tabs[1]:
    tours = L.groupby("tour_id").agg(day=("delivery_day", "first"), kind=("tour_kind", "first"), vehicle=("vehicle_id", "first"),
                                     origin=("origin_id", "first"), km=("distance_km", "sum"), empty_km=("empty_km", "sum"),
                                     drive_min=("driving_minutes", "sum"), dist_cost=("distance_cost_eur", "sum"),
                                     util=("capacity_utilization", "mean"))
    stops = S[S.charged_delivery_stop].groupby("tour_id").agg(stops=("node_id", "count"), stop_cost=("stop_cost_eur", "sum"))
    tours = tours.join(stops).fillna(0)
    tours["cost_eur"] = tours.dist_cost + tours.stop_cost
    st.dataframe(tours.round(2), use_container_width=True)
    pick = st.selectbox("Trace a tour", tours.index, key="trace")
    st.dataframe(S[S.tour_id == pick][["stop_no", "node_id", "node_type", "stop_kind", "arrival_datetime", "departure_datetime",
                                       "unloaded_volume", "charged_delivery_stop", "stop_cost_eur"]], hide_index=True, use_container_width=True)
    st.dataframe(L[L.tour_id == pick][["leg_no", "from_id", "to_id", "distance_km", "empty_km", "driving_minutes", "volume_units",
                                       "occupied_slots", "capacity_utilization", "distance_cost_eur", "capacity_check"]], hide_index=True, use_container_width=True)
with tabs[2]:
    B = res.tables["Output_Branch_Delivery"]
    st.dataframe(B.sort_values("removed_delivery_day", ascending=False), use_container_width=True, hide_index=True)
with tabs[3]:
    P = res.tables["Output_Packets"]
    st.dataframe(P[P.affected_volume > 0], use_container_width=True, hide_index=True)
with tabs[4]:
    st.dataframe(res.tables["Unserved_Late"], use_container_width=True, hide_index=True)
with tabs[5]:
    st.dataframe(res.checks, use_container_width=True, hide_index=True)
with tabs[6]:
    st.dataframe(res.tables["Assumptions"], use_container_width=True, hide_index=True)
with tabs[7]:
    keys = ["result_status", "modeled_cost_eur", "distance_cost_eur", "stop_cost_eur", "linehaul_cost_eur", "distance_km",
            "empty_km", "tour_count", "average_leg_utilization", "on_time_share", "late_volume", "unserved_volume",
            "affected_volume", "average_added_wait_days", "removed_delivery_days", "vans_required_peak_day",
            "trucks_required_peak_day", "runtime_seconds"]
    st.dataframe(pd.DataFrame({"baseline": [str(b[k]) for k in keys], "scenario": [str(s[k]) for k in keys]}, index=keys),
                 use_container_width=True)

with tempfile.TemporaryDirectory() as td:
    p = write_excel(res, net, Path(td) / f"{res.controls.run_id}.xlsx")
    st.download_button("Download results (data pack schema, .xlsx)", p.read_bytes(), file_name=p.name)
