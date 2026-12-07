-- Analytics layer. All views are built ONLY from live-collected snapshots.
-- Local time = America/New_York (the system's operating timezone).
-- Run after 01_schema.sql. Safe to re-run.

-- 1) Latest state of every station (served by the PK on snapshot_ts)
CREATE OR REPLACE VIEW v_latest_snapshot AS
SELECT s.station_id, d.name, d.lat, d.lon, d.capacity,
       s.snapshot_ts, s.bikes_available, s.ebikes_available, s.docks_available,
       s.is_renting, s.is_returning, s.last_reported,
       CASE WHEN s.last_reported > TIMESTAMPTZ '2020-01-01'
            THEN ROUND(EXTRACT(EPOCH FROM (s.snapshot_ts - s.last_reported)) / 60)::int END AS report_age_min,
       CASE WHEN COALESCE(d.capacity, 0) > 0
            THEN s.bikes_available::float / d.capacity END AS occupancy,
       COALESCE(s.is_renting AND s.is_returning AND (s.bikes_available + s.docks_available) > 0, false)
            AS in_service
FROM fact_snapshots s
JOIN dim_station d USING (station_id)
WHERE s.snapshot_ts = (SELECT MAX(snapshot_ts) FROM fact_snapshots);

-- 2) Inferred demand: change in bikes between consecutive snapshots (LAG window).
--    Drops = departures, rises = arrivals. |change| >= 8 in 5 min is treated as a
--    truck rebalancing event and excluded from organic demand.
CREATE OR REPLACE VIEW v_station_flow AS
WITH d AS (
    SELECT snapshot_ts, station_id, bikes_available,
           bikes_available - LAG(bikes_available) OVER w AS delta,
           snapshot_ts - LAG(snapshot_ts) OVER w        AS gap
    FROM fact_snapshots
    WHERE is_renting AND is_returning AND bikes_available + docks_available > 0   -- in-service only
    WINDOW w AS (PARTITION BY station_id ORDER BY snapshot_ts)
)
SELECT snapshot_ts, station_id, bikes_available, delta,
       (ABS(delta) >= 8)                                         AS is_rebalance_event,
       CASE WHEN ABS(delta) < 8 THEN GREATEST(-delta, 0) ELSE 0 END AS departures,
       CASE WHEN ABS(delta) < 8 THEN GREATEST(delta, 0)  ELSE 0 END AS arrivals
FROM d
WHERE delta IS NOT NULL AND gap <= INTERVAL '10 minutes';

-- 3) System-level time series (one row per snapshot)
CREATE OR REPLACE VIEW v_system_timeseries AS
SELECT s.snapshot_ts,
       SUM(s.bikes_available)::int                  AS total_bikes,
       COUNT(*)::int                                AS stations,
       COUNT(*) FILTER (WHERE s.bikes_available = 0 AND s.docks_available > 0 AND s.is_renting)::int AS stations_empty,
       COUNT(*) FILTER (WHERE s.docks_available = 0 AND s.bikes_available > 0 AND s.is_returning)::int AS stations_full,
       w.temperature_c, w.precipitation_mm
FROM fact_snapshots s
LEFT JOIN fact_weather w USING (snapshot_ts)
GROUP BY s.snapshot_ts, w.temperature_c, w.precipitation_mm;

-- 4) Demand curve: avg bikes taken per 5 min, by ISO weekday and local hour
CREATE OR REPLACE VIEW v_hourly_demand AS
WITH sys AS (
    SELECT snapshot_ts, SUM(departures) AS dep, SUM(arrivals) AS arr
    FROM v_station_flow GROUP BY snapshot_ts
), loc AS (
    SELECT dep, arr,
           EXTRACT(ISODOW FROM snapshot_ts AT TIME ZONE 'America/New_York')::int AS isodow,
           EXTRACT(HOUR   FROM snapshot_ts AT TIME ZONE 'America/New_York')::int AS hr
    FROM sys
)
SELECT isodow, hr,
       AVG(dep)::float AS avg_departures_5min,
       AVG(arr)::float AS avg_arrivals_5min,
       COUNT(*)::int   AS n_intervals
FROM loc GROUP BY isodow, hr;

-- 5) Station KPIs, trailing 7 days
CREATE OR REPLACE VIEW v_station_kpis AS
WITH snap AS (
    SELECT station_id,
           AVG(CASE WHEN is_renting AND is_returning AND bikes_available + docks_available > 0
                    THEN (bikes_available = 0)::int END)::float AS empty_pct,
           AVG(CASE WHEN is_renting AND is_returning AND bikes_available + docks_available > 0
                    THEN (docks_available = 0)::int END)::float AS full_pct,
           AVG(bikes_available)::float            AS avg_bikes,
           STDDEV(bikes_available)::float         AS bike_volatility,
           COUNT(*)::int                          AS n_snapshots,
           COUNT(*) FILTER (WHERE is_renting AND is_returning AND bikes_available + docks_available > 0)::int AS n_in_service
    FROM fact_snapshots
    WHERE snapshot_ts > now() - INTERVAL '7 days'
    GROUP BY station_id
), flow AS (
    SELECT station_id,
           SUM(departures)::float AS departures,
           SUM(arrivals)::float   AS arrivals,
           SUM(is_rebalance_event::int)::int AS rebalance_events,
           COUNT(*)::int          AS n_intervals
    FROM v_station_flow
    WHERE snapshot_ts > now() - INTERVAL '7 days'
    GROUP BY station_id
)
SELECT d.station_id, d.name, d.lat, d.lon, d.capacity,
       snap.empty_pct, snap.full_pct, snap.avg_bikes, snap.bike_volatility, snap.n_snapshots,
       flow.departures, flow.arrivals,
       (flow.arrivals - flow.departures)                           AS net_flow,
       ((flow.departures + flow.arrivals) / NULLIF(flow.n_intervals, 0) * 288)::float AS turnover_per_day,
       flow.rebalance_events,
       snap.n_in_service
FROM dim_station d
JOIN snap USING (station_id)
LEFT JOIN flow USING (station_id);

-- 6) Weather impact. Demand is expressed as an index vs the normal demand for that
--    same hour and day-type, so rain is not confused with time-of-day effects.
CREATE OR REPLACE VIEW v_weather_impact AS
WITH sys AS (
    SELECT snapshot_ts, SUM(departures) AS dep FROM v_station_flow GROUP BY snapshot_ts
), loc AS (
    SELECT snapshot_ts, dep,
           EXTRACT(HOUR FROM snapshot_ts AT TIME ZONE 'America/New_York')::int AS hr,
           CASE WHEN EXTRACT(ISODOW FROM snapshot_ts AT TIME ZONE 'America/New_York') >= 6
                THEN 'Weekend' ELSE 'Weekday' END AS day_type
    FROM sys
), base AS (
    SELECT hr, day_type, AVG(dep) AS base_dep FROM loc GROUP BY hr, day_type
)
SELECT CASE WHEN w.precipitation_mm = 0 THEN '1 Dry'
            WHEN w.precipitation_mm < 1 THEN '2 Light rain'
            ELSE '3 Heavy rain' END AS rain_band,
       CASE WHEN w.temperature_c < 5  THEN '1 Cold (<5C)'
            WHEN w.temperature_c < 15 THEN '2 Cool (5-15C)'
            WHEN w.temperature_c < 25 THEN '3 Mild (15-25C)'
            ELSE '4 Hot (25C+)' END AS temp_band,
       AVG(loc.dep / NULLIF(base.base_dep, 0))::float AS demand_index,
       COUNT(*)::int AS n_intervals
FROM loc
JOIN base USING (hr, day_type)
JOIN fact_weather w USING (snapshot_ts)
GROUP BY 1, 2;

-- 7) Anomaly detection on the latest snapshot
CREATE OR REPLACE VIEW v_station_anomalies AS
WITH w AS (
    SELECT station_id, MIN(bikes_available) AS mn, MAX(bikes_available) AS mx, COUNT(*) AS n
    FROM fact_snapshots
    WHERE snapshot_ts > (SELECT MAX(snapshot_ts) FROM fact_snapshots) - INTERVAL '6 hours'
    GROUP BY station_id
), x AS (
    SELECT l.station_id, l.name, l.lat, l.lon, l.bikes_available, l.docks_available, l.report_age_min,
           CASE
             WHEN l.report_age_min IS NULL OR l.report_age_min > 30 THEN 'STALE_FEED'
             WHEN NOT l.is_renting OR NOT l.is_returning THEN 'DISABLED'
             WHEN w.n >= 60 AND w.mx = w.mn
                  AND EXTRACT(HOUR FROM (now() AT TIME ZONE 'America/New_York')) BETWEEN 7 AND 22
                  THEN 'NO_MOVEMENT_6H'
           END AS anomaly_type
    FROM v_latest_snapshot l
    LEFT JOIN w USING (station_id)
)
SELECT * FROM x WHERE anomaly_type IS NOT NULL;

-- 8) Pipeline health
CREATE OR REPLACE VIEW v_ingestion_health AS
SELECT date_trunc('hour', run_ts) AS hour,
       COUNT(*)::int AS runs,
       COUNT(*) FILTER (WHERE status = 'success')::int AS ok,
       COUNT(*) FILTER (WHERE status = 'partial')::int AS partial,
       COUNT(*) FILTER (WHERE status = 'failed')::int  AS failed,
       AVG(duration_ms)::float AS avg_duration_ms
FROM ingestion_log GROUP BY 1;

CREATE OR REPLACE VIEW v_snapshot_completeness AS
SELECT (snapshot_ts AT TIME ZONE 'America/New_York')::date AS day,
       COUNT(DISTINCT snapshot_ts)::int AS snapshots,
       ROUND(COUNT(DISTINCT snapshot_ts) * 100.0 / 288, 1)::float AS completeness_pct,
       COUNT(*)::int AS rows_loaded
FROM fact_snapshots GROUP BY 1;

CREATE OR REPLACE VIEW v_snapshot_gaps AS
WITH t AS (SELECT DISTINCT snapshot_ts FROM fact_snapshots),
     g AS (SELECT snapshot_ts, LAG(snapshot_ts) OVER (ORDER BY snapshot_ts) AS prev FROM t)
SELECT prev AS gap_start, snapshot_ts AS gap_end,
       ROUND(EXTRACT(EPOCH FROM (snapshot_ts - prev)) / 60)::int AS gap_minutes
FROM g WHERE snapshot_ts - prev > INTERVAL '10 minutes';
