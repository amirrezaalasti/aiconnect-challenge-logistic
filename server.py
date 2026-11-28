"""Showcase server: FastAPI around the model + a static web front end (web/).

Run:  .venv/bin/python server.py      then open http://127.0.0.1:8000
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import asdict, fields, replace
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from grid.config import WEEKDAYS, Assumptions, Controls
from grid.data import Network, load_network, weekday_name
from grid.edits import LAT_RANGE, LON_RANGE, MAX_NEW, EditError, apply_edits, edited_matrix, edits_key
from grid.export import write_excel
from grid.matrix import _env_key, build_matrix
from grid.run import Result, run_scenario

ROOT = Path(__file__).resolve().parent
NET = load_network(str(ROOT / "data_pack.xlsx"))
M = build_matrix(NET)
GEOM_DIR = ROOT / "cache" / "geom"
GEOM_DIR.mkdir(parents=True, exist_ok=True)
ORS_KEY = _env_key(ROOT)
_lock = threading.Lock()                # one solve at a time (the solver already uses all cores)
_geo_lock = threading.Lock()
_last_geo = [0.0]
_baselines: dict[tuple, Result] = {}
_runs: dict[str, tuple[Result, Network]] = {}
_networks: dict[str, tuple[Network, object]] = {"": (NET, M)}

app = FastAPI(title="AI Grid weekly plan")


@app.on_event("shutdown")
def _stop_workers():
    """Stop the solver's worker processes with the server, so none are left orphaned."""
    import grid.run as gr
    if gr._POOL is not None:
        gr._POOL.shutdown(wait=False, cancel_futures=True)


class RunRequest(BaseModel):
    controls: dict = {}
    assumptions: dict = {}
    network: dict = {}          # point edits, see grid/edits.py


def _controls(d: dict) -> Controls:
    c = NET.default_controls()
    ok = {f.name for f in fields(Controls)}
    return replace(c, **{k: v for k, v in d.items() if k in ok})


def _assumptions(d: dict) -> Assumptions:
    ok = {"short_notice_mode", "packet_assignment", "travel_time_factor", "linehaul_trim", "exploration_level",
          "improve_seconds"}
    return Assumptions(**{k: v for k, v in d.items() if k in ok})


def _key(c: Controls, a: Assumptions, nk: str = "") -> str:
    return hashlib.sha1(json.dumps([asdict(c), asdict(a), nk], sort_keys=True, default=str).encode()).hexdigest()[:12]


def _network(edits: dict) -> tuple[str, Network, object]:
    """Edited network + matrix, cached by the canonical edit set ("" = the data pack as supplied)."""
    nk = edits_key(edits)
    if nk not in _networks:
        net = apply_edits(NET, edits)
        _networks[nk] = (net, M if net is NET else edited_matrix(M, NET, net, ORS_KEY, ROOT / "cache"))
    net, m = _networks[nk]
    return ("" if net is NET else nk), net, m          # edits that change nothing share the original network


def _baseline(a: Assumptions, nk: str = "") -> Result:
    k = (nk, tuple(sorted(asdict(a).items())))
    if k not in _baselines:
        net, m = _networks[nk]
        _baselines[k] = run_scenario(net, m, NET.default_controls(), a)
        _runs[_key(NET.default_controls(), a, nk)] = (_baselines[k], net)
    return _baselines[k]


def _nodes(net: Network) -> dict:
    return dict(
        branches=[dict(id=b, lat=r.lat, lon=r.lon, vol=round(r.avg_load_week_syn, 3), truck=bool(r.truck_access),
                       eligible=bool(r.service_lead_extension_allowed), days=[WEEKDAYS[d] for d in r.delivery_days])
                  for b, r in net.branches.iterrows()],
        hubs=[dict(id=h, lat=r.lat, lon=r.lon, edc=h == net.edc_id, transfer=int(r.transfer_minutes))
              for h, r in net.hubs.iterrows()])


def _hhmm(s: float) -> str:
    m = int(round(s / 60)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _signatures(r: Result) -> set:
    return {(t.wd, tuple(s.node_id for s in t.stops if s.kind == "DELIVERY")) for t in r.tours if t.kind == "LASTMILE"}


def _payload(r: Result, base: Result, key: str, net: Network = NET, ref: Result | None = None) -> dict:
    """`base` = baseline on the same network; `ref` = what the KPI deltas compare against (defaults to `base`)."""
    ref = ref or base
    base_sigs = _signatures(ref) if r is not ref else set()
    tours = []
    for t in r.tours:
        dist, stop = t.cost_parts(net)
        v = net.vehicles[t.vehicle]
        util = max(((l.occupied_slots / v.capacity) if v.slot_based else (l.volume_units / v.capacity)) for l in t.legs)
        sig = (t.wd, tuple(s.node_id for s in t.stops if s.kind == "DELIVERY"))
        tours.append(dict(
            id=t.tour_id, day=weekday_name(t.wd), vehicle=t.vehicle, origin=t.origin, kind=t.kind, late=t.late_pass,
            km=round(sum(l.distance_km for l in t.legs), 1), drive=round(t.drive_minutes), cost=round(dist + stop, 2),
            units=round(sum(s.unloaded_volume for s in t.stops if s.kind in ("DELIVERY", "HUB_UNLOAD")), 3),
            stops_n=sum(1 for s in t.stops if s.charged), util=round(util, 3), cap=v.capacity, slot=v.slot_based,
            # per leg: [driving minutes, volume on board, Supplainer slots on board] for the live rule check
            legs=[[round(l.driving_minutes, 2), round(l.volume_units, 3), int(l.occupied_slots)] for l in t.legs],
            changed=bool(r is not ref and t.kind == "LASTMILE" and sig not in base_sigs),
            stops=[dict(node=s.node_id, kind=s.kind, arr=_hhmm(s.arrival_s), dep=_hhmm(s.departure_s),
                        t0=round(s.arrival_s / 60 - 1080, 1), t1=round(s.departure_s / 60 - 1080, 1),
                        units=round(s.unloaded_volume, 3)) for s in t.stops]))
    P = r.tables["Output_Packets"]
    S = r.tables["Output_Stops"]
    per_day = S[S.node_type == "BRANCH"].groupby(["node_id", "delivery_day"]).unloaded_volume.sum()
    B = r.tables["Output_Branch_Delivery"].set_index("branch_id")
    branches = {}
    for bid, b in net.branches.iterrows():
        row = B.loc[bid] if bid in B.index else None
        aff = P[P.branch_id == bid]
        branches[bid] = dict(
            units={d: round(float(per_day.get((bid, d), 0.0)), 3) for d in WEEKDAYS[1:6]},
            removed=(str(row.removed_delivery_day) if row is not None and str(row.removed_delivery_day) not in ("", "nan") else ""),
            reason=str(row.decision_reason) if row is not None else "",
            affected=round(float(aff.affected_volume.sum()), 4),
            wait=round(float(aff.waiting_volume_days.sum()), 4))
    return dict(
        key=key, summary=r.summary, baseline=ref.summary, is_baseline=r is ref,
        reference="original network" if ref is not base else "baseline",
        edited_baseline=base.summary if net.edits else None, network=_nodes(net), edits=net.edits,
        checks=r.checks.to_dict("records"), day_plans=r.tables["Day_Plans"].to_dict("records"),
        hubs=r.tables["Hub_Linehaul"].to_dict("records"), unserved=r.tables["Unserved_Late"].to_dict("records"),
        assumptions=r.tables["Assumptions"].to_dict("records"), tours=tours, branches=branches)


@app.get("/api/meta")
def meta():
    c = NET.default_controls()
    vol = NET.branches.avg_load_week_syn
    return dict(
        **_nodes(NET),
        calendar=[WEEKDAYS[d] for d in NET.rules.get("delivery_days", [1, 2, 3, 4, 5])],
        limits=dict(lat=LAT_RANGE, lon=LON_RANGE, max_new=MAX_NEW, vol_min=round(float(vol.min()), 2),
                    vol_max=round(float(vol.max()), 2), vol_median=round(float(vol.median()), 2)),
        rules={k: NET.rules[k] for k in ("default_edc_ready_time", "branch_delivery_cutoff", "unload_minutes",
                                         "max_continuous_drive", "break_duration", "max_daily_drive",
                                         "return_to_origin_required", "single_driver_per_vehicle") if k in NET.rules},
        controls=asdict(c), assumptions=dict(short_notice_mode="R005", packet_assignment="level",
                                             travel_time_factor=1.0, linehaul_trim=True, exploration_level=5),
        matrix=f"{M.provider}: {M.note}", geometry=bool(ORS_KEY))


@app.post("/api/run")
def run(req: RunRequest):
    c, a = _controls(req.controls), _assumptions(req.assumptions)
    default = NET.default_controls()
    is_base = replace(c, run_id=default.run_id) == default
    c = default if is_base else replace(c, run_id="SCENARIO")
    with _lock:
        t0 = time.time()
        try:
            nk, net, m = _network(req.network)
        except EditError as e:
            raise HTTPException(422, f"Point edits: {e}") from None
        key = _key(c, a, nk)
        base = _baseline(a, nk)
        if key not in _runs:
            _runs[key] = (run_scenario(net, m, c, a, reference=base), net)
        r = base if is_base else _runs[key][0]
        # Default controls on an edited network: show the effect of the edits against the original network.
        ref = _baseline(a, "") if (is_base and nk) else base
    out = _payload(r, base, key, net, ref)
    out["wall_seconds"] = round(time.time() - t0, 1)
    return JSONResponse(json.loads(json.dumps(out, default=str)))


class GeoRequest(BaseModel):
    nodes: list[str]
    points: list[list[float]] | None = None    # [lat, lon] per node (edited/test points); defaults to the data pack


@app.post("/api/geometry")
def geometry(req: GeoRequest):
    """Road geometry for a tour (openrouteservice directions), cached on disk. Falls back to straight lines."""
    pts = req.points if req.points and len(req.points) == len(req.nodes) else [None] * len(req.nodes)
    idx, coords = [], []
    for n, p in zip(req.nodes, pts):
        if n == "BREAK":
            continue
        if p is not None:
            if len(p) != 2 or not (LAT_RANGE[0] <= p[0] <= LAT_RANGE[1] and LON_RANGE[0] <= p[1] <= LON_RANGE[1]):
                raise HTTPException(422, "point outside the supported area")
            c = [round(float(p[1]), 6), round(float(p[0]), 6)]
        elif n in NET.hubs.index:
            c = [float(NET.hubs.at[n, "lon"]), float(NET.hubs.at[n, "lat"])]
        elif n in NET.branches.index:
            c = [float(NET.branches.at[n, "lon"]), float(NET.branches.at[n, "lat"])]
        else:
            raise HTTPException(422, f"unknown node {n} without coordinates")
        if not idx or idx[-1] != n:
            idx.append(n)
            coords.append(c)
    straight = [[c[1], c[0]] for c in coords]
    if len(coords) < 2:
        return dict(path=straight, road=False)
    orig = [[float(NET.hubs.at[n, "lon"]), float(NET.hubs.at[n, "lat"])] if n in NET.hubs.index else
            [float(NET.branches.at[n, "lon"]), float(NET.branches.at[n, "lat"])] if n in NET.branches.index else None
            for n in idx]
    same = all(o is not None and abs(o[0] - c[0]) < 1e-6 and abs(o[1] - c[1]) < 1e-6 for o, c in zip(orig, coords))
    f = GEOM_DIR / (hashlib.sha1(json.dumps(idx if same else [idx, coords]).encode()).hexdigest()[:16] + ".json")
    if f.exists():
        return json.loads(f.read_text())
    if not ORS_KEY:
        return dict(path=straight, road=False)
    with _geo_lock:                               # stay under 40 requests/minute
        wait = 1.6 - (time.time() - _last_geo[0])
        if wait > 0:
            time.sleep(wait)
        _last_geo[0] = time.time()
        try:
            r = requests.post("https://api.heigit.org/openrouteservice/v2/directions/driving-car/geojson",
                              json={"coordinates": coords, "instructions": False, "radiuses": [-1] * len(coords)},
                              headers={"Authorization": ORS_KEY}, timeout=30)
            r.raise_for_status()
            line = r.json()["features"][0]["geometry"]["coordinates"]
            step = max(1, len(line) // 600)       # thin long lines for the browser
            path = [[round(p[1], 5), round(p[0], 5)] for p in line[::step]] + [[round(line[-1][1], 5), round(line[-1][0], 5)]]
            out = dict(path=path, road=True)
            f.write_text(json.dumps(out))
            return out
        except Exception:
            return dict(path=straight, road=False)


@app.get("/api/export/{key}")
def export(key: str):
    hit = _runs.get(key)
    if hit is None:
        raise HTTPException(404, "Run not found; run the scenario first.")
    r, net = hit
    p = write_excel(r, net, ROOT / "results" / f"showcase_{r.controls.run_id}_{key}.xlsx")
    return FileResponse(p, filename=p.name)


app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
