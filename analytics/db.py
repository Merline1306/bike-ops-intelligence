"""Tiny DB helper shared by the pipeline and the dashboard."""
import os
from datetime import datetime
from decimal import Decimal

import pandas as pd


def _url():
    url = os.environ.get("DATABASE_URL")
    if not url:
        try:
            import streamlit as st
            url = st.secrets["DATABASE_URL"]
        except Exception:  # noqa: BLE001
            url = None
    if not url:
        raise RuntimeError("DATABASE_URL is not set (env var or Streamlit secret)")
    return url.replace("postgres://", "postgresql://", 1)


def get_conn():
    import psycopg2
    return psycopg2.connect(_url(), connect_timeout=15)


def read_df(sql, params=None):
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [c[0] for c in cur.description]
            rows = cur.fetchall()
    finally:
        conn.close()
    df = pd.DataFrame(rows, columns=cols)
    for c in df.columns:
        if df[c].dtype == object and len(df):
            nn = df[c].dropna()
            if nn.empty:  # all-NULL column: treat as numeric NaN, not text
                df[c] = pd.to_numeric(df[c], errors="coerce")
                continue
            first = nn.iloc[0]
            if isinstance(first, Decimal):
                df[c] = pd.to_numeric(df[c], errors="coerce")
            elif isinstance(first, datetime):
                df[c] = pd.to_datetime(df[c], utc=True)
    return df
