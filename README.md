# Live Bike-Share Operations Intelligence

**Live dashboard:** https://bike-ops-intelligence-vsgf75demm6tbxuecfboye.streamlit.app
*(free tier: if the app is asleep, click "wake up" and give it about 30 seconds)*

A near-real-time analytics system for a bike-share operator. It collects live Citi Bike station
data and weather every 5 minutes, forecasts which stations will run out of bikes or docks in the
next 30 minutes, and turns those forecasts into a ranked list of rebalancing actions on a live
dashboard.

**The business problem.** An empty station means a lost ride; a full station means a rider cannot
return a bike. Operators have a limited number of trucks, so they need to know *where to send them
first*.

> **Live data only.** No static datasets were used. Everything is collected live, and the forecasting
> model is scored continuously against what actually happens.

![Live Ops Center](docs/live_ops.png)

## Contents
[Results](#results) · [Findings](#findings) · [Architecture](#architecture) · [How it works](#how-it-works) ·
[Engineering challenges](#engineering-challenges-and-fixes) · [Limitations](#limitations) ·
[Run it yourself](#run-it-yourself) · [Repository layout](#repository-layout) · [Data sources](#data-sources-and-attribution)

## Results
*Measured on data collected from Nov 30 to Dec 13, 2026 (continuous collection from Dec 5). Figures below are as of Dec 13, 2026.*

| Measure | Result |
|---|---|
| Rows collected (all-time) | 1.09 million rows, 461 stations, 5-minute resolution |
| Pipeline reliability | 97.6% of runs successful (last 48 hours) |
| Forecast error, held-out test (30 min ahead) | **1.81 bikes** vs 1.84 for a "nothing changes" baseline (**1.4% lower**) |
| Forecast error, live (last 24 h, 129,100 predictions) | 1.88 vs 1.90 (0.9% lower) |
| New stock-outs flagged 30 min early | 24% caught, 31% of flags correct |
| Probability calibration | Close to the diagonal: a "60% risk" flag occurs roughly 60% of the time (slightly overconfident above 80%) |

### How the model result changes over time
The model is retrained daily. The improvement over the baseline varied between retrains:

| Retrain | Evaluation window (approx.) | Held-out MAE: model vs naive | Reduction | Live 24 h: model vs naive |
|---|---|---|---|---|
| Dec 9 | mostly weekdays | 1.82 vs 1.99 | 8.6% | 2.10 vs 2.23 (5.9%) |
| Dec 10 | mostly weekdays | 2.17 vs 2.40 | 9.7% | 2.09 vs 2.28 (about 8%) |
| Dec 12 | Fri-Sat | 2.09 vs 2.18 | 4.2% | 1.88 vs 1.90 (about 1%) |
| Dec 13 | Sat-Sun | 1.81 vs 1.84 | 1.4% | 1.88 vs 1.90 (0.9%) |

**Reading this honestly.** At a 30-minute horizon, "nothing changes" is a hard baseline, because most
stations barely move in half an hour. The larger gains appeared when the evaluation window contained
weekday rush hours (the model was clearly better than the baseline around 8-9 AM and 5-6 PM). Weekend-heavy
windows showed near-parity. That pattern is an observation across four retrains, not a formally tested
result. A rolling multi-day backtest is the next step (see [Future work](#future-work)).

## Findings
These come from the Insights and Demand pages (7-day window, stations with enough in-service data).
- **Demand has two weekday peaks:** a morning peak around 8-9 AM and a larger evening peak around **5 PM**
  (about 3,600 bikes taken per hour across the network, estimated from net flow). Weekends peak around midday.
- **The busiest stations move about 300 bikes per day**, concentrated around Penn Station, Chelsea and
  Union Square (for example W 31 St & 7 Ave, W 21 St & 6 Ave, 6 Ave & W 33 St).
- **Chronic stock-outs:** E 56 St & Madison Ave (empty 30% of the time), W 51 St & Rockefeller Plaza (28%) and
  E 59 St & Lexington Ave (27%) run empty most often, which makes them candidates for a higher baseline stock.
- **Large surges (8+ bikes in 5 minutes) peak at 8-9 AM and 5 PM**, matching commuter rush hours. They include
  truck moves but are dominated by commuter bursts at big hubs, so I treat them as "large surges", not as a truck log.
- **Weather:** the system computes a weather-adjusted demand index, but there were too few rainy hours
  to establish a rain effect, so I make no claim about it.

![Forecast and model page](docs/forecast.png)

## Architecture

```mermaid
flowchart LR
  T[External timer<br/>every 5 min] --> A[GitHub Actions]
  A --> C[Python ingestion]
  G[Citi Bike GBFS API] --> C
  W[Open-Meteo API] --> C
  C --> D[(PostgreSQL / Supabase)]
  D --> E[SQL analytics layer<br/>CTEs, window functions]
  E --> M[(Hourly precomputed<br/>materialized views)]
  D --> F[Daily model training]
  F --> R[(Model registry)]
  R --> P[Live 30-min forecasts]
  P --> D
  M --> S[Streamlit dashboard]
  D --> S
```

## How it works

**1. Ingestion.** A Python job pulls station status, station information and current weather, then writes
one snapshot per station every 5 minutes. It retries with backoff, buckets timestamps to 5 minutes so a retried
run cannot create duplicates, logs every run, and keeps the station data even if the weather call fails.
Scheduling uses an external timer that triggers a GitHub Actions workflow, because GitHub's own cron is
often delayed.

**2. Data model (PostgreSQL).** `dim_station`, `fact_snapshots`, `fact_weather`, `fact_predictions`,
`ingestion_log` and `model_registry`.

**3. SQL analytics layer.** Window functions (`LAG`) infer demand from the change in bikes between consecutive snapshots.
Views cover availability, empty/full time, hourly demand by weekday, weather-adjusted demand, station anomalies
(stale feed, disabled, no movement) and pipeline health. Heavy aggregations are precomputed hourly into
materialized views so the dashboard loads quickly.

**4. Forecasting.** Three gradient-boosting models (scikit-learn `HistGradientBoosting`):
a regressor for the change in bikes over 30 minutes, and two classifiers for the probability of a stock-out
(1 bike or fewer) and an overflow (1 free dock or fewer). Features: lagged bike counts (5-60 min), short-term
change and rolling mean/std, hour of day (sine/cosine), weekday, weekend flag, the station's typical occupancy at that
hour (fit on training data only), and temperature, precipitation and wind. Training uses a sample of up to 800,000 rows.
Evaluation is chronological (train on the earlier 80% of time, test on the latest 20%, with a 30-minute embargo to prevent
leakage) and compared with a "nothing changes" baseline.

**5. Live scorecard.** Every forecast is stored and later joined to the actual outcome 30 minutes on,
so the dashboard shows real-world accuracy, error by hour, and a calibration curve.

**6. Decision layer.** For each station, priority = risk x (0.5 + 0.5 x popularity), where popularity is the
station's rank by daily bike turnover. The recommended action is *add bikes* or *remove bikes*, and the number to move
brings the station toward half capacity. Work orders that move fewer than 3 bikes are hidden.

**7. Dashboard (Streamlit).** Five pages: Live Ops Center (risk map, KPIs, work orders, anomalies), Demand Intelligence,
Forecast & Model, Network Health and Insights. Each page runs only its own queries.

![Demand page](docs/demand.png)

## Engineering challenges and fixes
- **Offline stations were counted as both empty and full.** Stations reporting 0 bikes and 0 docks inflated the KPIs,
  demand figures and model training data. I now exclude out-of-service stations everywhere.
- **A data outage fooled the training-size check.** A multi-day collection gap made the script think it had enough
  history and train on a few hours. The check now counts only timestamps that contain real observations.
- **The dashboard timed out when deployed.** It ran about 25 queries (several scanning about 1M rows) on every load, which
  exceeded the cloud's 60-second limit. Fix: load only the selected page, precompute heavy views hourly, and set a connection timeout.
- **The free database nearly filled up.** Tables had grown to about 430 MB against a 500 MB limit. I added automatic retention
  (9 days of snapshots, 2 days of forecasts), dropped a redundant index, and the database now sits at about 250 MB.
- **Tiny-sample artifacts.** Early insights showed stations "100% empty" because they had been in service only a few times.
  Station-level statistics now require a minimum number of in-service observations.

## Limitations
- **Demand is a net-flow estimate** from snapshot differences. Arrivals and departures within the same 5 minutes cancel out,
  so true trip counts are higher.
- **"Large surges" are a heuristic.** A change of 8+ bikes in 5 minutes mixes truck rebalancing with commuter bursts.
- **Structural imbalance** is computed over a window that is not a whole number of days, so it leans toward the time of day
  at the window's edges. Treat it as indicative.
- **Weather** comes from one coordinate for the whole system, and there was too little rain to measure its effect.
- **Short history.** About two weeks of data, no seasonality or holidays. The model may behave differently in other months.
- **Modest, variable forecast gain** over a strong baseline (1.4%-9.7% across retrains), strongest at weekday rush hours.
- **The "no movement in 6 hours" anomaly can false-alarm** overnight or at quiet stations.
- **Coverage** is a bounding box over Lower and Midtown Manhattan (about 460 stations), not the whole network.
- **Free-tier constraints:** the app sleeps without visitors, the database is capped at 500 MB, and the external timer's
  GitHub token expires and must be renewed.

## Future work
- Rolling-origin backtest across many days so one weekend window cannot skew the headline number
- Weekday vs weekend evaluation reported separately
- Longer horizons (60 minutes) and per-station models for the busiest stations
- Weather *forecasts* as features, and holiday flags
- Alerting (email or chat) when the pipeline goes stale

## Run it yourself
1. **Database.** Create a free Supabase project. In the SQL editor run, in order: `sql/01_schema.sql`, `sql/02_analytics_views.sql`,
   `sql/03_predictions.sql`, `sql/05_materialized_views.sql`.
2. **Python.** Use **Python 3.12**. Create a virtual environment, then
   `pip install -r requirements.txt -r requirements-pipeline.txt`.
3. **Connection.** Set `DATABASE_URL` to your Supabase **pooler** connection string (never commit it).
4. **Collect data.** `python ingestion/ingest.py` once to test.
5. **Automate.** Push to GitHub, add `DATABASE_URL` as a repository secret, and trigger `.github/workflows/ingest.yml`
   every 5 minutes with an external timer (workflow dispatch). `train.yml` retrains daily.
6. **Train** after about 2 days of data: `python analytics/train.py`.
7. **Dashboard.** `streamlit run dashboard/app.py` (put `DATABASE_URL` in `.streamlit/secrets.toml`, which is git-ignored),
   or deploy free on Streamlit Community Cloud with `DATABASE_URL` as a secret.
8. **Tests.** `python tests/test_parsing.py` and `python tests/test_pipeline.py`. The pipeline test uses *simulated* data
   only to check that the code runs; it is never used for results.

## Repository layout
```
bike-ops-intelligence/
├── ingestion/        ingest.py: live API pulls into PostgreSQL
├── analytics/        features, training, live scoring, hourly refresh + retention
├── sql/              schema, analytics views, predictions, maintenance, materialized views
├── dashboard/        app.py: Streamlit dashboard
├── tests/            parsing tests and a pipeline test on simulated data
├── .github/workflows ingest.yml (collect, score, refresh) and train.yml (daily retrain)
├── docs/             screenshots
└── requirements*.txt
```

## Tech stack
Python (pandas, NumPy, scikit-learn, psycopg2), PostgreSQL (Supabase), SQL (CTEs, window functions, materialized views),
GitHub Actions, Streamlit, Plotly, pydeck.

## Data sources and attribution
- **Citi Bike** station status and information (GBFS feed), used under Citi Bike's data license terms.
- **Weather data by [Open-Meteo.com](https://open-meteo.com/)** (temperature, precipitation, wind).
- Map tiles: © OpenStreetMap contributors © CARTO.

## Author
**Merline** · GitHub: [Merline1306](https://github.com/Merline1306) · LinkedIn: [add your profile link]
