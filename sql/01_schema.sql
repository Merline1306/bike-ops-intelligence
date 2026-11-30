-- Bike Ops Intelligence: core schema (PostgreSQL / Supabase)
-- Run once. Safe to re-run (IF NOT EXISTS).

CREATE TABLE IF NOT EXISTS dim_station (
    station_id   TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    lat          DOUBLE PRECISION NOT NULL,
    lon          DOUBLE PRECISION NOT NULL,
    capacity     INTEGER,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per station per snapshot. The composite key prevents duplicates
-- when a scheduled run is retried.
CREATE TABLE IF NOT EXISTS fact_snapshots (
    snapshot_ts      TIMESTAMPTZ NOT NULL,   -- rounded to the 5-minute bucket
    station_id       TEXT NOT NULL REFERENCES dim_station(station_id),
    bikes_available  INTEGER NOT NULL,
    ebikes_available INTEGER,
    docks_available  INTEGER NOT NULL,
    is_renting       BOOLEAN,
    is_returning     BOOLEAN,
    last_reported    TIMESTAMPTZ,            -- station's own report time (staleness check)
    PRIMARY KEY (snapshot_ts, station_id)
);

CREATE INDEX IF NOT EXISTS idx_snap_station_ts
    ON fact_snapshots (station_id, snapshot_ts DESC);

-- City-wide weather per snapshot bucket (one coordinate for the whole system).
CREATE TABLE IF NOT EXISTS fact_weather (
    snapshot_ts      TIMESTAMPTZ PRIMARY KEY,
    temperature_c    DOUBLE PRECISION,
    precipitation_mm DOUBLE PRECISION,
    wind_speed_kmh   DOUBLE PRECISION,
    weather_code     INTEGER
);

-- Pipeline observability: every run is recorded. Good "monitoring" talking point.
CREATE TABLE IF NOT EXISTS ingestion_log (
    run_id          BIGSERIAL PRIMARY KEY,
    run_ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    snapshot_ts     TIMESTAMPTZ,
    status          TEXT NOT NULL,           -- 'success' | 'partial' | 'failed'
    stations_loaded INTEGER,
    weather_loaded  BOOLEAN,
    duration_ms     INTEGER,
    error_message   TEXT
);
