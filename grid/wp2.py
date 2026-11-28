"""WP2 delivery-day playground: remove at most one weekday for eligible branches when it saves >= tolerance."""
from __future__ import annotations

import pandas as pd

from .config import DAY_IDX, WEEKDAYS, Assumptions, Controls
from .data import Network
from .demand import apply_calendars, generate_packets
from .matrix import Matrix


def _removal_saving(net: Network, M: Matrix, ref, branch: str, wd: int) -> tuple[float, str]:
    """Exact cost the reference routes save if `branch` is not visited on weekday `wd` (stop + detour)."""
    saving, notes = 0.0, []
    plan = ref.day_plans.get(wd)
    if plan is None:
        return 0.0, "no route that day"
    for t in plan.tours:
        if t.kind != "LASTMILE":
            continue
        seq = [s.node_id for s in t.stops if s.kind in ("START", "DELIVERY", "END")]
        if branch not in seq:
            continue
        v = net.vehicles[t.vehicle]
        km_old = sum(M.km(x, y) for x, y in zip(seq, seq[1:]))
        new = [x for x in seq if x != branch]
        n_removed = len(seq) - len(new)
        if len(new) == 2:           # tour served only this branch -> whole tour disappears
            km_new, stop_save = 0.0, n_removed
        else:
            km_new, stop_save = sum(M.km(x, y) for x, y in zip(new, new[1:])), n_removed
        saving += (km_old - km_new) * v.eur_km + stop_save * v.eur_stop
        notes.append(f"{t.tour_id}: -{km_old - km_new:.1f} km, -{stop_save} stop")
    return saving, "; ".join(notes) if notes else "branch not routed that day"


def decide_removals(net: Network, M: Matrix, ref, controls: Controls, a: Assumptions):
    tol = controls.comparison_tolerance_eur
    max_removed = int(net.rules.get("max_delivery_days_removed", 1))
    base_cals = {b: frozenset(d) for b, d in net.branches["delivery_days"].items()}
    packets = generate_packets(net, controls, a)
    rows, removals = [], {}
    for bid, b in net.branches.iterrows():
        cal = base_cals[bid]
        sel = ",".join(WEEKDAYS[d] for d in sorted(cal))
        if not b.service_lead_extension_allowed or max_removed < 1:
            rows.append(dict(run_id=controls.run_id, branch_id=bid, selected_delivery_days=sel, removed_delivery_day="",
                             selected_visits_week=len(cal), affected_volume=0.0, added_wait_days=0.0,
                             estimated_saving_eur=0.0, candidates_evaluated="",
                             decision_reason="Kept: not eligible (service_lead_extension_allowed = False)"))
            continue
        days = [DAY_IDX[controls.test_delivery_day]] if controls.day_choice == "test_day" else sorted(cal)
        days = [d for d in days if d in cal]
        pb = packets[packets.branch_id == bid]
        cands = []
        for d in days:
            new_cal = {bid: frozenset(x for x in cal if x != d)}
            pp = apply_calendars(pb, net, a, new_cal, {bid: cal})
            if pp.infeasible.any():
                cands.append(dict(day=d, saving=0.0, aff=0.0, vd=0.0, ok=False, note="no feasible later appointment"))
                continue
            aff = float(pp.loc[pp.affected, "volume"].sum())
            vd = float((pp.volume * pp.wait_days).sum())
            s, note = _removal_saving(net, M, ref, bid, d)
            cands.append(dict(day=d, saving=s, aff=aff, vd=vd, ok=True, note=note))
        evaluated = "; ".join(f"{WEEKDAYS[c['day']]} EUR {c['saving']:.2f} / {c['aff']:.3f} u" for c in cands)
        ok = [c for c in cands if c["ok"]]
        if not ok:
            rows.append(dict(run_id=controls.run_id, branch_id=bid, selected_delivery_days=sel, removed_delivery_day="",
                             selected_visits_week=len(cal), affected_volume=0.0, added_wait_days=0.0,
                             estimated_saving_eur=0.0, candidates_evaluated=evaluated,
                             decision_reason="Kept: removing the day leaves packets without a feasible appointment"))
            continue
        clear = [c for c in ok if c["saving"] >= tol]
        if controls.removal_objective == "service" and clear:
            best = min(clear, key=lambda c: (round(c["vd"], 9), round(c["aff"], 9), -c["saving"]))
        else:
            best = max(ok, key=lambda c: (round(c["saving"], 2), -c["vd"], -c["aff"]))
        if best["saving"] >= tol:
            removals[bid] = best["day"]
            new_cal = sorted(x for x in cal if x != best["day"])
            avg_wait = best["vd"] / best["aff"] if best["aff"] > 0 else 0.0
            reason = (f"Removed {WEEKDAYS[best['day']]}: saves EUR {best['saving']:.2f}/week >= EUR {tol:.0f} "
                      f"({best['note']}); {best['aff']:.3f} units move to a later appointment")
            rows.append(dict(run_id=controls.run_id, branch_id=bid, selected_delivery_days=",".join(WEEKDAYS[x] for x in new_cal),
                             removed_delivery_day=WEEKDAYS[best["day"]], selected_visits_week=len(new_cal),
                             affected_volume=best["aff"], added_wait_days=avg_wait, estimated_saving_eur=best["saving"],
                             candidates_evaluated=evaluated, decision_reason=reason))
        else:
            rows.append(dict(run_id=controls.run_id, branch_id=bid, selected_delivery_days=sel, removed_delivery_day="",
                             selected_visits_week=len(cal), affected_volume=0.0, added_wait_days=0.0,
                             estimated_saving_eur=best["saving"], candidates_evaluated=evaluated,
                             decision_reason=f"Kept: best saving EUR {best['saving']:.2f} ({WEEKDAYS[best['day']]}) "
                                             f"< tolerance EUR {tol:.0f}"))
    return removals, pd.DataFrame(rows)
