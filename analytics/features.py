"""Feature engineering shared by train.py and predict.py.
One implementation for both, so training and live scoring cannot drift apart."""
import numpy as np
import pandas as pd

STEP = "5min"
HORIZON_STEPS = 6                 # 6 x 5 min = 30 minutes ahead
HORIZON_MIN = HORIZON_STEPS * 5
LAGS = (1, 2, 3, 6, 12)           # 5, 10, 15, 30, 60 minutes back
EMPTY_AT_OR_BELOW = 1             # "stock-out": <= 1 bike
FULL_AT_OR_BELOW = 1              # "overflow":  <= 1 free dock
LOCAL_TZ = "America/New_York"

FEATURES = (
    ["bikes_available", "docks_available", "capacity", "occupancy"]
    + [f"lag{l}" for l in LAGS]
    + ["delta1", "delta3", "delta12", "roll_mean12", "roll_std12",
       "hour_sin", "hour_cos", "dow", "is_weekend", "profile_occ",
       "temperature_c", "precipitation_mm", "wind_speed_kmh"]
)


def make_grid(snaps, weather, caps, max_ffill=2):
    """Regular 5-minute grid per station (short gaps forward-filled) + weather + capacity.
    snaps: snapshot_ts, station_id, bikes_available, docks_available
    weather: snapshot_ts, temperature_c, precipitation_mm, wind_speed_kmh (may be empty)
    caps: Series station_id -> capacity"""
    s = snaps.copy()
    s["ts"] = pd.to_datetime(s["snapshot_ts"], utc=True)
    s = s.drop_duplicates(["station_id", "ts"])
    idx_ts = pd.date_range(s["ts"].min(), s["ts"].max(), freq=STEP)
    full = pd.MultiIndex.from_product([s["station_id"].unique(), idx_ts], names=["station_id", "ts"])
    g = s.set_index(["station_id", "ts"])[["bikes_available", "docks_available"]].astype(float).reindex(full)
    g = g.groupby(level=0).ffill(limit=max_ffill)

    cap = pd.to_numeric(pd.Series(caps), errors="coerce").reindex(g.index.get_level_values(0)).to_numpy(dtype=float)
    total = (g["bikes_available"] + g["docks_available"]).to_numpy()
    g["capacity"] = np.where(np.nan_to_num(cap) > 0, cap, total)

    cols = ["temperature_c", "precipitation_mm", "wind_speed_kmh"]
    if weather is not None and len(weather):
        w = weather.copy()
        w["ts"] = pd.to_datetime(w["snapshot_ts"], utc=True)
        w = w.drop_duplicates("ts").set_index("ts").sort_index()[cols].astype(float)
        w = w.reindex(idx_ts).ffill(limit=12)
        for c in cols:
            g[c] = w[c].reindex(g.index.get_level_values(1)).to_numpy()
    else:
        for c in cols:
            g[c] = np.nan
    return g


def _local(g):
    return g.index.get_level_values(1).tz_convert(LOCAL_TZ)


def build_profile(g):
    """Typical occupancy per station and local hour (fit on training data only)."""
    occ = g["bikes_available"] / g["capacity"]
    prof = occ.groupby([g.index.get_level_values(0), _local(g).hour]).mean()
    prof.index.names = ["station_id", "hour"]
    return prof


def add_features(g, profile=None):
    df = g.copy()
    grp = df.groupby(level=0)["bikes_available"]
    for l in LAGS:
        df[f"lag{l}"] = grp.shift(l)
    df["delta1"] = df["bikes_available"] - df["lag1"]
    df["delta3"] = df["bikes_available"] - df["lag3"]
    df["delta12"] = df["bikes_available"] - df["lag12"]
    df["roll_mean12"] = grp.transform(lambda x: x.rolling(12, min_periods=6).mean())
    df["roll_std12"] = grp.transform(lambda x: x.rolling(12, min_periods=6).std())
    df["occupancy"] = df["bikes_available"] / df["capacity"]

    lt = _local(df)
    hour = lt.hour + lt.minute / 60.0
    df["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    df["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    df["dow"] = np.asarray(lt.dayofweek)
    df["is_weekend"] = (np.asarray(lt.dayofweek) >= 5).astype(int)
    if profile is not None:
        keys = pd.MultiIndex.from_arrays([df.index.get_level_values(0), np.asarray(lt.hour)])
        df["profile_occ"] = profile.reindex(keys).to_numpy()
    else:
        df["profile_occ"] = np.nan
    return df


def add_targets(df):
    out = df.copy()
    out["y_bikes"] = out.groupby(level=0)["bikes_available"].shift(-HORIZON_STEPS)
    out["y_docks"] = out.groupby(level=0)["docks_available"].shift(-HORIZON_STEPS)
    out["y_delta"] = out["y_bikes"] - out["bikes_available"]
    out["y_empty"] = (out["y_bikes"] <= EMPTY_AT_OR_BELOW).astype(float).where(out["y_bikes"].notna())
    out["y_full"] = (out["y_docks"] <= FULL_AT_OR_BELOW).astype(float).where(out["y_docks"].notna())
    return out
