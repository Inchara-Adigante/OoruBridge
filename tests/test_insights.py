"""Insights over simulated history: festival demand, delivery performance, best sellers and seller revenue."""
from datetime import date
from decimal import Decimal

import psycopg
import pytest

from conftest import TEST_URL
from oorubridge import db, simulate
from oorubridge.sellers import hash_key

ADMIN = {"x-admin-key": "dev-admin-key"}


@pytest.fixture(scope="module")
def history(client):
    with db.connect() as con:                          # db.DATABASE_URL points at the test database
        summary = simulate.generate(con, start=date(2026, 9, 1), days=80, seed=7, customers=300)
    with psycopg.connect(TEST_URL) as con:
        con.execute("UPDATE shop.sellers SET api_key_hash = %s WHERE seller_id = 3", (hash_key("key-silk"),))
    return summary


def test_simulated_orders_obey_every_rule(history):
    assert history["orders"] > 600
    with psycopg.connect(TEST_URL) as con:
        bad_totals = con.execute("SELECT count(*) FROM shop.orders WHERE total_usd <> subtotal_usd + shipping_usd "
                                 "+ duty_usd + service_fee_usd").fetchone()[0]
        unpaid_delivered = con.execute("""SELECT count(*) FROM shop.orders o WHERE status = 'delivered'
                                          AND NOT EXISTS (SELECT 1 FROM shop.payments p WHERE p.order_id = o.order_id)""").fetchone()[0]
        out_of_order = con.execute("""
            SELECT count(*) FROM (SELECT order_id, status, happened_at,
                                         lag(happened_at) OVER (PARTITION BY order_id ORDER BY happened_at) AS prev
                                    FROM shop.shipment_events) e WHERE prev > happened_at""").fetchone()[0]
    assert (bad_totals, unpaid_delivered, out_of_order) == (0, 0, 0)


def test_insights_are_staff_only(client, history):
    assert client.get("/insights/delivery-times").status_code == 403


def test_festival_run_up_lifts_demand(client, history):
    rows = client.get("/insights/festival-demand", params={"festival": "Deepavali"}, headers=ADMIN).json()
    uplift = {r["category"]: Decimal(r["uplift"]) for r in rows}
    assert uplift["sweets_snacks"] > 2 and uplift["textiles"] > 2           # sweets and new clothes
    assert uplift["sweets_snacks"] > uplift["spices"]
    assert {r["festival"] for r in client.get("/insights/festival-demand", headers=ADMIN).json()} == \
        {"Ganesh Chaturthi", "Deepavali"}                                    # the two inside the window


def test_delivery_performance_per_city(client, history):
    rows = {r["city"]: r for r in client.get("/insights/delivery-times", headers=ADMIN).json()}
    assert set(rows) == {"San Jose", "Denver"}
    for city, r in rows.items():
        assert Decimal(r["p50_days"]) <= Decimal(r["p90_days"])
        assert 80 <= Decimal(r["on_time_pct"]) <= 100
    assert Decimal(rows["Denver"]["p50_days"]) > Decimal(rows["San Jose"]["p50_days"])   # farther, longer customs


def test_best_sellers_are_ranked_per_city(client, history):
    top = client.get("/insights/popular-items", params={"city": "san jose", "top": 3}, headers=ADMIN).json()
    assert [r["rank_in_city"] for r in top] == [1, 2, 3]
    assert all(r["city"] == "San Jose" for r in top)
    assert top[0]["units"] >= top[1]["units"] >= top[2]["units"]


def test_shop_sees_only_its_own_revenue(client, history):
    mine = client.get("/sellers/me/revenue", headers={"x-seller-key": "key-silk"}).json()
    assert mine and {r["seller"] for r in mine} == {"Chickpet Silk Centre"}
    assert len(client.get("/insights/seller-revenue", headers=ADMIN).json()) > len(mine)
