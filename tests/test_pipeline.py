import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from synth import make_synthetic  # noqa: E402
from analytics.predict import score_latest  # noqa: E402
from analytics.train import InsufficientData, train_from_frames  # noqa: E402


def test_train_and_score():
    snaps, weather, caps = make_synthetic()
    bundle, ntr, nte = train_from_frames(snaps, weather, caps, min_snapshots=300)
    m = bundle["metrics"]
    print({k: m[k] for k in ("mae_model", "mae_naive", "mae_improvement_pct")})
    assert ntr > 0 and nte > 0
    assert m["mae_model"] < m["mae_naive"], "model should beat the naive baseline"

    recent = snaps[snaps.snapshot_ts > snaps.snapshot_ts.max() - __import__("pandas").Timedelta(hours=3)]
    out = score_latest(bundle, recent, weather, caps)
    assert len(out) > 0
    assert out["p_empty"].between(0, 1).all() and out["p_full"].between(0, 1).all()
    assert (out["target_ts"] - out["predicted_at"]).dt.total_seconds().eq(1800).all()


def test_insufficient_data_is_reported():
    snaps, weather, caps = make_synthetic(days=1)
    try:
        train_from_frames(snaps, weather, caps, min_snapshots=5000)
    except InsufficientData:
        return
    raise AssertionError("expected InsufficientData")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
