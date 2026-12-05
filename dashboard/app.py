"""
OoruBridge insights dashboard. Reads only the analytics warehouse (never the shop database).

    python -m oorubridge.pipeline --full      # build the warehouse first
    streamlit run dashboard/app.py
"""
import os
from pathlib import Path

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
WAREHOUSE = Path(os.getenv("OORU_WAREHOUSE", ROOT / "warehouse" / "oorubridge.duckdb"))
PEACOCK, TURMERIC = "#0f5c52", "#c98a12"
CITY_COLORS = alt.Scale(domain=["San Jose", "Denver"], range=[PEACOCK, TURMERIC])

st.set_page_config(page_title="OoruBridge insights", page_icon="🛍️", layout="wide")


@st.cache_data(ttl=300)
def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
        return con.execute(sql, list(params)).df()


if not WAREHOUSE.exists():
    st.title("OoruBridge insights")
    st.warning("No warehouse yet. Run `python -m oorubridge.pipeline --full` first.")
    st.stop()

# ---------------------------------------------------------------- filters
bounds = query("SELECT min(day) AS first, max(day) AS last FROM mart_daily_revenue")
first, last = bounds["first"][0], bounds["last"][0]
with st.sidebar:
    st.header("Filters")
    cities = st.multiselect("Cities", ["San Jose", "Denver"], default=["San Jose", "Denver"])
    period = st.date_input("Period", value=(first, last), min_value=first, max_value=last)
    st.caption("Data: the analytics warehouse, refreshed by the pipeline. Customers appear only as city and ZIP "
               "prefix.")
start, end = (period if isinstance(period, tuple) and len(period) == 2 else (first, last))
cities = cities or ["San Jose", "Denver"]
city_list = tuple(cities)
marks = ",".join("?" * len(city_list))
in_period = f"city IN ({marks}) AND CAST(created_at AS DATE) BETWEEN ? AND ?"
args = (*city_list, start, end)

st.title("OoruBridge insights")
st.caption(f"Bengaluru shops → San Jose and Denver · {start:%d %b %Y} to {end:%d %b %Y} · {', '.join(cities)}")

# ---------------------------------------------------------------- headline numbers
kpi = query(f"""
    SELECT count(*) FILTER (WHERE status <> 'cancelled') AS orders,
           coalesce(sum(total_usd) FILTER (WHERE status <> 'cancelled'), 0) AS revenue,
           avg(total_usd) FILTER (WHERE status <> 'cancelled') AS aov,
           100.0 * count(*) FILTER (WHERE status = 'cancelled') / nullif(count(*), 0) AS cancel_pct
      FROM fact_orders WHERE {in_period}""", args).iloc[0]
sla = query(f"""
    SELECT 100.0 * count(*) FILTER (WHERE o.delivery_days <= d.max_days) / nullif(count(*), 0) AS on_time,
           median(o.delivery_days) AS p50
      FROM fact_orders o JOIN dim_city d ON d.city = o.city
     WHERE o.status = 'delivered' AND o.{in_period}""", args).iloc[0]
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Revenue", f"${kpi.revenue:,.0f}")
c2.metric("Orders", f"{int(kpi.orders):,}")
c3.metric("Average order", f"${(kpi.aov or 0):,.2f}")
c4.metric("Delivered on time", f"{(sla.on_time or 0):.1f}%", help="Paid to doorstep within the promised window")
c5.metric("Median delivery", f"{(sla.p50 or 0):.1f} days")

# ---------------------------------------------------------------- revenue over time
st.subheader("Revenue by week")
weekly = query(f"""SELECT date_trunc('week', day) AS week, city, sum(revenue_usd) AS revenue_usd
                     FROM mart_daily_revenue WHERE city IN ({marks}) AND day BETWEEN ? AND ?
                    GROUP BY ALL ORDER BY week""", args)
festivals = query("SELECT name, festival_day FROM festivals WHERE festival_day BETWEEN ? AND ?", (start, end))
line = alt.Chart(weekly).mark_line(point=True).encode(
    x=alt.X("week:T", title=None), y=alt.Y("revenue_usd:Q", title="Revenue (USD)"),
    color=alt.Color("city:N", scale=CITY_COLORS, title=None), tooltip=["week:T", "city:N", alt.Tooltip("revenue_usd:Q", format="$,.0f")])
rules = alt.Chart(festivals).mark_rule(strokeDash=[4, 4], color="#888").encode(x="festival_day:T", tooltip=["name:N"])
labels = alt.Chart(festivals).mark_text(align="left", dx=4, dy=-6, color="#666", fontSize=11).encode(
    x="festival_day:T", y=alt.value(0), text="name:N")
st.altair_chart((line + rules + labels).properties(height=280), use_container_width=True)

left, right = st.columns(2)

# ---------------------------------------------------------------- what sells where
with left:
    st.subheader("What sells where")
    cats = query(f"""SELECT o.city, p.category, sum(i.quantity) AS units
                       FROM fact_order_items i JOIN fact_orders o USING (order_id) JOIN dim_product p USING (product_id)
                      WHERE o.status <> 'cancelled' AND o.{in_period} GROUP BY ALL""", args)
    st.altair_chart(alt.Chart(cats).mark_bar().encode(
        y=alt.Y("category:N", sort="-x", title=None), x=alt.X("units:Q", title="Units"),
        color=alt.Color("city:N", scale=CITY_COLORS, title=None), tooltip=["city", "category", "units"],
    ).properties(height=260), use_container_width=True)

# ---------------------------------------------------------------- festivals
with right:
    st.subheader("Festival demand")
    st.caption("Units per day in the 14 days before each festival ÷ a normal day (all cities, whole history)")
    uplift = query("SELECT festival, category, uplift FROM mart_festival_uplift")
    st.altair_chart(alt.Chart(uplift).mark_rect().encode(
        x=alt.X("festival:N", title=None, sort=["Makara Sankranti", "Ugadi", "Ganesh Chaturthi", "Deepavali"]),
        y=alt.Y("category:N", title=None),
        color=alt.Color("uplift:Q", scale=alt.Scale(scheme="goldgreen", domainMid=1), title="× normal"),
        tooltip=["festival", "category", alt.Tooltip("uplift:Q", format=".2f")],
    ).properties(height=260), use_container_width=True)

# ---------------------------------------------------------------- delivery and shops
left, right = st.columns(2)
with left:
    st.subheader("Delivery promise")
    st.dataframe(query("SELECT city, promised_days, p50_days, p90_days, on_time_pct FROM mart_delivery_sla ORDER BY city"),
                 hide_index=True, use_container_width=True,
                 column_config={"city": "City", "promised_days": "Promise (days)", "p50_days": "Median",
                                "p90_days": "p90",
                                "on_time_pct": st.column_config.ProgressColumn("On time", format="%.1f%%",
                                                                               min_value=0, max_value=100)})
with right:
    st.subheader("Shops (delivered orders)")
    shops = query("SELECT seller, orders, gross_inr / 1e5 AS gross_lakh, earnings_inr / 1e5 AS earnings_lakh "
                  "FROM mart_seller_leaderboard ORDER BY gross_inr DESC")
    st.dataframe(shops, hide_index=True, use_container_width=True,
                 column_config={"seller": "Shop", "orders": "Orders",
                                "gross_lakh": st.column_config.NumberColumn("Gross", format="₹%.1f L"),
                                "earnings_lakh": st.column_config.NumberColumn("Shop earnings", format="₹%.1f L")})

# ---------------------------------------------------------------- pipeline health
st.subheader("Pipeline health")
runs = query("""SELECT run_id, mode, finished_at, watermark, orders_loaded, events_loaded, checks_passed
                  FROM ops_runs ORDER BY finished_at DESC LIMIT 10""")
latest = runs.iloc[0]
age_hours = (pd.Timestamp.now(tz="UTC") - pd.Timestamp(latest.finished_at)).total_seconds() / 3600
h1, h2, h3 = st.columns(3)
h1.metric("Last run", f"{age_hours:.1f} h ago")
h2.metric("Checks passed", int(latest.checks_passed))
h3.metric("Runs recorded", len(runs))
st.dataframe(runs, hide_index=True, use_container_width=True)
