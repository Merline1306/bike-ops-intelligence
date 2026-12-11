"""Train the 30-minute-ahead models and store them in the DB model registry.

    python analytics/train.py [--days 14] [--min-snapshots 576]

Models: (1) regressor for the change in bikes, (2) classifier for P(stock-out),
(3) classifier for P(overflow). Evaluated on a chronological hold-out (last 20% of
time, with a 30-minute embargo) against a "nothing changes" baseline.
"""
import argparse
import io
import json
import os
import sys
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.metrics import average_precision_score, roc_auc_score

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from analytics import features as F  # noqa: E402


class InsufficientData(RuntimeError):
    pass


def _event_metrics(p, current_flag, y, thr):
    """Of stations NOT currently at risk, how many new events were caught early?"""
    not_now = ~np.asarray(current_flag, dtype=bool)
    y = np.asarray(y) == 1
    new_event = not_now & y
    flagged = (np.asarray(p) >= thr) & not_now
    hit = (flagged & new_event).sum()
    return {"threshold": thr, "new_events": int(new_event.sum()), "flagged": int(flagged.sum()),
            "recall": float(hit / max(new_event.sum(), 1)),
            "precision": float(hit / max(flagged.sum(), 1))}


def _clf_metrics(p, y, current_flag):
    y = np.asarray(y)
    out = {"base_rate": float(y.mean())}
    if len(np.unique(y)) < 2:
        return out
    out["ap_model"] = float(average_precision_score(y, p))
    out["ap_naive"] = float(average_precision_score(y, np.asarray(current_flag, dtype=float)))
    out["auc_model"] = float(roc_auc_score(y, p))
    out["early_warning"] = _event_metrics(p, current_flag, y, 0.3)
    return out


def train_from_frames(snaps, weather, caps, min_snapshots=576, max_train_rows=800_000):
    g = F.make_grid(snaps, weather, caps)
    ts_all = g.index.get_level_values(1)
    # count only timestamps that really have data (a long outage must not count as history)
    uniq = pd.DatetimeIndex(pd.to_datetime(snaps["snapshot_ts"], utc=True).unique()).sort_values()
    if len(uniq) < min_snapshots:
        raise InsufficientData(f"{len(uniq)} snapshots collected, need >= {min_snapshots} "
                               f"(~{min_snapshots * 5 / 60 / 24:.1f} days). Keep the pipeline running.")

    cut = uniq[int(len(uniq) * 0.8)]
    embargo = cut - pd.Timedelta(minutes=F.HORIZON_MIN)
    profile = F.build_profile(g[ts_all < embargo])        # train-period only: no leakage
    df = F.add_targets(F.add_features(g, profile))
    df = df.dropna(subset=["bikes_available", "docks_available", "lag12", "y_bikes", "y_docks"])
    ts = df.index.get_level_values(1)
    train, test = df[ts < embargo], df[ts >= cut]
    if len(train) > max_train_rows:
        train = train.sample(max_train_rows, random_state=7)
    if len(test) == 0 or len(train) == 0:
        raise InsufficientData("train/test split is empty")

    Xtr, Xte = train[list(F.FEATURES)], test[list(F.FEATURES)]
    reg = HistGradientBoostingRegressor(loss="absolute_error", max_iter=250, learning_rate=0.06,
                                        max_depth=8, random_state=7).fit(Xtr, train["y_delta"])
    clf_e = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.07, max_depth=6,
                                           random_state=7).fit(Xtr, train["y_empty"])
    clf_f = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.07, max_depth=6,
                                           random_state=7).fit(Xtr, train["y_full"])

    pred = np.clip(test["bikes_available"] + reg.predict(Xte), 0, test["capacity"])
    mae_model = float((test["y_bikes"] - pred).abs().mean())
    mae_naive = float((test["y_bikes"] - test["bikes_available"]).abs().mean())
    metrics = {
        "horizon_min": F.HORIZON_MIN,
        "mae_model": mae_model, "mae_naive": mae_naive,
        "mae_improvement_pct": float((1 - mae_model / mae_naive) * 100) if mae_naive else None,
        "empty": _clf_metrics(clf_e.predict_proba(Xte)[:, 1], test["y_empty"],
                              test["bikes_available"] <= F.EMPTY_AT_OR_BELOW),
        "full": _clf_metrics(clf_f.predict_proba(Xte)[:, 1], test["y_full"],
                             test["docks_available"] <= F.FULL_AT_OR_BELOW),
        "n_stations": int(df.index.get_level_values(0).nunique()),
        "train_from": str(ts.min()), "test_from": str(cut), "test_to": str(ts.max()),
    }
    version = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    bundle = {"version": version, "reg": reg, "clf_empty": clf_e, "clf_full": clf_f,
              "profile": profile, "features": list(F.FEATURES), "metrics": metrics}
    return bundle, len(train), len(test)


def load_training_data(days):
    from analytics.db import read_df
    snaps = read_df("""SELECT snapshot_ts, station_id, bikes_available, docks_available
                       FROM fact_snapshots WHERE snapshot_ts > now() - make_interval(days => %s)
                       AND is_renting AND is_returning AND bikes_available + docks_available > 0""", (days,))
    weather = read_df("""SELECT snapshot_ts, temperature_c, precipitation_mm, wind_speed_kmh
                         FROM fact_weather WHERE snapshot_ts > now() - make_interval(days => %s)""", (days,))
    caps = read_df("SELECT station_id, capacity FROM dim_station").set_index("station_id")["capacity"]
    return snaps, weather, caps


def save_bundle(bundle, n_train, n_test):
    import psycopg2
    from analytics.db import get_conn
    buf = io.BytesIO()
    joblib.dump(bundle, buf, compress=3)
    conn = get_conn()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO model_registry (version, n_train, n_test, metrics, artifact)
                           VALUES (%s,%s,%s,%s,%s)""",
                        (bundle["version"], n_train, n_test, json.dumps(bundle["metrics"]),
                         psycopg2.Binary(buf.getvalue())))
            cur.execute("""DELETE FROM model_registry WHERE version NOT IN
                           (SELECT version FROM model_registry ORDER BY created_at DESC LIMIT 10)""")
            # retention: the live scorecard only needs recent predictions
            cur.execute("DELETE FROM fact_predictions WHERE predicted_at < now() - INTERVAL '4 days'")
    finally:
        conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--min-snapshots", type=int, default=576)
    a = ap.parse_args()
    snaps, weather, caps = load_training_data(a.days)
    try:
        bundle, ntr, nte = train_from_frames(snaps, weather, caps, a.min_snapshots)
    except InsufficientData as exc:
        print(f"Not training yet: {exc}")
        sys.exit(0)
    save_bundle(bundle, ntr, nte)
    print(json.dumps(bundle["metrics"], indent=2))
