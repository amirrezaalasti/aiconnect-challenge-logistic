"""Directed road matrix, built once and cached. Only synthetic node IDs/coordinates leave the machine."""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .data import Network

ORS_URL = "https://api.heigit.org/openrouteservice/v2/matrix/driving-car"
ORS_BLOCK = 59  # 59 x 59 = 3481 routes < 3500 per-request limit


@dataclass
class Matrix:
    ids: list[str]
    dist_m: np.ndarray       # directed road distance (metres)
    dur_s: np.ndarray        # directed driving time for speed factor 1.0 (VAN), seconds
    provider: str
    note: str = ""

    def __post_init__(self):
        self.index = {n: i for i, n in enumerate(self.ids)}

    def scaled(self, factor: float) -> "Matrix":
        """Same network with driving times multiplied by `factor` (cached per factor)."""
        if abs(factor - 1.0) < 1e-9:
            return self
        cache = self.__dict__.setdefault("_scaled", {})
        if factor not in cache:
            cache[factor] = Matrix(self.ids, self.dist_m, self.dur_s * factor, self.provider,
                                   f"{self.note}; driving times x {factor:.2f}")
        return cache[factor]

    def km(self, a: str, b: str) -> float:
        return float(self.dist_m[self.index[a], self.index[b]]) / 1000.0

    def drive_min(self, a: str, b: str, speed_factor: float) -> float:
        return float(self.dur_s[self.index[a], self.index[b]]) / speed_factor / 60.0


def _haversine_km(a, b) -> float:
    (la1, lo1), (la2, lo2) = a, b
    p = math.pi / 180
    h = math.sin((la2 - la1) * p / 2) ** 2 + math.cos(la1 * p) * math.cos(la2 * p) * math.sin((lo2 - lo1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def _coords(net: Network) -> list[tuple[float, float]]:
    out = []
    for n in net.node_ids():
        row = net.hubs.loc[n] if n in net.hubs.index else net.branches.loc[n]
        out.append((float(row.lat), float(row.lon)))
    return out


def _env_key(root: Path) -> str | None:
    if os.environ.get("ORS_API_KEY"):
        return os.environ["ORS_API_KEY"]
    env = root / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.strip().startswith("ORS_API_KEY"):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def haversine_matrix(net: Network, road_factor: float = 1.3, speed_kmh: float = 80.0) -> Matrix:
    c = _coords(net)
    n = len(c)
    d = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i != j:
                d[i, j] = _haversine_km(c[i], c[j]) * road_factor
    return Matrix(net.node_ids(), d * 1000, d / speed_kmh * 3600, "haversine",
                  f"straight line x {road_factor}, {speed_kmh} km/h (offline fallback)")


def ors_matrix(net: Network, api_key: str) -> Matrix:
    import requests

    c = _coords(net)
    locs = [[lon, lat] for lat, lon in c]
    n = len(locs)
    dist = np.full((n, n), np.nan)
    dur = np.full((n, n), np.nan)
    blocks = [list(range(i, min(i + ORS_BLOCK, n))) for i in range(0, n, ORS_BLOCK)]
    for src in blocks:
        for dst in blocks:
            body = {"locations": locs, "sources": src, "destinations": dst, "metrics": ["distance", "duration"],
                    "units": "m"}
            for attempt in range(5):
                r = requests.post(ORS_URL, json=body, headers={"Authorization": api_key}, timeout=60)
                if r.status_code == 200:
                    break
                time.sleep(3 * (attempt + 1))
            r.raise_for_status()
            js = r.json()
            dist[np.ix_(src, dst)] = np.array(js["distances"], dtype=float)
            dur[np.ix_(src, dst)] = np.array(js["durations"], dtype=float)
            time.sleep(1.6)  # stay under 40 requests/minute
    note = "openrouteservice driving-car"
    holes = np.isnan(dist) | np.isnan(dur)
    np.fill_diagonal(holes, False)
    if holes.any():
        fb = haversine_matrix(net)
        dist[holes] = fb.dist_m[holes]
        dur[holes] = fb.dur_s[holes]
        note += f"; {int(holes.sum())} unroutable pairs filled with straight-line estimate"
    np.fill_diagonal(dist, 0)
    np.fill_diagonal(dur, 0)
    return Matrix(net.node_ids(), dist, dur, "ors", note)


def build_matrix(net: Network, provider: str = "auto", cache_dir: str | Path = "cache") -> Matrix:
    root = Path(net.source_path).resolve().parent
    cache_dir = Path(cache_dir)
    if not cache_dir.is_absolute():
        cache_dir = root / cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(json.dumps([net.node_ids(), _coords(net)]).encode()).hexdigest()[:12]
    for prov in (["ors", "haversine"] if provider == "auto" else [provider]):
        f = cache_dir / f"matrix_{prov}_{key}.npz"
        if f.exists():
            z = np.load(f, allow_pickle=True)
            return Matrix(list(z["ids"]), z["dist"], z["dur"], prov, str(z["note"]))
        if prov == "ors":
            api_key = _env_key(root)
            if not api_key:
                continue
            try:
                m = ors_matrix(net, api_key)
            except Exception as e:  # network down, quota, ...
                print(f"[matrix] ORS failed ({e}); falling back")
                continue
        else:
            m = haversine_matrix(net)
        np.savez(f, ids=np.array(m.ids), dist=m.dist_m, dur=m.dur_s, note=m.note)
        return m
    raise RuntimeError("No matrix provider available")
