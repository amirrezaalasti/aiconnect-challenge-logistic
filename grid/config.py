"""Run controls (from PITCH_CONTROLS) and modelling assumptions (documented switches)."""
from __future__ import annotations

from dataclasses import asdict, dataclass

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DAY_IDX = {d: i for i, d in enumerate(WEEKDAYS)}


@dataclass(frozen=True)
class Controls:
    """Editable pitch controls. Defaults are overwritten by the PITCH_CONTROLS sheet."""

    run_id: str = "BASELINE"
    demand_scale: float = 1.0
    hub_mode: str = "ALL_ACTIVE"            # ALL_ACTIVE | EDC_ONLY
    delivery_day_playground: bool = False
    test_delivery_day: str = "Wed"
    day_choice: str = "best"                # best = optimiser picks the day | test_day = only test_delivery_day
    comparison_tolerance_eur: float = 10.0
    removal_objective: str = "service"      # service = least added waiting among days clearing the tolerance | saving = max EUR
    runtime_target_seconds: int = 120

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Assumptions:
    """Readings of ambiguous rules. Each one is logged into every export."""

    # R005: every packet must arrive >= R005 delivery days before its appointment.
    # R006: short-notice (lead = 1 delivery day) packets may arrive on the appointment day (R006 = 0 days).
    short_notice_mode: str = "R005"
    # latest = each packet travels on its deadline day; level = spread flexible packets evenly over a branch's days.
    packet_assignment: str = "level"
    tail_lead_days: int = 11                 # treatment of the speed_10+d bucket
    bulk_min_km: float = 0.0                 # bulk assignment: only branches at least this far from the EDC
    bulk_min_window: int = 2                 # bulk assignment: only packets with at least this many feasible days
    travel_time_factor: float = 1.0          # buffer on matrix driving times (traffic / realism sensitivity)
    # Fixed readings (documented, not switchable in this version)
    respect_order_readiness: bool = True     # freight cannot leave before order readiness (20:00 on order day)
    drive_limit_scope: str = "full_tour"     # 540 min driving covers outbound + return
    hub_based_vehicles: bool = True          # tours may start/end at HUB_01 / HUB_02 (R012)
    hub_unload_is_charged_stop: bool = True  # linehaul unload at hub = charged stop + 15 min + transfer_minutes
    cyclic_week: bool = True                 # typical recurring week; Saturday serves next Mon/Tue
    allow_late_for_cost: bool = False        # service first: maximise on-time volume, then minimise cost
    linehaul_delivers_branches: bool = False # EDC->hub trucks run hub-to-hub only
    # Solver / optimisation
    linehaul_trim: bool = True               # right-size hub loads to whole 38-slot trucks
    trim_max_units: float = 12.0             # only trim when the extra truck would carry at most this much
    parallel_days: bool = True               # solve delivery days in parallel worker processes
    improve_seconds: float = 5.0             # exact-rule ALNS polish per delivery day (0 = off)
    exploration_level: int = 5
    threads: int = 8
    reference_monday: str = "2026-01-05"     # synthetic date used only to print datetimes

    def as_dict(self) -> dict:
        return asdict(self)

    def describe(self) -> list[tuple[str, str, str]]:
        """(parameter, value, meaning) rows for the Assumptions sheet / UI."""
        return [
            ("short_notice_mode", self.short_notice_mode,
             "R005: all packets arrive >= 1 delivery day before the appointment. "
             "R006: short-notice (1-day lead) packets may arrive 08:00 on the appointment day."),
            ("packet_assignment", self.packet_assignment,
             "Which delivery day carries a flexible packet: 'latest' = its deadline, 'level' = even out each branch's daily load."),
            ("tail_lead_days", str(self.tail_lead_days), "speed_10+d bucket treated as this many delivery days of lead."),
            ("improve_seconds", f"{self.improve_seconds:g}",
             "Seconds per delivery day of exact-rule ALNS polishing after VROOM (ruin-and-recreate, simulated annealing)."),
            ("travel_time_factor", f"{self.travel_time_factor:.2f}",
             "Multiplier on road-matrix driving times. The matrix is free-flow; tours run overnight, so 1.0 is the base and higher values test robustness to traffic."),
            ("respect_order_readiness", str(self.respect_order_readiness),
             "Packets become ready at edc_ready_time on the evening before their first available delivery day; never shipped earlier."),
            ("drive_limit_scope", self.drive_limit_scope, "R011 540 min daily driving covers the full tour including the return leg."),
            ("hub_based_vehicles", str(self.hub_based_vehicles), "Tours may start and end at a hub (R012 'EDC or hub origin')."),
            ("hub_unload_is_charged_stop", str(self.hub_unload_is_charged_stop),
             "Linehaul unloading at a hub is a charged stop with R008 dwell, followed by the hub transfer_minutes."),
            ("cyclic_week", str(self.cyclic_week), "Typical recurring week; deliveries for Mon/Tue appointments happen the Saturday before."),
            ("allow_late_for_cost", str(self.allow_late_for_cost),
             "No lateness penalty is given, so the objective is lexicographic: served on time > served late > unserved, then cost."),
            ("linehaul_delivers_branches", str(self.linehaul_delivers_branches), "EDC->hub trucks do not stop at branches."),
            ("empty_km", "load = 0", "A leg is empty when nothing is on board (mostly return legs)."),
            ("vehicle_ready_time", "max(edc_ready_time)", "EDC tours depart at the latest branch readiness so every packet on board is ready."),
        ]
