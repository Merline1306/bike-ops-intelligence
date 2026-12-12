"""Refresh the precomputed dashboard tables at most once per hour.
Runs after every ingestion but exits immediately unless the data is older than ~55 minutes.
    python analytics/refresh_aggregates.py [--force]"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from analytics.db import get_conn  # noqa: E402

VIEWS = ["mv_station_kpis", "mv_hourly_demand", "mv_weather_impact", "mv_surges_hourly"]


def main(force=False):
    conn = get_conn()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT now() - refreshed_at FROM agg_meta WHERE id = 1")
            row = cur.fetchone()
            if row and not force and row[0].total_seconds() < 55 * 60:
                print("Aggregates are fresh; skipping.")
                return
            for v in VIEWS:
                cur.execute(f"REFRESH MATERIALIZED VIEW {v}")
            cur.execute("""INSERT INTO agg_meta (id, refreshed_at) VALUES (1, now())
                           ON CONFLICT (id) DO UPDATE SET refreshed_at = now()""")
            print("Refreshed:", ", ".join(VIEWS))
    finally:
        conn.close()


if __name__ == "__main__":
    main(force="--force" in sys.argv)
