"""
Near-real-time ingestion: Citi Bike GBFS + Open-Meteo -> PostgreSQL.

Run:  python ingestion/ingest.py
Env:  DATABASE_URL (required). BBOX optional, see .env.example.
"""
import logging
import os
import sys
import time
from datetime import datetime, timezone

import requests

STATUS_URL = "https://gbfs.citibikenyc.com/gbfs/en/station_status.json"
INFO_URL = "https://gbfs.citibikenyc.com/gbfs/en/station_information.json"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"

# Bounding box keeps row volume inside Supabase's free tier (500 MB).
# Default: Lower/Midtown Manhattan. Set BBOX="" to ingest every station.
DEFAULT_BBOX = "40.70,40.78,-74.02,-73.96"  # lat_min,lat_max,lon_min,lon_max
WEATHER_LAT, WEATHER_LON = 40.73, -73.99

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("ingest")


# ---------- helpers (pure functions, unit-tested) ----------
def get_json(url, params=None, retries=3, timeout=15):
    """GET with exponential backoff. Raises after the final failure."""
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            log.warning("Request failed (%s/%s) %s: %s", attempt, retries, url, exc)
            if attempt == retries:
                raise
            time.sleep(2 ** attempt)


def bucket_ts(now=None, minutes=5):
    """Round down to the 5-minute bucket so retries never create duplicates."""
    now = now or datetime.now(timezone.utc)
    return now.replace(minute=now.minute - now.minute % minutes, second=0, microsecond=0)


def parse_bbox(value):
    if not value:
        return None
    lat_min, lat_max, lon_min, lon_max = (float(x) for x in value.split(","))
    return lat_min, lat_max, lon_min, lon_max


def in_bbox(lat, lon, bbox):
    if bbox is None:
        return True
    lat_min, lat_max, lon_min, lon_max = bbox
    return lat_min <= lat <= lat_max and lon_min <= lon <= lon_max


def ts_or_none(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc) if epoch else None


def parse_stations(info_payload, bbox):
    rows = []
    for s in info_payload["data"]["stations"]:
        if s.get("lat") is None or s.get("lon") is None:
            continue
        if not in_bbox(s["lat"], s["lon"], bbox):
            continue
        rows.append((s["station_id"], s["name"], s["lat"], s["lon"], s.get("capacity")))
    return rows


def parse_status(status_payload, snapshot_ts, valid_ids):
    rows = []
    for s in status_payload["data"]["stations"]:
        sid = s["station_id"]
        if sid not in valid_ids:
            continue
        rows.append((
            snapshot_ts, sid,
            s.get("num_bikes_available", 0),
            s.get("num_ebikes_available"),
            s.get("num_docks_available", 0),
            bool(s.get("is_renting", 1)),
            bool(s.get("is_returning", 1)),
            ts_or_none(s.get("last_reported")),
        ))
    return rows


def fetch_weather(snapshot_ts):
    data = get_json(WEATHER_URL, params={
        "latitude": WEATHER_LAT,
        "longitude": WEATHER_LON,
        "current": "temperature_2m,precipitation,wind_speed_10m,weather_code",
    })["current"]
    return (snapshot_ts, data["temperature_2m"], data["precipitation"],
            data["wind_speed_10m"], data["weather_code"])


# ---------- main ----------
def run():
    import psycopg2  # imported here so parsing helpers are testable without a DB driver
    from psycopg2.extras import execute_values

    started = time.time()
    snapshot_ts = bucket_ts()
    bbox = parse_bbox(os.getenv("BBOX", DEFAULT_BBOX))
    status, stations_loaded, weather_ok, error = "success", 0, False, None

    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        with conn, conn.cursor() as cur:
            # 1) station dimension (upsert so renamed/new stations stay current)
            stations = parse_stations(get_json(INFO_URL), bbox)
            execute_values(cur, """
                INSERT INTO dim_station (station_id, name, lat, lon, capacity)
                VALUES %s
                ON CONFLICT (station_id) DO UPDATE SET
                    name = EXCLUDED.name, lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                    capacity = EXCLUDED.capacity, updated_at = now()
            """, stations)
            valid_ids = {r[0] for r in stations}

            # 2) station status snapshot
            snaps = parse_status(get_json(STATUS_URL), snapshot_ts, valid_ids)
            execute_values(cur, """
                INSERT INTO fact_snapshots
                    (snapshot_ts, station_id, bikes_available, ebikes_available,
                     docks_available, is_renting, is_returning, last_reported)
                VALUES %s ON CONFLICT DO NOTHING
            """, snaps)
            stations_loaded = len(snaps)

            # 3) weather (a failure here must not lose the station data)
            try:
                cur.execute("SAVEPOINT w")
                cur.execute("""
                    INSERT INTO fact_weather VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT DO NOTHING
                """, fetch_weather(snapshot_ts))
                weather_ok = True
            except Exception as exc:  # noqa: BLE001
                cur.execute("ROLLBACK TO SAVEPOINT w")
                status, error = "partial", f"weather: {exc}"
                log.warning("Weather failed, continuing: %s", exc)

        log.info("Loaded %s stations @ %s (weather=%s)", stations_loaded, snapshot_ts, weather_ok)
    except Exception as exc:  # noqa: BLE001
        status, error = "failed", str(exc)[:500]
        log.exception("Ingestion failed")
    finally:
        try:
            with conn, conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO ingestion_log
                        (snapshot_ts, status, stations_loaded, weather_loaded,
                         duration_ms, error_message)
                    VALUES (%s,%s,%s,%s,%s,%s)
                """, (snapshot_ts, status, stations_loaded, weather_ok,
                      int((time.time() - started) * 1000), error))
        finally:
            conn.close()

    sys.exit(0 if status != "failed" else 1)


if __name__ == "__main__":
    run()
