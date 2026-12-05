"""Analytics pipeline: incremental = full rebuild, quality gates roll back, no personal data in the warehouse."""
from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from oorubridge import db, pipeline, simulate

TABLES = ["dim_city", "dim_seller", "dim_product", "dim_customer", "fact_orders", "fact_order_items",
          "fact_shipment_events"]
FIRST_RUN = datetime(2026, 7, 1, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def history(client):
    """Two months of orders before the first pipeline run; more orders after it."""
    with db.connect() as con:
        simulate.generate(con, start=date(2026, 5, 1), days=60, seed=21, customers=200)
    return True


def count(path, table):
    with duckdb.connect(str(path), read_only=True) as wh:
        return wh.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_incremental_loads_equal_a_full_rebuild(history, tmp_path):
    inc, full = tmp_path / "inc.duckdb", tmp_path / "full.duckdb"
    first = pipeline.run(warehouse=inc, lake=tmp_path / "lake", now=FIRST_RUN)
    assert first["orders"] > 300 and first["checks_passed"] == len(pipeline.CHECKS) + 1

    with db.connect() as con:                                   # after the first run: new orders...
        simulate.generate(con, start=date(2026, 7, 5), days=30, seed=22, customers=100)
        oid, _ = db.place_order(con, 1, {4: 2})                 # ...a live order now...
        db.advance_order(con, oid, "paid", "Payment confirmed")  # ...that moves forward
    # Changes from the last 5 minutes wait for the next run (late commits); look 10 minutes ahead to include them.
    later = datetime.now(timezone.utc) + timedelta(minutes=10)
    second = pipeline.run(warehouse=inc, lake=tmp_path / "lake", now=later)
    assert 0 < second["orders"] < first["orders"]                # only what changed

    pipeline.run(full=True, warehouse=full, lake=tmp_path / "lake", now=later)
    con = duckdb.connect(str(inc))
    con.execute(f"ATTACH '{full}' AS full_wh (READ_ONLY)")
    for t in TABLES:
        a_minus_b = con.execute(f"SELECT count(*) FROM (SELECT * FROM {t} EXCEPT ALL SELECT * FROM full_wh.{t})").fetchone()[0]
        b_minus_a = con.execute(f"SELECT count(*) FROM (SELECT * FROM full_wh.{t} EXCEPT ALL SELECT * FROM {t})").fetchone()[0]
        assert (t, a_minus_b, b_minus_a) == (t, 0, 0)
    assert con.execute("SELECT status FROM fact_orders WHERE order_id = ?", [oid]).fetchone()[0] == "paid"
    con.close()


def test_running_again_changes_nothing(history, tmp_path):
    wh = tmp_path / "w.duckdb"
    pipeline.run(full=True, warehouse=wh, lake=tmp_path / "lake")
    before = {t: count(wh, t) for t in TABLES}
    again = pipeline.run(warehouse=wh, lake=tmp_path / "lake")
    assert again["orders"] == 0 and {t: count(wh, t) for t in TABLES} == before


def test_failed_quality_check_rolls_back_and_the_next_run_catches_up(history, tmp_path, monkeypatch):
    wh, lake = tmp_path / "w.duckdb", tmp_path / "lake"
    pipeline.run(warehouse=wh, lake=lake, now=FIRST_RUN)
    orders_before, runs_before = count(wh, "fact_orders"), count(wh, "ops_runs")

    monkeypatch.setitem(pipeline.CHECKS, "an impossible rule", "SELECT count(*) FROM fact_orders")
    with pytest.raises(pipeline.QualityError, match="an impossible rule"):
        pipeline.run(warehouse=wh, lake=lake)
    assert (count(wh, "fact_orders"), count(wh, "ops_runs")) == (orders_before, runs_before)   # nothing kept
    assert len(list(lake.glob("raw/run=*"))) == 1                                           # failed run removed

    monkeypatch.delitem(pipeline.CHECKS, "an impossible rule")
    assert pipeline.run(warehouse=wh, lake=lake)["orders"] > 0                             # same changes, retried
    assert count(wh, "fact_orders") > orders_before


def test_reconciliation_catches_missing_orders(history, tmp_path, monkeypatch):
    original = pipeline.load

    def lossy_load(wh, files):
        original(wh, files)
        wh.execute("DELETE FROM fact_order_items WHERE order_id = (SELECT min(order_id) FROM fact_orders)")
        wh.execute("DELETE FROM fact_orders WHERE order_id = (SELECT min(order_id) FROM fact_orders)")

    monkeypatch.setattr(pipeline, "load", lossy_load)
    with pytest.raises(pipeline.QualityError, match="the shop has"):
        pipeline.run(full=True, warehouse=tmp_path / "w.duckdb", lake=tmp_path / "lake")


def test_the_warehouse_holds_no_personal_data(history, tmp_path):
    wh = tmp_path / "w.duckdb"
    pipeline.run(full=True, warehouse=wh, lake=tmp_path / "lake")
    with duckdb.connect(str(wh), read_only=True) as con:
        columns = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns").fetchall()}
        zips = {r[0] for r in con.execute("SELECT DISTINCT length(zip3) FROM dim_customer").fetchall()}
    assert not columns & {"email", "full_name", "zip", "phone"}
    assert zips == {3}


def test_marts_answer_the_business_questions(history, tmp_path):
    wh = tmp_path / "w.duckdb"
    pipeline.run(full=True, warehouse=wh, lake=tmp_path / "lake")
    with duckdb.connect(str(wh), read_only=True) as con:
        sla = {r[0]: r for r in con.execute("SELECT * FROM mart_delivery_sla").fetchall()}
        leaders = con.execute("SELECT count(*) FROM mart_seller_leaderboard").fetchone()[0]
        revenue = con.execute("SELECT sum(revenue_usd) FROM mart_daily_revenue").fetchone()[0]
        facts = con.execute("SELECT sum(total_usd) FROM fact_orders WHERE status <> 'cancelled'").fetchone()[0]
    assert set(sla) == {"San Jose", "Denver"} and leaders == 6
    assert revenue == facts                                                  # marts reconcile with the facts


def test_changes_from_the_last_minutes_wait_for_the_next_run(history, tmp_path):
    wh = tmp_path / "w.duckdb"
    with db.connect() as con:
        oid, _ = db.place_order(con, 2, {6: 1})                 # placed just now
    pipeline.run(full=True, warehouse=wh, lake=tmp_path / "lake")
    with duckdb.connect(str(wh), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM fact_orders WHERE order_id = ?", [oid]).fetchone()[0] == 0
    pipeline.run(warehouse=wh, lake=tmp_path / "lake", now=datetime.now(timezone.utc) + timedelta(minutes=10))
    with duckdb.connect(str(wh), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM fact_orders WHERE order_id = ?", [oid]).fetchone()[0] == 1
