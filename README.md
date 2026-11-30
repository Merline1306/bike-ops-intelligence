# Live Bike-Share Operations Intelligence

A near-real-time analytics platform for a bike-share operator. It ingests live Citi Bike station
telemetry and weather every 5 minutes, forecasts stock-outs and overflows 30 minutes ahead, and turns
those forecasts into a ranked rebalancing work list on a live dashboard.

**Real-time data only.** No static datasets. Demand is inferred from changes between consecutive live
snapshots, and the model is evaluated live against what actually happens.

```mermaid
flowchart LR
  A[Citi Bike GBFS API] --> C[Python ingestion<br/>every 5 min]
  B[Open-Meteo API] --> C
  C --> D[(PostgreSQL / Supabase<br/>star schema)]
  D --> E[SQL analytics layer<br/>CTEs + window functions]
  D --> F[Daily model training<br/>HistGradientBoosting]
  F --> G[(Model registry)]
  G --> H[Live scoring<br/>30-min forecasts]
  H --> D
  E --> I[Streamlit live dashboard]
  D --> I
```

## What it does
| Layer | Highlights |
|---|---|
| Ingestion | Retry/backoff, idempotent 5-min buckets, run log, partial-failure tolerance |
| Data model | `dim_station`, `fact_snapshots`, `fact_weather`, `fact_predictions`, `ingestion_log`, `model_registry` |
| SQL analytics | Inferred demand (LAG), rebalance-event detection, weather-adjusted demand index, anomaly detection, pipeline health |
| ML | 30-min regressor + stock-out / overflow classifiers, chronological hold-out with embargo, naive baseline |
| Live evaluation | Every prediction is scored against reality (`v_forecast_accuracy`), including a calibration curve |
| Decision layer | Priority = risk x popularity, recommended action and number of bikes to move |
| Dashboard | 5 tabs: Live Ops Center, Demand Intelligence, Forecast & Model, Network Health, Insights |

## Setup
1. Create a free Supabase project. In the SQL editor run, in order: `sql/01_schema.sql`, `sql/02_analytics_views.sql`, `sql/03_predictions.sql`.
2. Push this repo to GitHub. Add secret `DATABASE_URL` (Supabase pooler URI). Optional variable `BBOX`.
3. Run the **ingest-and-predict** workflow once manually, then let the 5-minute schedule take over.
4. After ~2 days of data run **retrain-model** (daily thereafter). Forecasts then appear automatically.
5. Dashboard locally: `pip install -r requirements.txt`, set `DATABASE_URL`, `streamlit run dashboard/app.py`.
   Deploy free on Streamlit Community Cloud with `DATABASE_URL` as a secret.
6. Tests: `pip install -r requirements-pipeline.txt -r requirements-dev.txt && pytest tests/`

## Key results
_Fill in from your own data once collected (Forecast & Model tab):_
- Rows collected: __ across __ stations over __ days
- MAE vs naive baseline: __ vs __ bikes (__% reduction)
- New stock-outs flagged 30 min early: __% recall at __% precision

## Method notes and limitations
- Demand is a **net-flow estimate** from snapshot differences; simultaneous arrivals and departures within 5 minutes cancel out.
- |change| >= 8 bikes in one interval is treated as truck rebalancing and excluded from organic demand (heuristic).
- Weather is a single system-wide coordinate.
- Scheduled GitHub Actions runs can be delayed, so gaps are expected. They are measured and shown on the Network Health tab.
- "Real-time" here means 5-minute telemetry with a 60-second dashboard refresh.
