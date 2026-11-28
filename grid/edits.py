"""Network point edits for what-if testing: add test branches, move/change branches and hubs, remove branches.

Edits arrive as a plain dict (from the UI or a script):

    {"branches": [{"id": "TEST_01", "new": true, "lat": 51.2, "lon": 7.1, "avg_load_week_syn": 3.0,
                   "truck_access": true, "service_lead_extension_allowed": false,
                   "delivery_days": ["Tue", "Wed", "Thu", "Fri", "Sat"], "template": "A_1001"},
                  {"id": "A_1002", "lat": 53.9, "avg_load_week_syn": 6.0}],
     "hubs": [{"id": "HUB_01", "lat": 50.9, "lon": 6.7, "transfer_minutes": 30}],
     "removed": ["A_1005"]}

A new branch copies its appointment-day shares, urgency mix and EDC ready time from `template` (default: the
nearest data-pack branch). Only the changed points get new matrix rows/columns: openrouteservice when a key is
available, otherwise a straight-line estimate calibrated on the existing matrix.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

from .config import DAY_IDX, WEEKDAYS
from .data import Network
from .matrix import ORS_URL, Matrix, _coords, _haversine_km

MAX_NEW = 25
LAT_RANGE, LON_RANGE = (45.0, 58.0), (2.0, 18.0)
ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,24}$")
BRANCH_FIELDS = ("lat", "lon", "avg_load_week_syn", "truck_access", "service_lead_extension_allowed", "delivery_days")


class EditError(ValueError):
    """Invalid edit request (shown to the user)."""


def _num(x, name: str, lo: float, hi: float) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise EditError(f"{name} must be a number") from None
    if not (lo <= v <= hi) or math.isnan(v):
        raise EditError(f"{name} must be between {lo:g} and {hi:g} (got {v:g})")
    return v


def _days(x, allowed: list[int], name: str) -> list[int]:
    items = x.split(",") if isinstance(x, str) else list(x)
    try:
        days = sorted({DAY_IDX[str(d).strip()[:3].title()] for d in items if str(d).strip()})
    except KeyError:
        raise EditError(f"{name}: unknown weekday in {items}") from None
    if not days:
        raise EditError(f"{name}: at least one delivery day is required")
    if not set(days) <= set(allowed):
        raise EditError(f"{name}: delivery days must lie within the R004 calendar "
                        f"({','.join(WEEKDAYS[d] for d in allowed)})")
    return days


def normalise(edits: dict | None) -> dict:
    """Canonical, sorted form (used for hashing and caching). Drops empty edits."""
    edits = edits or {}
    br = sorted((dict(e) for e in edits.get("branches", []) if e.get("id")), key=lambda e: str(e["id"]))
    hb = sorted((dict(e) for e in edits.get("hubs", []) if e.get("id")), key=lambda e: str(e["id"]))
    rm = sorted({str(x) for x in edits.get("removed", [])})
    return {k: v for k, v in (("branches", br), ("hubs", hb), ("removed", rm)) if v}


def edits_key(edits: dict | None) -> str:
    e = normalise(edits)
    return hashlib.sha1(json.dumps(e, sort_keys=True, default=str).encode()).hexdigest()[:12] if e else ""


def apply_edits(net: Network, edits: dict | None) -> Network:
    """Return a new Network with the edits applied (the input is not modified)."""
    e = normalise(edits)
    if not e:
        return net
    b, h, lead = net.branches.copy(), net.hubs.copy(), net.lead_shares.copy()
    allowed = net.rules.get("delivery_days", [1, 2, 3, 4, 5])
    log: list[dict] = []
    known = set(b.index) | set(h.index)

    for bid in e.get("removed", []):
        if bid not in b.index:
            raise EditError(f"Cannot remove {bid}: not a branch of the data pack")
        b = b.drop(index=bid)
        log.append(dict(point=bid, type="BRANCH", change="removed", detail="removed from the network"))

    new = [x for x in e.get("branches", []) if x.get("new")]
    if len(new) > MAX_NEW:
        raise EditError(f"At most {MAX_NEW} test branches can be added")
    for x in e.get("branches", []):
        bid = str(x["id"]).strip()
        if x.get("new"):
            if not ID_RE.match(bid) or bid.upper() == "BREAK":
                raise EditError(f"Branch id '{bid}': use 1-24 letters, digits, '_' or '-'")
            if bid in known:
                raise EditError(f"Branch id '{bid}' already exists")
            known.add(bid)
            lat = _num(x.get("lat"), f"{bid} latitude", *LAT_RANGE)
            lon = _num(x.get("lon"), f"{bid} longitude", *LON_RANGE)
            tpl = str(x.get("template") or "")
            if tpl not in net.branches.index:
                tpl = min(net.branches.index, key=lambda i: _haversine_km(
                    (lat, lon), (net.branches.at[i, "lat"], net.branches.at[i, "lon"])))
            row = net.branches.loc[tpl].copy()
            row["lat"], row["lon"] = lat, lon
            row["avg_load_week_syn"] = _num(x.get("avg_load_week_syn", row.avg_load_week_syn), f"{bid} weekly volume", 0.01, 100)
            row["truck_access"] = bool(x.get("truck_access", row.truck_access))
            row["service_lead_extension_allowed"] = bool(x.get("service_lead_extension_allowed", row.service_lead_extension_allowed))
            days = _days(x.get("delivery_days", row.delivery_days and [WEEKDAYS[d] for d in row.delivery_days]), allowed, bid)
            row["delivery_days"] = days
            row["baseline_delivery_days"] = ",".join(WEEKDAYS[d] for d in days)
            b.loc[bid] = row
            lead.loc[bid] = net.lead_shares.loc[tpl]
            log.append(dict(point=bid, type="BRANCH", change="added",
                            detail=f"({lat:.5f}, {lon:.5f}), {row.avg_load_week_syn:.3f} u/week, "
                                   f"{'truck' if row.truck_access else 'van only'}, days {row.baseline_delivery_days}, "
                                   f"profile copied from {tpl}"))
            continue
        if bid not in b.index:
            raise EditError(f"Cannot edit {bid}: not a branch of the network")
        changes = []
        for f in BRANCH_FIELDS:
            if f not in x or x[f] is None:
                continue
            old = b.at[bid, f]
            if f == "lat":
                v = _num(x[f], f"{bid} latitude", *LAT_RANGE)
            elif f == "lon":
                v = _num(x[f], f"{bid} longitude", *LON_RANGE)
            elif f == "avg_load_week_syn":
                v = _num(x[f], f"{bid} weekly volume", 0.0, 100)
            elif f == "delivery_days":
                v = _days(x[f], allowed, bid)
                if v == list(old):
                    continue
                b.at[bid, "delivery_days"] = v
                b.at[bid, "baseline_delivery_days"] = ",".join(WEEKDAYS[d] for d in v)
                changes.append(f"days {','.join(WEEKDAYS[d] for d in old)} -> {','.join(WEEKDAYS[d] for d in v)}")
                continue
            else:
                v = bool(x[f])
            if (isinstance(v, float) and abs(v - float(old)) < 1e-9) or v == old:
                continue
            b.at[bid, f] = v
            changes.append(f"{f} {old if not isinstance(old, float) else round(old, 5)} -> {v if not isinstance(v, float) else round(v, 5)}")
        if changes:
            log.append(dict(point=bid, type="BRANCH", change="edited", detail="; ".join(changes)))

    for x in e.get("hubs", []):
        hid = str(x["id"])
        if hid not in h.index:
            raise EditError(f"Cannot edit hub {hid}: unknown hub")
        changes = []
        for f, lo, hi in (("lat", *LAT_RANGE), ("lon", *LON_RANGE), ("transfer_minutes", 0, 600)):
            if f not in x or x[f] is None:
                continue
            v = _num(x[f], f"{hid} {f}", lo, hi)
            v = int(round(v)) if f == "transfer_minutes" else v
            if abs(float(v) - float(h.at[hid, f])) < 1e-9:
                continue
            changes.append(f"{f} {h.at[hid, f]} -> {v}")
            h.at[hid, f] = v
        if changes:
            log.append(dict(point=hid, type="EDC" if hid == net.edc_id else "HUB", change="edited", detail="; ".join(changes)))

    if not log:
        return net
    return replace(net, branches=b, hubs=h, lead_shares=lead, edits=log)


# ---------------------------------------------------------------------------------------------
# Matrix for an edited network
# ---------------------------------------------------------------------------------------------
def _calibration(M: Matrix, base: Network) -> tuple[float, float]:
    """(road km per straight-line km, seconds per metre) from the existing matrix."""
    c = np.radians(np.array(_coords(base)))
    lat, lon = c[:, 0], c[:, 1]
    dlat, dlon = lat[:, None] - lat[None, :], lon[:, None] - lon[None, :]
    a = np.sin(dlat / 2) ** 2 + np.cos(lat)[:, None] * np.cos(lat)[None, :] * np.sin(dlon / 2) ** 2
    hav = 12742e3 * np.arcsin(np.sqrt(a))
    ok = hav > 2000
    return float(np.median(M.dist_m[ok] / hav[ok])), float(np.median(M.dur_s[ok] / np.maximum(M.dist_m[ok], 1)))


def _ors_rows_cols(coords, changed: list[int], api_key: str, dist, dur) -> None:
    import requests

    n = len(coords)
    locs = [[lon, lat] for lat, lon in coords]
    step = max(1, 3400 // n)
    reqs = []
    for i in range(0, len(changed), step):
        part = changed[i:i + step]
        reqs.append((part, list(range(n))))      # rows: changed -> all
        reqs.append((list(range(n)), part))      # cols: all -> changed
    for k, (src, dst) in enumerate(reqs):
        if k:
            time.sleep(1.6)                       # stay under 40 requests/minute
        body = {"locations": locs, "sources": src, "destinations": dst, "metrics": ["distance", "duration"], "units": "m"}
        for attempt in range(3):
            r = requests.post(ORS_URL, json=body, headers={"Authorization": api_key}, timeout=60)
            if r.status_code == 200:
                break
            time.sleep(3 * (attempt + 1))
        r.raise_for_status()
        js = r.json()
        d = np.array(js["distances"], dtype=float)
        t = np.array(js["durations"], dtype=float)
        good = ~(np.isnan(d) | np.isnan(t))
        sub_d, sub_t = dist[np.ix_(src, dst)], dur[np.ix_(src, dst)]
        sub_d[good], sub_t[good] = d[good], t[good]
        dist[np.ix_(src, dst)], dur[np.ix_(src, dst)] = sub_d, sub_t


def edited_matrix(M: Matrix, base: Network, net: Network, api_key: str | None = None,
                  cache_dir: str | Path | None = None) -> Matrix:
    """Matrix over `net`'s nodes: unchanged pairs come from `M`, pairs touching a new or moved point are re-measured."""
    if net is base:
        return M
    ids, coords = net.node_ids(), _coords(net)
    base_xy = dict(zip(base.node_ids(), _coords(base)))
    changed = [i for i, (n, c) in enumerate(zip(ids, coords))
               if n not in M.index or n not in base_xy or abs(base_xy[n][0] - c[0]) > 1e-7 or abs(base_xy[n][1] - c[1]) > 1e-7]
    keep = [i for i in range(len(ids)) if i not in set(changed)]
    if not changed:                               # only attributes or removals: sub-matrix of M
        sel = [M.index[n] for n in ids]
        return Matrix(ids, M.dist_m[np.ix_(sel, sel)], M.dur_s[np.ix_(sel, sel)], M.provider, M.note)

    key = hashlib.sha1(json.dumps([M.provider, M.note, ids, coords]).encode()).hexdigest()[:12]
    f = Path(cache_dir) / f"matrix_edit_{key}.npz" if cache_dir else None
    if f is not None and f.exists():
        z = np.load(f, allow_pickle=True)
        return Matrix(list(z["ids"]), z["dist"], z["dur"], str(z["provider"]), str(z["note"]))

    n = len(ids)
    road, spm = _calibration(M, base)
    dist, dur = np.zeros((n, n)), np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i != j and (i in changed or j in changed):
                dist[i, j] = _haversine_km(coords[i], coords[j]) * 1000 * road
                dur[i, j] = dist[i, j] * spm
    sel = [M.index[ids[i]] for i in keep]
    dist[np.ix_(keep, keep)] = M.dist_m[np.ix_(sel, sel)]
    dur[np.ix_(keep, keep)] = M.dur_s[np.ix_(sel, sel)]
    names = ", ".join(ids[i] for i in changed[:6]) + (" …" if len(changed) > 6 else "")
    how = f"straight line x {road:.2f} calibrated on the matrix"
    if api_key and M.provider == "ors":
        try:
            _ors_rows_cols(coords, changed, api_key, dist, dur)
            how = "openrouteservice"
        except Exception as e:  # network down, quota, unroutable ...
            how += f" (openrouteservice failed: {str(e)[:80]})"
    np.fill_diagonal(dist, 0)
    np.fill_diagonal(dur, 0)
    out = Matrix(ids, dist, dur, M.provider, f"{M.note}; edited network: {len(changed)} changed point(s) [{names}] via {how}")
    if f is not None:
        np.savez(f, ids=np.array(ids), dist=dist, dur=dur, provider=out.provider, note=out.note)
    return out
