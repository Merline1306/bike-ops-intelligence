"""Live Bike-Share Operations Intelligence: Streamlit dashboard.
Reads only from the live PostgreSQL database; the Live Ops tab auto-refreshes every 60 s."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import pydeck as pdk
import streamlit as st
from plotly.subplots import make_subplots

from analytics.db import read_df

LOCAL_TZ = "America/New_York"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
BASEMAP = "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json"

st.set_page_config(page_title="Bike Ops Intelligence", page_icon="🚲", layout="wide",
                   initial_sidebar_state="collapsed")
st.markdown("""
<style>
.block-container {padding-top: 1.2rem; max-width: 1500px;}
div[data-testid="stMetric"] {background:#111a2e; border:1px solid #1e2b47; border-radius:10px; padding:12px 16px;}
div[data-testid="stMetricLabel"] p {font-size:0.78rem; letter-spacing:.04em; text-transform:uppercase; color:#94a3b8;}
.pill {display:inline-block; padding:3px 12px; border-radius:999px; font-weight:700; font-size:.8rem;}
.live {background:#052e16; color:#22c55e; border:1px solid #166534;}
.stale {background:#450a0a; color:#ef4444; border:1px solid #991b1b;}
.sub {color:#94a3b8; font-size:.85rem;}
.insight {background:#111a2e; border-left:4px solid #22c55e; padding:12px 16px; border-radius:6px; margin-bottom:10px;}
.insight b.rec {color:#22c55e;}
</style>
""", unsafe_allow_html=True)


# ---------- data access ----------
def _safe(sql):
    try:
        return read_df(sql)
    except Exception as exc:  # noqa: BLE001
        return pd.DataFrame({"__error__": [str(exc)[:300]]})


@st.cache_data(ttl=45, show_spinner=False)
def q_live(sql):
    return _safe(sql)


@st.cache_data(ttl=600, show_spinner=False)
def q_slow(sql):
    return _safe(sql)


def ok(df):
    return df is not None and len(df) > 0 and "__error__" not in df.columns


def style(fig, h=330):
    fig.update_layout(template="plotly_dark", height=h, paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", margin=dict(l=10, r=10, t=40, b=10),
                      legend=dict(orientation="h", y=1.12))
    return fig


# ---------- header ----------
probe = q_live("SELECT MAX(snapshot_ts) AS ts FROM fact_snapshots")
if "__error__" in probe.columns:
    st.error(f"Cannot reach the database: {probe['__error__'].iloc[0]}")
    st.stop()
if probe["ts"].isna().all():
    st.warning("Connected, but no snapshots yet. Run the ingestion workflow first.")
    st.stop()

latest_ts = pd.to_datetime(probe["ts"].iloc[0], utc=True)
age_min = (datetime.now(timezone.utc) - latest_ts.to_pydatetime()).total_seconds() / 60
is_live = age_min <= 15

h1, h2 = st.columns([3, 2])
with h1:
    st.markdown("## 🚲 Bike-Share Operations Intelligence")
    st.markdown('<span class="sub">Citi Bike network · 5-minute telemetry · 30-minute stock-out forecasts · '
                'rebalancing recommendations</span>', unsafe_allow_html=True)
with h2:
    pill = ('<span class="pill live">● LIVE</span>' if is_live
            else '<span class="pill stale">● STALE DATA</span>')
    st.markdown(f"<div style='text-align:right'>{pill}<br><span class='sub'>Last snapshot "
                f"{latest_ts.tz_convert(LOCAL_TZ):%a %H:%M} NYC time · {age_min:.0f} min ago</span></div>",
                unsafe_allow_html=True)

with st.sidebar:
    st.header("Controls")
    map_mode = st.radio("Map colouring", ["30-min risk", "Current state"])
    risk_thr = st.slider("Flag stations at risk above", 0.1, 0.9, 0.4, 0.05)
    top_n = st.slider("Rebalancing list length", 5, 30, 12)

tab1, tab2, tab3, tab4, tab5 = st.tabs(
    ["🛰️ Live Ops Center", "📈 Demand Intelligence", "🧠 Forecast & Model",
     "🩺 Network Health", "💡 Insights"])


# ---------- TAB 1: LIVE OPS ----------
@st.fragment(run_every="60s")
def live_ops():
    latest = q_live("SELECT * FROM v_latest_snapshot")
    prio = q_live("SELECT * FROM v_rebalance_priority ORDER BY priority_score DESC")
    ts = q_live("SELECT * FROM v_system_timeseries WHERE snapshot_ts > now() - interval '6 hours' ORDER BY snapshot_ts")
    anom = q_live("SELECT name, anomaly_type, bikes_available, docks_available, report_age_min "
                  "FROM v_station_anomalies ORDER BY anomaly_type, name")
    if not ok(latest):
        st.info("Waiting for data…")
        return

    latest["in_service"] = (latest["in_service"].fillna(False).astype(bool)
                            if "in_service" in latest else True)
    svc = latest[latest.in_service]          # offline stations must not count as empty AND full
    healthy = ((svc.bikes_available >= 1) & (svc.docks_available >= 1)).mean() * 100 if len(svc) else 0.0
    n_empty = int((svc.bikes_available == 0).sum())
    n_full = int((svc.docks_available == 0).sum())
    at_risk = int((prio.risk_prob >= risk_thr).sum()) if ok(prio) else None
    d_bikes = None
    if ok(ts) and len(ts) > 13:
        d_bikes = int(ts.total_bikes.iloc[-1] - ts.total_bikes.iloc[-13])

    k = st.columns(6)
    k[0].metric("Bikes available", f"{int(latest.bikes_available.sum()):,}",
                None if d_bikes is None else f"{d_bikes:+d} vs 1h ago")
    k[1].metric("Stations healthy", f"{healthy:.1f}%")
    k[2].metric("Empty now", n_empty)
    k[3].metric("Full now", n_full)
    k[4].metric("At risk in 30 min", "n/a" if at_risk is None else at_risk)
    k[5].metric("Active anomalies", len(anom) if ok(anom) else 0)

    left, right = st.columns([3, 2])
    with left:
        m = latest.copy()
        if ok(prio):
            m = m.merge(prio[["station_id", "risk_prob", "risk_type", "pred_bikes", "priority_score"]],
                        on="station_id", how="left")
        else:
            m["risk_prob"], m["risk_type"], m["pred_bikes"], m["priority_score"] = np.nan, None, np.nan, np.nan

        def colour(r):
            if not r.in_service:
                return [71, 85, 105, 70]
            if map_mode == "Current state":
                if r.bikes_available == 0:
                    return [239, 68, 68, 230]
                if r.docks_available == 0:
                    return [59, 130, 246, 230]
                occ = 0.5 if pd.isna(r.occupancy) else min(r.occupancy, 1)
                return [34, 197, 94, int(110 + 110 * occ)]
            rp = 0 if pd.isna(r.risk_prob) else r.risk_prob
            if rp < 0.2:
                return [100, 116, 139, 140]
            a = int(130 + 120 * min(rp, 1))
            return [239, 68, 68, a] if r.risk_type == "STOCKOUT" else [59, 130, 246, a]

        m["color"] = m.apply(colour, axis=1)
        m["radius"] = 25 + m["capacity"].fillna(20) * 2.2
        m["tip"] = (m["name"] + "<br/>Bikes: " + m.bikes_available.astype(str)
                    + " | Docks: " + m.docks_available.astype(str)
                    + "<br/>30-min risk: " + (m.risk_prob.fillna(0) * 100).round(0).astype(int).astype(str) + "%")
        layer = pdk.Layer("ScatterplotLayer", data=m[["lon", "lat", "color", "radius", "tip"]],
                          get_position="[lon, lat]", get_fill_color="color", get_radius="radius",
                          radius_min_pixels=4, radius_max_pixels=22, pickable=True)
        deck = pdk.Deck(layers=[layer], map_style=BASEMAP,
                        initial_view_state=pdk.ViewState(latitude=float(m.lat.mean()), longitude=float(m.lon.mean()),
                                                         zoom=12.2, pitch=30),
                        tooltip={"html": "{tip}", "style": {"backgroundColor": "#111a2e", "color": "#e5e7eb"}})
        st.pydeck_chart(deck, use_container_width=True, height=470)
        st.caption("🔴 running out of bikes · 🔵 running out of docks · circle size = station capacity")
    with right:
        st.markdown("#### Rebalancing work orders")
        if ok(prio):
            t = prio[(prio.risk_prob >= risk_thr) & (prio.units_to_move >= 3)].head(top_n).copy()
            if t.empty:
                st.success("No stations above the risk threshold.")
            else:
                t["Risk %"] = (t.risk_prob * 100).round(0)
                st.dataframe(
                    t[["name", "action", "units_to_move", "current_bikes", "pred_bikes", "Risk %", "priority_score"]]
                    .rename(columns={"name": "Station", "action": "Action", "units_to_move": "Move",
                                     "current_bikes": "Now", "pred_bikes": "In 30m", "priority_score": "Priority"}),
                    hide_index=True, use_container_width=True, height=440,
                    column_config={"Priority": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f"),
                                   "In 30m": st.column_config.NumberColumn(format="%.1f")})
        else:
            st.info("Forecasts appear after the first model is trained (needs ~2 days of data).")

    c1, c2 = st.columns([3, 2])
    with c1:
        if ok(ts):
            fig = make_subplots(specs=[[{"secondary_y": True}]])
            lt = ts.snapshot_ts.dt.tz_convert(LOCAL_TZ)
            fig.add_bar(x=lt, y=ts.stations_empty, name="Empty stations", marker_color="#ef4444", opacity=.6)
            fig.add_bar(x=lt, y=ts.stations_full, name="Full stations", marker_color="#3b82f6", opacity=.6)
            fig.add_scatter(x=lt, y=ts.total_bikes, name="Bikes in docks", line=dict(color="#22c55e", width=3),
                            secondary_y=True)
            fig.update_layout(barmode="stack", title="Last 6 hours: network stress")
            st.plotly_chart(style(fig), use_container_width=True)
    with c2:
        st.markdown("#### Anomalies")
        if ok(anom):
            st.dataframe(anom.rename(columns={"name": "Station", "anomaly_type": "Type", "bikes_available": "Bikes",
                                              "docks_available": "Docks", "report_age_min": "Feed age (min)"}),
                         hide_index=True, use_container_width=True, height=300)
        else:
            st.success("No anomalies detected.")


with tab1:
    live_ops()

# ---------- TAB 2: DEMAND ----------
with tab2:
    st.caption("Demand is inferred from changes in bikes between consecutive live snapshots "
               "(net-flow estimate; truck rebalancing events are filtered out).")
    hd = q_slow("SELECT * FROM v_hourly_demand")
    kp = q_slow("SELECT * FROM v_station_kpis")
    wi = q_slow("SELECT * FROM v_weather_impact")
    rb = q_slow("SELECT EXTRACT(HOUR FROM snapshot_ts AT TIME ZONE 'America/New_York')::int AS hour, "
                "COUNT(*) FILTER (WHERE is_rebalance_event)::int AS events FROM v_station_flow "
                "WHERE snapshot_ts > now() - interval '7 days' GROUP BY 1 ORDER BY 1")
    if ok(kp):
        kp = kp.dropna(subset=["turnover_per_day", "net_flow"])
        if "n_in_service" in kp:
            kp = kp[kp.n_in_service >= 200]   # ~17h in service; avoids tiny-sample artefacts
    a, b = st.columns(2)
    with a:
        if ok(hd):
            pv = (hd.pivot(index="isodow", columns="hr", values="avg_departures_5min") * 12) \
                .reindex(index=range(1, 8), columns=range(24))
            fig = px.imshow(pv.values, x=list(range(24)), y=DAYS, aspect="auto",
                            color_continuous_scale="Turbo", labels=dict(x="Hour (NYC)", color="Bikes/hr"))
            fig.update_layout(title="When do riders take bikes? (bikes taken per hour)")
            st.plotly_chart(style(fig, 360), use_container_width=True)
        else:
            st.info("Demand heatmap needs a few hours of data.")
    with b:
        if ok(wi):
            w2 = (wi.assign(wt=wi.demand_index * wi.n_intervals).groupby("rain_band")
                  .agg(wt=("wt", "sum"), n=("n_intervals", "sum")).reset_index())
            w2["demand_index"] = w2.wt / w2.n
            w2["rain_band"] = w2["rain_band"].str[2:]
            fig = px.bar(w2, x="rain_band", y="demand_index", text=w2.demand_index.round(2),
                         color="rain_band", color_discrete_sequence=["#22c55e", "#f59e0b", "#ef4444"])
            fig.add_hline(y=1, line_dash="dot", line_color="#94a3b8")
            fig.update_layout(title="Weather effect: demand vs normal for the same hour (1.0 = normal)",
                              showlegend=False, xaxis_title=None, yaxis_title="Demand index")
            st.plotly_chart(style(fig, 360), use_container_width=True)
        else:
            st.info("Weather impact needs weather rows joined to snapshots.")
    c, d = st.columns(2)
    with c:
        if ok(kp):
            top = kp.nlargest(12, "turnover_per_day").sort_values("turnover_per_day")
            fig = px.bar(top, x="turnover_per_day", y="name", orientation="h", color="empty_pct",
                         color_continuous_scale="Reds", labels={"turnover_per_day": "Bike moves / day", "name": ""})
            fig.update_layout(title="Busiest stations (colour = % of time empty)")
            st.plotly_chart(style(fig, 400), use_container_width=True)
    with d:
        if ok(kp):
            ex = pd.concat([kp.nsmallest(7, "net_flow"), kp.nlargest(7, "net_flow")]).sort_values("net_flow")
            ex["type"] = np.where(ex.net_flow < 0, "Chronic source (loses bikes)", "Chronic sink (gains bikes)")
            fig = px.bar(ex, x="net_flow", y="name", orientation="h", color="type",
                         color_discrete_map={"Chronic source (loses bikes)": "#ef4444",
                                             "Chronic sink (gains bikes)": "#3b82f6"},
                         labels={"net_flow": "Net bikes (7d)", "name": ""})
            fig.update_layout(title="Structural imbalance: where bikes drain and pile up")
            st.plotly_chart(style(fig, 400), use_container_width=True)
    if ok(rb):
        fig = px.bar(rb, x="hour", y="events", labels={"events": "Detected rebalancing events", "hour": "Hour (NYC)"})
        fig.update_traces(marker_color="#f59e0b")
        fig.update_layout(title="Large bike surges (≥ 8 bikes in 5 min): truck moves plus commuter bursts at big hubs")
        st.plotly_chart(style(fig, 280), use_container_width=True)

# ---------- TAB 3: MODEL ----------
with tab3:
    reg = q_slow("SELECT version, created_at, n_train, n_test, metrics FROM model_registry ORDER BY created_at DESC LIMIT 5")
    if not ok(reg):
        st.info("No model trained yet. It needs roughly 2 days of collected data (python analytics/train.py).")
    else:
        m = reg.metrics.iloc[0]
        st.markdown(f"**Active model `{reg.version.iloc[0]}`** · trained on {int(reg.n_train.iloc[0]):,} rows · "
                    f"hold-out {int(reg.n_test.iloc[0]):,} rows · horizon {m['horizon_min']} min")
        k = st.columns(4)
        k[0].metric("MAE: model (bikes)", f"{m['mae_model']:.2f}")
        k[1].metric("MAE: naive 'no change'", f"{m['mae_naive']:.2f}")
        k[2].metric("Error reduction", f"{m['mae_improvement_pct']:.1f}%")
        ew = m.get("empty", {}).get("early_warning")
        k[3].metric("New stock-outs caught early", "n/a" if not ew else f"{ew['recall'] * 100:.0f}%",
                    None if not ew else f"precision {ew['precision'] * 100:.0f}%")
    st.markdown("### Live scorecard (predictions vs what actually happened, last 24h)")
    W = "target_ts > now() - interval '24 hours'"
    ov = q_slow(f"SELECT COUNT(*)::int n, AVG(abs_err_model)::float mae_model, AVG(abs_err_naive)::float mae_naive "
                f"FROM v_forecast_accuracy WHERE {W}")
    if ok(ov) and ov.n.iloc[0] > 0:
        k = st.columns(4)
        k[0].metric("Scored predictions", f"{int(ov.n.iloc[0]):,}")
        k[1].metric("Live MAE: model", f"{ov.mae_model.iloc[0]:.2f}")
        k[2].metric("Live MAE: naive", f"{ov.mae_naive.iloc[0]:.2f}")
        k[3].metric("Live improvement", f"{(1 - ov.mae_model.iloc[0] / ov.mae_naive.iloc[0]) * 100:.1f}%")
        a, b = st.columns(2)
        hr = q_slow(f"SELECT EXTRACT(HOUR FROM target_ts AT TIME ZONE 'America/New_York')::int AS hour, "
                    f"AVG(abs_err_model)::float AS model, AVG(abs_err_naive)::float AS naive "
                    f"FROM v_forecast_accuracy WHERE {W} GROUP BY 1 ORDER BY 1")
        with a:
            if ok(hr):
                fig = go.Figure()
                fig.add_scatter(x=hr.hour, y=hr.naive, name="Naive", line=dict(color="#94a3b8", dash="dot"))
                fig.add_scatter(x=hr.hour, y=hr.model, name="Model", line=dict(color="#22c55e", width=3))
                fig.update_layout(title="Error by hour of day (bikes)", xaxis_title="Hour (NYC)")
                st.plotly_chart(style(fig), use_container_width=True)
        cal = q_slow(f"SELECT WIDTH_BUCKET(p_empty, 0, 1, 10) AS bin, AVG(p_empty)::float AS predicted, "
                     f"AVG(actual_empty)::float AS observed, COUNT(*)::int AS n FROM v_forecast_accuracy "
                     f"WHERE {W} GROUP BY 1 ORDER BY 1")
        with b:
            if ok(cal):
                fig = go.Figure()
                fig.add_scatter(x=[0, 1], y=[0, 1], name="Perfect", line=dict(color="#94a3b8", dash="dot"))
                fig.add_scatter(x=cal.predicted, y=cal.observed, mode="lines+markers", name="Model",
                                line=dict(color="#22c55e", width=3))
                fig.update_layout(title="Calibration: when we say X% stock-out risk, how often is it?",
                                  xaxis_title="Predicted probability", yaxis_title="Observed frequency")
                st.plotly_chart(style(fig), use_container_width=True)
        samp = q_slow(f"SELECT pred_bikes, actual_bikes FROM v_forecast_accuracy WHERE {W} "
                      f"ORDER BY random() LIMIT 3000")
        if ok(samp):
            fig = px.scatter(samp, x="actual_bikes", y="pred_bikes", opacity=.35,
                             labels={"actual_bikes": "Actual bikes", "pred_bikes": "Predicted bikes"})
            fig.add_scatter(x=[0, samp.actual_bikes.max()], y=[0, samp.actual_bikes.max()], name="Perfect",
                            line=dict(color="#94a3b8", dash="dot"))
            fig.update_layout(title="Predicted vs actual (30 min ahead, random sample)")
            st.plotly_chart(style(fig, 360), use_container_width=True)
    else:
        st.info("The live scorecard fills in once predictions are 30+ minutes old.")

# ---------- TAB 4: HEALTH ----------
with tab4:
    st.caption("Data-engineering view: is the pipeline delivering complete, fresh data?")
    ih = q_slow("SELECT * FROM v_ingestion_health WHERE hour > now() - interval '48 hours' ORDER BY hour")
    sc = q_slow("SELECT * FROM v_snapshot_completeness ORDER BY day")
    gp = q_slow("SELECT gap_start, gap_end, gap_minutes FROM v_snapshot_gaps ORDER BY gap_start DESC LIMIT 15")
    tot = q_slow("SELECT COUNT(*)::bigint rows, COUNT(DISTINCT station_id)::int stations, "
                 "MIN(snapshot_ts) first_ts FROM fact_snapshots")
    if ok(tot):
        k = st.columns(4)
        k[0].metric("Rows collected", f"{int(tot.rows.iloc[0]):,}")
        k[1].metric("Stations tracked", int(tot.stations.iloc[0]))
        hrs = (datetime.now(timezone.utc) - pd.to_datetime(tot.first_ts.iloc[0], utc=True).to_pydatetime()).total_seconds() / 3600
        k[2].metric("History", f"{hrs / 24:.1f} days")
        if ok(ih):
            k[3].metric("Run success (48h)", f"{ih.ok.sum() / max(ih.runs.sum(), 1) * 100:.1f}%")
    a, b = st.columns(2)
    with a:
        if ok(ih):
            fig = go.Figure()
            fig.add_bar(x=ih.hour, y=ih.ok, name="Success", marker_color="#22c55e")
            fig.add_bar(x=ih.hour, y=ih.partial, name="Partial", marker_color="#f59e0b")
            fig.add_bar(x=ih.hour, y=ih.failed, name="Failed", marker_color="#ef4444")
            fig.update_layout(barmode="stack", title="Pipeline runs per hour (12 expected)")
            st.plotly_chart(style(fig, 300), use_container_width=True)
    with b:
        if ok(sc):
            sc["day"] = sc["day"].astype(str)
            fig = px.bar(sc, x="day", y="completeness_pct", labels={"completeness_pct": "% of 288 daily snapshots"})
            fig.update_traces(marker_color="#3b82f6")
            fig.update_xaxes(type="category")
            fig.update_layout(title="Snapshot completeness by day (first/last day are partial)")
            st.plotly_chart(style(fig, 300), use_container_width=True)
    st.markdown("#### Largest recent gaps")
    if ok(gp):
        st.dataframe(gp, hide_index=True, use_container_width=True)
    else:
        st.success("No gaps over 10 minutes.")

# ---------- TAB 5: INSIGHTS ----------
with tab5:
    st.caption("Generated live from the data: findings plus the operational recommendation each one supports.")
    kp5 = q_slow("SELECT * FROM v_station_kpis")
    hd5 = q_slow("SELECT * FROM v_hourly_demand")
    wi5 = q_slow("SELECT * FROM v_weather_impact")
    if ok(kp5):
        kp5 = kp5.dropna(subset=["empty_pct", "net_flow"])
        if "n_in_service" in kp5:
            kp5 = kp5[kp5.n_in_service >= 200]
    items = []
    if ok(kp5):
        t3 = kp5.nlargest(3, "empty_pct")
        items.append(("Chronic stock-outs",
                      "; ".join(f"{r['name']} ({r.empty_pct * 100:.0f}%)" for _, r in t3.iterrows())
                      + " are empty most often over the past 7 days.",
                      "Raise baseline dock stock or schedule a dedicated morning refill for these stations."))
        s = kp5.nsmallest(1, "net_flow").iloc[0]
        items.append(("Structural bike drain",
                      f"{s['name']} loses a net {abs(s.net_flow):,.0f} bikes over the data collected so far (rebalancing events excluded).",
                      "Treat it as a permanent source: pair it with a nearby chronic sink for a fixed rebalancing route."))
    if ok(hd5):
        wk = hd5[hd5.isodow <= 5].groupby("hr").avg_departures_5min.mean().dropna()
        if len(wk) >= 20:          # need (nearly) a full weekday before naming a peak
            peak = int(wk.idxmax())
            items.append(("Weekday demand peak",
                          f"Demand peaks at {peak:02d}:00 NYC time (~{wk.max() * 12:,.0f} bikes taken per hour).",
                          f"Complete rebalancing before {max(peak - 2, 0):02d}:00 so stations are stocked for the peak."))
    if ok(wi5):
        agg = wi5.assign(wt=wi5.demand_index * wi5.n_intervals).groupby("rain_band")[["wt", "n_intervals"]].sum()
        if "1 Dry" in agg.index and len(agg) > 1:
            wet = agg.drop("1 Dry")
            n_wet = int(wet.n_intervals.sum())
            if n_wet >= 144:       # at least ~12 hours of rain before claiming an effect
                dry_idx = agg.wt["1 Dry"] / agg.n_intervals["1 Dry"]
                chg = (wet.wt.sum() / n_wet) / dry_idx - 1
                items.append(("Rain effect",
                              f"Demand runs {abs(chg) * 100:.0f}% {'lower' if chg < 0 else 'higher'} in rain than in dry "
                              f"conditions for the same hour ({n_wet} rainy 5-minute intervals observed).",
                              "Cut rebalancing capacity on forecast-rain days and redeploy trucks."))
    if not items:
        st.info("Insights appear once enough data has been collected.")
    for title, finding, rec in items:
        st.markdown(f"<div class='insight'><b>{title}</b><br>{finding}<br><b class='rec'>Recommendation:</b> {rec}</div>",
                    unsafe_allow_html=True)
