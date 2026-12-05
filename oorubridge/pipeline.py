"""
Analytics pipeline: PostgreSQL (the shop) -> Parquet lake -> DuckDB warehouse (star schema).

    extract   incremental: shipment events are an append-only change log, so a run takes every event after the
              last watermark plus the orders, items and payments those events touch (and new orders). Small
              dimension tables (products, shops, customers) are snapshotted in full. Each run writes Parquet to
              lake/raw/<table>/run=<run id>/ before anything is loaded.
    load      upserts into the warehouse by primary key, so re-running a run, or extracting an order twice,
              changes nothing.
    check     data-quality checks run inside the load transaction; any failure rolls the whole load back and the
              watermark doesn't move, so the next run retries the same changes.

The watermark lags "now" by a few minutes: a transaction that started earlier may commit an event with an older
timestamp after we read. Overlapping by WATERMARK_LAG and upserting makes that safe.

Usage:
    python -m oorubridge.pipeline              # incremental
    python -m oorubridge.pipeline --full       # rebuild the warehouse from scratch
"""
import argparse
import json
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from oorubridge import db

ROOT = Path(__file__).resolve().parents[1]
LAKE = Path(os.getenv("OORU_LAKE", ROOT / "lake"))
WAREHOUSE = Path(os.getenv("OORU_WAREHOUSE", ROOT / "warehouse" / "oorubridge.duckdb"))
WATERMARK_LAG = timedelta(minutes=5)
EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


class QualityError(Exception):
    def __init__(self, failures: list[str]):
        super().__init__("; ".join(failures))
        self.failures = failures


# ---------------------------------------------------------------- extract
CHANGED_ORDERS = """
    SELECT order_id FROM shop.orders WHERE created_at > %(since)s AND created_at <= %(until)s
    UNION
    SELECT order_id FROM shop.shipment_events WHERE happened_at > %(since)s AND happened_at <= %(until)s"""

EXTRACTS = {
    "destinations": ("SELECT code, city, min_days, max_days FROM shop.destinations", False),
    "sellers": ("SELECT seller_id, name, area, verified, commission_pct FROM shop.sellers", False),
    "products": ("SELECT product_id, seller_id, name, category, price_inr, weight_g FROM shop.products", False),
    "customers": ("SELECT customer_id, destination, left(zip, 3) AS zip3 FROM shop.customers", False),
    "orders": (f"""SELECT order_id, customer_id, destination, status::text AS status, created_at, fx_inr_per_usd,
                          subtotal_usd, shipping_usd, duty_usd, service_fee_usd, total_usd
                     FROM shop.orders WHERE order_id IN ({CHANGED_ORDERS})""", True),
    "order_items": (f"""SELECT oi.order_id, oi.product_id, p.seller_id, oi.quantity, oi.price_inr
                          FROM shop.order_items oi JOIN shop.products p USING (product_id)
                         WHERE oi.order_id IN ({CHANGED_ORDERS})""", True),
    # All events of a changed order (not only the new ones), so its timeline is complete in the warehouse.
    "shipment_events": (f"""SELECT order_id, status::text AS status, location, happened_at FROM shop.shipment_events
                              WHERE order_id IN ({CHANGED_ORDERS})""", True),
}


def extract(con: psycopg.Connection, run_dir: Path, since: datetime, until: datetime) -> dict[str, Path]:
    files = {}
    for table, (sql, incremental) in EXTRACTS.items():
        cur = con.execute(sql, {"since": since, "until": until} if incremental else None)
        cols = [d.name for d in cur.description]
        rows = cur.fetchall()
        arrow = pa.table({c: [r[c] for r in rows] for c in cols}) if rows else \
            pa.table({c: pa.array([], type=pa.null()) for c in cols})
        out = run_dir / table / "part.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(arrow, out)
        files[table] = out
    return files


# ---------------------------------------------------------------- load
def load(wh: duckdb.DuckDBPyConnection, files: dict[str, Path]) -> None:
    def src(table):
        return f"read_parquet('{files[table]}')"

    def has_rows(table):
        return pq.read_metadata(files[table]).num_rows > 0

    if has_rows("destinations"):
        wh.execute(f"INSERT OR REPLACE INTO dim_city SELECT code, city, min_days, max_days FROM {src('destinations')}")
    if has_rows("sellers"):
        wh.execute(f"INSERT OR REPLACE INTO dim_seller SELECT seller_id, name, area, verified, commission_pct FROM {src('sellers')}")
    if has_rows("products"):
        wh.execute(f"INSERT OR REPLACE INTO dim_product SELECT product_id, seller_id, name, category, price_inr, weight_g FROM {src('products')}")
    if has_rows("customers"):
        wh.execute(f"""INSERT OR REPLACE INTO dim_customer
                       SELECT c.customer_id, d.city, c.zip3
                         FROM {src('customers')} c JOIN dim_city d ON d.code = c.destination""")
    if has_rows("shipment_events"):
        wh.execute(f"INSERT OR REPLACE INTO fact_shipment_events SELECT order_id, status, location, happened_at FROM {src('shipment_events')}")
    if has_rows("orders"):
        wh.execute(f"""
            INSERT OR REPLACE INTO fact_orders
            SELECT o.order_id, o.customer_id, d.city,
                   o.status, o.created_at, e.paid_at, e.delivered_at, o.fx_inr_per_usd, o.subtotal_usd,
                   o.shipping_usd, o.duty_usd, o.service_fee_usd, o.total_usd,
                   date_diff('second', e.paid_at, e.delivered_at) / 86400.0
              FROM {src('orders')} o
              JOIN dim_city d ON d.code = o.destination
              LEFT JOIN (SELECT order_id,
                                max(happened_at) FILTER (WHERE status = 'paid') AS paid_at,
                                max(happened_at) FILTER (WHERE status = 'delivered') AS delivered_at
                           FROM fact_shipment_events GROUP BY order_id) e USING (order_id)""")
    if has_rows("order_items"):
        wh.execute(f"""
            INSERT OR REPLACE INTO fact_order_items
            SELECT i.order_id, i.product_id, i.seller_id, i.quantity, i.price_inr,
                   i.quantity * i.price_inr, round(i.quantity * i.price_inr / o.fx_inr_per_usd, 2)
              FROM {src('order_items')} i JOIN {src('orders')} o USING (order_id)""")


# ---------------------------------------------------------------- quality
CHECKS = {
    "order totals add up":
        "SELECT count(*) FROM fact_orders WHERE total_usd <> subtotal_usd + shipping_usd + duty_usd + service_fee_usd",
    "every order has items":
        "SELECT count(*) FROM fact_orders o WHERE NOT EXISTS (SELECT 1 FROM fact_order_items i WHERE i.order_id = o.order_id)",
    "items belong to known orders":
        "SELECT count(*) FROM fact_order_items i WHERE NOT EXISTS (SELECT 1 FROM fact_orders o WHERE o.order_id = i.order_id)",
    "items reference known products":
        "SELECT count(*) FROM fact_order_items i WHERE NOT EXISTS (SELECT 1 FROM dim_product p WHERE p.product_id = i.product_id)",
    "orders reference known customers":
        "SELECT count(*) FROM fact_orders o WHERE NOT EXISTS (SELECT 1 FROM dim_customer c WHERE c.customer_id = o.customer_id)",
    "no negative money or quantities":
        "SELECT count(*) FROM fact_order_items WHERE quantity <= 0 OR price_inr < 0",
    "delivered orders have a delivery time":
        "SELECT count(*) FROM fact_orders WHERE status = 'delivered' AND (delivered_at IS NULL OR delivery_days < 0)",
    "order status matches its latest event":
        """SELECT count(*) FROM fact_orders o
            WHERE o.status <> (SELECT e.status FROM fact_shipment_events e WHERE e.order_id = o.order_id
                                ORDER BY e.happened_at DESC LIMIT 1)""",
}


def check(wh: duckdb.DuckDBPyConnection, source_orders: int) -> int:
    failures = [f"{name}: {n} rows" for name, sql in CHECKS.items() if (n := wh.execute(sql).fetchone()[0])]
    loaded = wh.execute("SELECT count(*) FROM fact_orders").fetchone()[0]
    if loaded != source_orders:                                      # reconciliation with the shop database
        failures.append(f"warehouse has {loaded} orders, the shop has {source_orders}")
    if failures:
        raise QualityError(failures)
    return len(CHECKS) + 1


# ---------------------------------------------------------------- run
def last_watermark(wh: duckdb.DuckDBPyConnection) -> datetime:
    seconds = wh.execute("SELECT epoch(max(watermark)) FROM ops_runs").fetchone()[0]     # plain number: no pytz needed
    return datetime.fromtimestamp(seconds, timezone.utc) if seconds is not None else EPOCH


def connect_warehouse(path: Path = None) -> duckdb.DuckDBPyConnection:
    path = Path(path or WAREHOUSE)
    path.parent.mkdir(parents=True, exist_ok=True)
    wh = duckdb.connect(str(path))
    wh.execute("SET TimeZone = 'UTC'")
    wh.execute((ROOT / "sql" / "warehouse.sql").read_text())
    wh.execute((ROOT / "sql" / "marts.sql").read_text())
    return wh


def run(full: bool = False, warehouse: Path = None, lake: Path = None, now: datetime | None = None) -> dict:
    lake = Path(lake or LAKE)
    warehouse = Path(warehouse or WAREHOUSE)
    if full and warehouse.exists():
        warehouse.unlink()
    wh = connect_warehouse(warehouse)
    started = datetime.now(timezone.utc)
    until = (now or started) - WATERMARK_LAG
    since = EPOCH if full else last_watermark(wh) - WATERMARK_LAG                # overlap: late commits
    run_id = started.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    run_dir = lake / "raw" / f"run={run_id}"
    with db.connect() as con:
        files = extract(con, run_dir, since, until)
        source_orders = con.execute("SELECT count(*) AS n FROM shop.orders WHERE created_at <= %s",
                                    (until,)).fetchone()["n"]
    wh.execute("BEGIN")
    try:
        load(wh, files)
        passed = check(wh, source_orders)
        orders = pq.read_metadata(files["orders"]).num_rows
        events = pq.read_metadata(files["shipment_events"]).num_rows
        wh.execute("INSERT INTO ops_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   [run_id, "full" if full else "incremental", started, datetime.now(timezone.utc), until,
                    orders, events, passed])
        wh.execute("COMMIT")
    except Exception:
        wh.execute("ROLLBACK")
        shutil.rmtree(run_dir, ignore_errors=True)       # nothing from a failed run is kept in the lake
        raise
    finally:
        wh.close()
    return {"run_id": run_id, "mode": "full" if full else "incremental", "since": since.isoformat(),
            "until": until.isoformat(), "orders": orders, "events": events, "checks_passed": passed}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true", help="rebuild the warehouse from scratch")
    args = ap.parse_args()
    print(json.dumps(run(full=args.full), indent=2))


if __name__ == "__main__":
    main()
