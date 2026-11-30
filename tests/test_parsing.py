import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ingestion"))
from ingest import bucket_ts, parse_bbox, parse_stations, parse_status  # noqa: E402

INFO = {"data": {"stations": [
    {"station_id": "a", "name": "W 42 St", "lat": 40.75, "lon": -73.99, "capacity": 30},
    {"station_id": "b", "name": "Far away", "lat": 40.90, "lon": -73.80, "capacity": 20},
    {"station_id": "c", "name": "No coords", "lat": None, "lon": None},
]}}
STATUS = {"data": {"stations": [
    {"station_id": "a", "num_bikes_available": 5, "num_ebikes_available": 2,
     "num_docks_available": 25, "is_renting": 1, "is_returning": 1,
     "last_reported": 1700000000},
    {"station_id": "b", "num_bikes_available": 1, "num_docks_available": 19},
]}}


def test_bucket_rounds_down():
    t = bucket_ts(datetime(2026, 1, 1, 10, 13, 42, tzinfo=timezone.utc))
    assert (t.minute, t.second) == (10, 0)


def test_bbox_filter_and_null_coords():
    rows = parse_stations(INFO, parse_bbox("40.70,40.78,-74.02,-73.96"))
    assert [r[0] for r in rows] == ["a"]


def test_status_only_for_valid_stations():
    rows = parse_status(STATUS, bucket_ts(), {"a"})
    assert len(rows) == 1 and rows[0][2] == 5 and rows[0][3] == 2


def test_no_bbox_keeps_all_with_coords():
    assert len(parse_stations(INFO, parse_bbox(""))) == 2


if __name__ == "__main__":  # run without pytest: python tests/test_parsing.py
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
