-- Run in the Supabase SQL editor.

-- 1) How full is the free 500 MB database?
SELECT pg_size_pretty(pg_database_size(current_database())) AS database_size;

-- 2) Which tables are the biggest?
SELECT relname AS table_name, pg_size_pretty(pg_total_relation_size(relid)) AS total_size
FROM pg_catalog.pg_statio_user_tables
ORDER BY pg_total_relation_size(relid) DESC;

-- 3) Free space now: forecasts older than 4 days are not needed by the dashboard
DELETE FROM fact_predictions WHERE predicted_at < now() - INTERVAL '4 days';
