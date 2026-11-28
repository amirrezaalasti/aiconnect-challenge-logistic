# AI Grid weekly delivery model

Turns a local workbook (`data_pack.xlsx`, not part of this repository) into a feasible weekly VAN/TRUCK plan
from the EDC through optional hubs to the branches, and makes three controls playable: demand scale, hub mode and
removal of one delivery day for eligible branches.

The workbook, pitch deck, scenario workbooks, road-matrix cache, and precomputed showcase files are not in this repository.

## Run

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt fastapi "uvicorn[standard]"
.venv/bin/python server.py                     # showcase UI -> http://127.0.0.1:8000  (?preset=Drop%20a%20day etc.)
.venv/bin/streamlit run app.py                 # simpler developer view
.venv/bin/python -m grid.cli --playground      # one run from the command line, writes results/<run_id>.xlsx
.venv/bin/python scripts/run_scenarios.py      # pitch scenario set for both timing readings + results/scenarios.json
.venv/bin/python -m pytest -q                  # rule tests (add -m "not slow" to skip the solver test)
```

The road matrix comes from openrouteservice (`ORS_API_KEY` in `.env`, endpoint `api.heigit.org`) and is cached in
`cache/`. Only synthetic node IDs and coordinates are sent, as the brief allows. Without a key or network, the model
falls back to a straight-line estimate and says so in every output.

## Pipeline

1. `grid/data.py` loads every sheet with explicit types and validates it. Rules are read by parameter name, never hard-coded.
2. `grid/matrix.py` builds a 177 × 177 directed distance/time matrix once. TRUCK time = VAN time ÷ `speed_factor_relative`.
3. `grid/demand.py` creates about 11k packets (branch × appointment day × lead bucket). Each packet gets an order-ready time,
   a deadline and a window of feasible delivery days. Day removal reschedules packets to the earliest feasible later
   appointment, and the assignment step picks each packet's delivery day.
4. `grid/run.py` + `grid/routing.py` solve each delivery day with VROOM: EDC and active hubs as depots, VAN and TRUCK,
   two capacity dimensions `[van volume, truck slots = ceil(volume) per branch]`, `truck_access` as a skill,
   540 min `max_travel_time`, and job windows 00:00–08:00 on the delivery day. Every useful hub subset is solved,
   and the best plan is picked by (unserved, late, cost).
5. `grid/schedule.py` simulates every tour with the R009/R010 break rule and R008 dwell. Deadlines are solved with 45 min
   headroom, an exact pass catches the rest, and anything still late is reported, never hidden.
6. `grid/linehaul.py` supplies hubs: direct truck, relay via another hub, or vans, choosing the cheapest legal option for the day's hub volume.
7. `grid/wp2.py` handles the delivery-day playground: exact removal saving from the reference routes, acceptance at or above the
   tolerance, and affected volume and added wait per branch.
8. `grid/export.py` writes the data pack's own Output_* sheets and PITCH_SUMMARY into a copy of the workbook.
9. `grid/checker.py` is an independent checker that re-walks the exported tables: volume reconciliation, capacity per leg,
   truck access, connection matrix, distance and cost reconciliation, driving limit, breaks, dwell, return to origin,
   calendar, cutoff, readiness and hub transfer timing.

## Showcase UI (`server.py` + `web/`)

- Presets for the pitch: Baseline, Drop a day, Wednesday test, EDC only, Demand ±30%, Traffic +15%, R006 reading.
- Map of every tour of the selected delivery day, coloured by origin, with real road geometry (openrouteservice
  directions, cached in `cache/geom/`). Changed tours are tagged and can be isolated.
- Night replay: press ▶ to watch vans leave the EDC at 20:00 and the hub after the linehaul arrives, stop, take breaks
  and return.
- KPI strip with deltas against the baseline of the same assumptions (cost, units, km, tours, vans, on-time, affected, wait).
- Drill-downs: tour timeline and stop table, branch week (units per day, removed day, reason), delivery-day decisions,
  day plans with units per origin, late/unserved with reasons, checker, assumptions, baseline comparison.
- Download the run as `.xlsx` in the data pack's own schema.
- **Network points** (what-if testing, `grid/edits.py`): add test branches by clicking the map, or click any branch or hub
  to move it (drag the handle, *Pick on map*, or type lat/lon) and change its weekly volume, truck access, day-removal
  eligibility and delivery days (hubs: `transfer_minutes`); branches can also be removed. A test branch copies its
  appointment shares, urgency mix and ready time from the nearest (or a chosen) data-pack branch. Only changed points
  get new matrix rows (openrouteservice, else a straight line calibrated on the matrix; cached in `cache/`). With
  default controls the KPIs compare the edited network with the original one; otherwise with the edited network's own
  baseline. Edits are listed in the *Point edits* tab, the `Assumptions` table and a `Network_Edits` export sheet.
- Every control, KPI and point field has an ⓘ tooltip that explains the parameter.
- **Live rule check** (map toggle *Rule check*, opens when ▶ is pressed): follows the replay clock and shows, per rule
  (R001 readiness and hub transfer, capacity, R009/R010 continuous driving and breaks, R011 daily driving, R008 dwell,
  R003 08:00 arrival, truck access, R012 return, R013 single driver), the current value against its limit, the
  binding vehicle, and OK / tight / violated. Vehicles get an amber or red ring as they approach or break a limit;
  the footer links to the whole-week checker.

## Optimisation

- **Linehaul right-sizing** (`run.trim_linehaul`): when a hub's load is at most `trim_max_units` over a multiple of the truck's slots, the
  cheapest hub deliveries are pinned to another origin (VROOM skill per origin) and the day is re-solved; the result is kept
  only if service is unchanged and cost falls.
- **Parallel delivery days** in worker processes (`parallel_days`), solver matrices cached per worker by content.
- **Quick mode**: exploration level 4 instead of 5, with no ALNS polish.
- **Exact-rule ALNS polish** (`grid/improve.py`, `improve_seconds`, default 5 s/day): ruin-and-recreate + simulated
  annealing on top of VROOM, every candidate checked against the exact break rule, the daily driving limit, the arrival window,
  capacity and truck access; the objective includes the linehaul trucks each hub load needs.

## Assumptions (switchable or documented, exported to the `Assumptions` sheet)

| Assumption | Default | Switch |
|---|---|---|
| Short-notice timing | R005: every packet arrives ≥ 1 delivery day before the appointment | `short_notice_mode = R006`: 1-day-lead packets may arrive 08:00 on the appointment day |
| Packet-to-day assignment | level each branch's daily load | `latest` = deliver at the deadline |
| Lateness | never traded for cost (service first, then cost) | fixed |
| Daily drive limit | covers the whole tour including the return | fixed |
| Order readiness | freight ready 20:00 on the evening before the first available delivery day | fixed |
| 10+ day lead | 11 delivery days (flexible across the week) | `tail_lead_days` |
| Hub-based vehicles, relay via hub | allowed (R012, Connection_Matrix) | fixed |
| Hub unload | charged stop + 15 min + transfer_minutes | fixed |
| Branch arrival | on the delivery day itself (00:00–08:00), checked via `arrival_weekday_no` | fixed |
| Traffic | free-flow matrix; overnight tours | `travel_time_factor` (e.g. 1.15) |
| Day removal | optimiser picks the day with the least added waiting among days saving ≥ tolerance | `removal_objective = saving`, `day_choice = test_day` |

## Out of scope (from the brief)

Nationwide completion, multi-week optimisation, multi-day tours, driver-state carryover, hub location design, cost
allocation per packet, production integration and validated real-world savings. Results are a best-known feasible plan
for synthetic data, not a proven optimum.
