"""Score every station 30 minutes ahead and write to fact_predictions.
Runs right after each ingestion. Exits quietly if no model has been trained yet."""
import io
import os
import sys

import joblib
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from analytics import features as F  # noqa: E402


def score_latest(bundle, snaps, weather, caps):
    g = F.make_grid(snaps, weather, caps)
    df = F.add_features(g, bundle["profile"])
    last_ts = g.index.get_level_values(1).max()
    cur = df.xs(last_ts, level=1).dropna(subset=["bikes_available", "docks_available"])
    X = cur[bundle["features"]]
    pred = np.clip(cur["bikes_available"] + bundle["reg"].predict(X), 0, cur["capacity"])
    out = pd.DataFrame({
        "station_id": cur.index,
        "current_bikes": cur["bikes_available"].round().astype(int).to_numpy(),
        "pred_bikes": pred.to_numpy(),
        "p_empty": bundle["clf_empty"].predict_proba(X)[:, 1],
        "p_full": bundle["clf_full"].predict_proba(X)[:, 1],
    })
    out["predicted_at"] = last_ts
    out["target_ts"] = last_ts + pd.Timedelta(minutes=F.HORIZON_MIN)
    return out


def main():
    from psycopg2.extras import execute_values
    from analytics.db import get_conn, read_df

    reg = read_df("SELECT version, artifact FROM model_registry ORDER BY created_at DESC LIMIT 1")
    if reg.empty:
        print("No trained model yet; skipping prediction.")
        return
    bundle = joblib.load(io.BytesIO(bytes(reg["artifact"].iloc[0])))

    where = "snapshot_ts > (SELECT MAX(snapshot_ts) FROM fact_snapshots) - INTERVAL '3 hours'"
    snaps = read_df(f"SELECT snapshot_ts, station_id, bikes_available, docks_available FROM fact_snapshots WHERE is_renting AND is_returning AND bikes_available + docks_available > 0 AND {where}")
    weather = read_df(f"SELECT snapshot_ts, temperature_c, precipitation_mm, wind_speed_kmh FROM fact_weather WHERE {where}")
    caps = read_df("SELECT station_id, capacity FROM dim_station").set_index("station_id")["capacity"]
    if snaps.empty:
        print("No snapshots; skipping.")
        return

    out = score_latest(bundle, snaps, weather, caps)
    rows = [(r.predicted_at.to_pydatetime(), r.station_id, F.HORIZON_MIN, r.target_ts.to_pydatetime(),
             int(r.current_bikes), float(r.pred_bikes), float(r.p_empty), float(r.p_full), bundle["version"])
            for r in out.itertuples()]
    conn = get_conn()
    try:
        with conn, conn.cursor() as cur:
            execute_values(cur, """INSERT INTO fact_predictions
                (predicted_at, station_id, horizon_min, target_ts, current_bikes, pred_bikes, p_empty, p_full, model_version)
                VALUES %s ON CONFLICT DO NOTHING""", rows)
    finally:
        conn.close()
    print(f"Wrote {len(rows)} predictions (model {bundle['version']})")


if __name__ == "__main__":
    main()
