-- ONE-TIME EMERGENCY CLEANUP for the free 500 MB database. Run the steps in order.

-- STEP 0 (optional, 10 seconds): save these numbers for your README before deleting anything
SELECT COUNT(*) AS total_rows, COUNT(DISTINCT snapshot_ts) AS snapshots,
       MIN(snapshot_ts) AS first_snapshot, MAX(snapshot_ts) AS last_snapshot
FROM fact_snapshots;

-- STEP 1: frees ~147 MB immediately. The live scorecard refills within about 24 hours.
TRUNCATE fact_predictions;

-- STEP 2: drops a duplicate index; frees disk and speeds up inserts
DROP INDEX IF EXISTS idx_snap_station_ts;

-- STEP 3: check the size again (should be far below 500 MB)
SELECT pg_size_pretty(pg_database_size(current_database())) AS database_size;

-- STEP 4: keep the latest 9 days of snapshots (the hourly job now does this automatically)
DELETE FROM fact_snapshots WHERE snapshot_ts < now() - INTERVAL '9 days';
