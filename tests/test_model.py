"""Rule tests. Fast tests cover timing logic; the slow test runs the baseline and proves the checker catches tampering."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from grid.config import DAY_IDX, Assumptions
from grid.data import load_network
from grid.demand import apply_calendars, deadline_day, generate_packets, window

ROOT = Path(__file__).resolve().parents[1]
TUE_SAT = frozenset(range(1, 6))


@pytest.fixture(scope="module")
def net():
    return load_network(str(ROOT / "data_pack.xlsx"))


def test_data_pack_is_clean(net):
    assert net.issues == []
    assert len(net.branches) == 174 and net.edc_id == "EDC_Start_Hub"
    assert net.rules["delivery_days"] == [1, 2, 3, 4, 5]


def test_r005_deadlines(net):
    a = Assumptions(short_notice_mode="R005")
    # appointment Wed -> glass by Tue 08:00; Mon and Tue appointments -> Saturday before
    assert deadline_day(DAY_IDX["Wed"], TUE_SAT, True, net, a) == DAY_IDX["Tue"]
    assert deadline_day(DAY_IDX["Mon"], TUE_SAT, False, net, a) == DAY_IDX["Sat"] - 7
    assert deadline_day(DAY_IDX["Tue"], TUE_SAT, False, net, a) == DAY_IDX["Sat"] - 7


def test_r006_short_notice_same_day(net):
    a = Assumptions(short_notice_mode="R006")
    assert deadline_day(DAY_IDX["Wed"], TUE_SAT, True, net, a) == DAY_IDX["Wed"]
    assert deadline_day(DAY_IDX["Wed"], TUE_SAT, False, net, a) == DAY_IDX["Tue"]   # only short notice
    assert deadline_day(DAY_IDX["Mon"], TUE_SAT, True, net, a) == DAY_IDX["Sat"] - 7  # no Monday delivery


def test_lead_one_has_single_day_window(net):
    a = Assumptions()
    p = generate_packets(net, net.default_controls(), a)
    lead1 = p[p.lead == 1].iloc[0]
    assert len(window(lead1.ready_min, lead1.appt, TUE_SAT, True, net, a)) == 1
    tail = p[p.lead == a.tail_lead_days].iloc[0]
    w = window(tail.ready_min, tail.appt, TUE_SAT, False, net, a)
    assert len(w) == a.tail_lead_days and {d % 7 for d in w} == set(TUE_SAT)


def test_volume_matches_weekly_demand_sheet(net):
    p = generate_packets(net, net.default_controls(), Assumptions())
    assert abs(p.volume.sum() - net.weekly_demand_sheet.appointment_volume_week_scaled.sum()) < 1e-9
    p2 = generate_packets(net, replace(net.default_controls(), demand_scale=1.3), Assumptions())
    assert abs(p2.volume.sum() - 1.3 * p.volume.sum()) < 1e-9


def test_brief_example_wednesday_removal(net):
    """Brief: removing Wednesday moves only the affected short-notice demand to the next feasible appointment."""
    a = Assumptions(short_notice_mode="R005")
    bid = net.branches.index[net.branches.service_lead_extension_allowed][0]
    p = generate_packets(net, net.default_controls(), a)
    p = p[p.branch_id == bid]
    no_wed = frozenset(TUE_SAT - {DAY_IDX["Wed"]})
    q = apply_calendars(p, net, a, {bid: no_wed}, {bid: TUE_SAT})
    aff = q[q.affected]
    assert set(aff.lead) == {1} and set(aff.appt) == {DAY_IDX["Thu"]}       # Thu appointments needed Wed glass
    assert set(aff.appt_s) == {DAY_IDX["Fri"]} and set(aff.wait_days) == {1}
    assert not q.infeasible.any()
    assert all(w for w in q.window)


def test_friday_removal_affects_least_under_r005(net):
    a = Assumptions(short_notice_mode="R005")
    elig = net.branches.index[net.branches.service_lead_extension_allowed]
    p = generate_packets(net, net.default_controls(), a)
    p = p[p.branch_id.isin(elig)]
    aff = {}
    for d in range(1, 6):
        cals = {b: frozenset(TUE_SAT - {d}) for b in elig}
        q = apply_calendars(p, net, a, cals, {b: TUE_SAT for b in elig})
        aff[d] = q.loc[q.affected, "volume"].sum()
    assert min(aff, key=aff.get) == DAY_IDX["Fri"]


@pytest.mark.slow
def test_baseline_feasible_and_checker_catches_tampering(net):
    from grid.checker import run_checks
    from grid.matrix import build_matrix
    from grid.run import run_scenario

    M = build_matrix(net)
    r = run_scenario(net, M, net.default_controls(), Assumptions())
    assert (r.checks.status != "FAIL").all(), r.checks
    assert r.summary["on_time_share"] > 0.999
    t = {k: v.copy() for k, v in r.tables.items()}
    i = t["Output_Stops"].index[(t["Output_Stops"].vehicle_id == "VAN") & (t["Output_Stops"].stop_kind == "DELIVERY")][0]
    t["Output_Stops"].loc[i, "unloaded_volume"] += 10          # overload one van
    c = run_checks(t, net, M, r).set_index("check")
    assert c.loc["Capacity per leg (VAN volume, TRUCK Supplainer slots)", "status"] == "FAIL"


# ---- what-if point edits (grid/edits.py) ----------------------------------------------------------
def test_point_edits_add_move_remove(net):
    from grid.edits import EditError, apply_edits, edited_matrix
    from grid.matrix import haversine_matrix

    e = {"branches": [{"id": "TEST_01", "new": True, "lat": 51.2, "lon": 7.1, "avg_load_week_syn": 3.0,
                       "truck_access": False, "delivery_days": ["Tue", "Thu", "Sat"]},
                      {"id": "A_1002", "lat": 53.9, "avg_load_week_syn": 6.0}],
         "hubs": [{"id": "HUB_01", "transfer_minutes": 45}], "removed": ["A_1005"]}
    n2 = apply_edits(net, e)
    assert len(net.branches) == 174 and net.edits == []                     # input untouched
    assert "TEST_01" in n2.branches.index and "A_1005" not in n2.branches.index
    assert n2.branches.at["TEST_01", "delivery_days"] == [1, 3, 5] and not n2.branches.at["TEST_01", "truck_access"]
    assert abs(n2.lead_shares.loc["TEST_01"].sum() - 1) < 1e-9
    assert n2.branches.at["A_1002", "lat"] == 53.9 and n2.hubs.at["HUB_01", "transfer_minutes"] == 45
    assert {x["change"] for x in n2.edits} == {"added", "edited", "removed"}
    p = generate_packets(n2, n2.default_controls(), Assumptions())
    assert abs(p[p.branch_id == "TEST_01"].volume.sum() - 3.0) < 1e-9

    M = haversine_matrix(net)
    M2 = edited_matrix(M, net, n2)
    assert M2.ids == n2.node_ids()
    assert M2.km("EDC_Start_Hub", "A_1003") == M.km("EDC_Start_Hub", "A_1003")   # unchanged pair reused
    assert M2.km("EDC_Start_Hub", "A_1002") != M.km("EDC_Start_Hub", "A_1002")   # moved point re-measured
    assert M2.km("TEST_01", "HUB_01") > 0 and M2.km("TEST_01", "TEST_01") == 0

    for bad in ({"branches": [{"id": "A_1003", "new": True, "lat": 51, "lon": 7}]},
                {"branches": [{"id": "X", "new": True, "lat": 80, "lon": 7}]},
                {"branches": [{"id": "Y", "new": True, "lat": 51, "lon": 7, "delivery_days": ["Mon"]}]},
                {"removed": ["NOPE"]}):
        with pytest.raises(EditError):
            apply_edits(net, bad)
    assert apply_edits(net, {"branches": [{"id": "A_1002", "avg_load_week_syn": float(net.branches.at["A_1002", "avg_load_week_syn"])}]}) is net
