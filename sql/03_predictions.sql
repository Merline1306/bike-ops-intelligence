-- Model registry, live predictions, live accuracy tracking and the rebalancing engine.
-- Run after 02_analytics_views.sql. Safe to re-run.

CREATE TABLE IF NOT EXISTS model_registry (
    version     TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    n_train     INTEGER,
    n_test      INTEGER,
    metrics     JSONB,
    artifact    BYTEA NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_predictions (
    predicted_at  TIMESTAMPTZ NOT NULL,
    station_id    TEXT NOT NULL REFERENCES dim_station(station_id),
    horizon_min   INTEGER NOT NULL,
    target_ts     TIMESTAMPTZ NOT NULL,
    current_bikes INTEGER NOT NULL,      -- also serves as the naive "no change" baseline
    pred_bikes    DOUBLE PRECISION,
    p_empty       DOUBLE PRECISION,
    p_full        DOUBLE PRECISION,
    model_version TEXT,
    PRIMARY KEY (predicted_at, station_id, horizon_min)
);
CREATE INDEX IF NOT EXISTS idx_pred_target ON fact_predictions (target_ts);

-- Live model scorecard: every prediction is compared with what actually happened
CREATE OR REPLACE VIEW v_forecast_accuracy AS
SELECT p.predicted_at, p.target_ts, p.station_id, p.current_bikes, p.pred_bikes,
       s.bikes_available AS actual_bikes,
       ABS(p.pred_bikes - s.bikes_available)    AS abs_err_model,
       ABS(p.current_bikes - s.bikes_available) AS abs_err_naive,
       p.p_empty, (s.bikes_available <= 1)::int AS actual_empty,
       p.p_full,  (s.docks_available <= 1)::int AS actual_full,
       p.model_version
FROM fact_predictions p
JOIN fact_snapshots s ON s.station_id = p.station_id AND s.snapshot_ts = p.target_ts;

-- Rebalancing engine: risk x station popularity -> ranked work orders
CREATE OR REPLACE VIEW v_rebalance_priority AS
WITH latest_pred AS (
    SELECT * FROM fact_predictions
    WHERE predicted_at = (SELECT MAX(predicted_at) FROM fact_predictions)
), pop AS (
    SELECT station_id, PERCENT_RANK() OVER (ORDER BY turnover_per_day) AS popularity
    FROM v_station_kpis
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
