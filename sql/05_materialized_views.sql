-- Precomputed dashboard aggregates (a few hundred rows in total).
-- The heavy window-function views are calculated here once per hour,
-- so the dashboard reads small tables and loads in seconds.
-- Run AFTER 02 and 03. If one statement times out, run the statements one at a time.

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_station_kpis   AS SELECT * FROM v_station_kpis;
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_hourly_demand  AS SELECT * FROM v_hourly_demand;
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_weather_impact AS SELECT * FROM v_weather_impact;
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_surges_hourly  AS
SELECT EXTRACT(HOUR FROM snapshot_ts AT TIME ZONE 'America/New_York')::int AS hour,
       COUNT(*) FILTER (WHERE is_rebalance_event)::int AS events
FROM v_station_flow
WHERE snapshot_ts > now() - INTERVAL '7 days'
GROUP BY 1;

CREATE TABLE IF NOT EXISTS agg_meta (id INTEGER PRIMARY KEY, refreshed_at TIMESTAMPTZ NOT NULL);
INSERT INTO agg_meta (id, refreshed_at) VALUES (1, now())
ON CONFLICT (id) DO UPDATE SET refreshed_at = now();

-- Rebalancing priority now reads popularity from the precomputed table
CREATE OR REPLACE VIEW v_rebalance_priority AS
WITH latest_pred AS (
    SELECT * FROM fact_predictions
    WHERE predicted_at = (SELECT MAX(predicted_at) FROM fact_predictions)
), pop AS (
    SELECT station_id, PERCENT_RANK() OVER (ORDER BY turnover_per_day) AS popularity
    FROM mv_station_kpis
)
SELECT p.station_id, d.name, d.lat, d.lon, COALESCE(d.capacity, 0) AS capacity,
       p.predicted_at, p.target_ts, p.current_bikes, p.pred_bikes, p.p_empty, p.p_full,
       GREATEST(p.p_empty, p.p_full) AS risk_prob,
       CASE WHEN p.p_empty >= p.p_full THEN 'STOCKOUT' ELSE 'OVERFLOW' END AS risk_type,
       COALESCE(pop.popularity, 0) AS popularity,
       ROUND((GREATEST(p.p_empty, p.p_full) * (0.5 + 0.5 * COALESCE(pop.popularity, 0)) * 100)::numeric, 1)::float
           AS priority_score,
       CASE WHEN p.p_empty >= p.p_full THEN 'ADD BIKES' ELSE 'REMOVE BIKES' END AS action,
       GREATEST(0, ROUND(CASE WHEN p.p_empty >= p.p_full
                              THEN 0.5 * COALESCE(d.capacity, 0) - p.pred_bikes
                              ELSE p.pred_bikes - 0.5 * COALESCE(d.capacity, 0) END))::int AS units_to_move
FROM latest_pred p
JOIN dim_station d USING (station_id)
LEFT JOIN pop USING (station_id);
