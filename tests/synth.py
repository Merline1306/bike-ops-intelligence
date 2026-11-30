"""SIMULATED data used ONLY to unit-test the code path. Never used for results."""
import numpy as np
import pandas as pd


def make_synthetic(n_stations=30, days=4, seed=1):
    rng = np.random.default_rng(seed)
    ts = pd.date_range("2026-03-02 05:00", periods=days * 288, freq="5min", tz="UTC")
    local_h = ts.tz_convert("America/New_York").hour + ts.tz_convert("America/New_York").minute / 60
    rows, caps = [], {}
    for i in range(n_stations):
        sid = f"st{i}"
        cap = int(rng.integers(20, 45))
        caps[sid] = cap
        phase = rng.uniform(0, 24)
        walk = np.cumsum(rng.normal(0, 0.012, len(ts)))
        walk -= np.linspace(walk[0], walk[-1], len(ts))        # keep it mean-reverting
        occ = np.clip(0.5 + 0.4 * np.sin(2 * np.pi * (local_h - phase) / 24) + walk, 0, 1)
        bikes = np.round(occ * cap).astype(int)
        for t, b in zip(ts, bikes):
            rows.append((t, sid, int(b), int(cap - b)))
    snaps = pd.DataFrame(rows, columns=["snapshot_ts", "station_id", "bikes_available", "docks_available"])
    # simulate missed runs (GitHub cron gaps)
    snaps = snaps[rng.random(len(snaps)) > 0.01]
    weather = pd.DataFrame({
        "snapshot_ts": ts,
        "temperature_c": 12 + 6 * np.sin(2 * np.pi * (local_h - 9) / 24),
        "precipitation_mm": (rng.random(len(ts)) > 0.95) * rng.random(len(ts)) * 2,
        "wind_speed_kmh": rng.uniform(2, 20, len(ts)),
    })
    return snaps, weather, pd.Series(caps)
