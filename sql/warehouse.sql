-- OoruBridge analytics warehouse (DuckDB): star schema loaded by oorubridge/pipeline.py.
-- No personal data: customers are kept as city + ZIP prefix only (no names, no emails).

CREATE TABLE IF NOT EXISTS dim_city (
    code      VARCHAR PRIMARY KEY,
    city      VARCHAR NOT NULL,
    min_days  INTEGER NOT NULL,                  -- promised delivery window
    max_days  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_seller (
    seller_id      BIGINT PRIMARY KEY,
    name           VARCHAR NOT NULL,
    area           VARCHAR NOT NULL,
    verified       BOOLEAN NOT NULL,
    commission_pct DECIMAL(4,2) NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_product (
    product_id  BIGINT PRIMARY KEY,
    seller_id   BIGINT NOT NULL,
    name        VARCHAR NOT NULL,
    category    VARCHAR NOT NULL,
    price_inr   DECIMAL(10,2) NOT NULL,          -- current list price (orders keep their own)
    weight_g    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_customer (
    customer_id BIGINT PRIMARY KEY,
    city        VARCHAR NOT NULL,
    zip3        VARCHAR NOT NULL                 -- first 3 ZIP digits: enough for maps, not a home address
);

CREATE TABLE IF NOT EXISTS fact_orders (
    order_id         BIGINT PRIMARY KEY,
    customer_id      BIGINT NOT NULL,
    city             VARCHAR NOT NULL,
    status           VARCHAR NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL,
    paid_at          TIMESTAMPTZ,
    delivered_at     TIMESTAMPTZ,
    fx_inr_per_usd   DECIMAL(8,4) NOT NULL,
    subtotal_usd     DECIMAL(10,2) NOT NULL,
    shipping_usd     DECIMAL(10,2) NOT NULL,
    duty_usd         DECIMAL(10,2) NOT NULL,
    service_fee_usd  DECIMAL(10,2) NOT NULL,
    total_usd        DECIMAL(10,2) NOT NULL,
    delivery_days    DOUBLE                       -- paid -> delivered
);

CREATE TABLE IF NOT EXISTS fact_order_items (
    order_id     BIGINT NOT NULL,
    product_id   BIGINT NOT NULL,
    seller_id    BIGINT NOT NULL,
    quantity     INTEGER NOT NULL,
    price_inr    DECIMAL(10,2) NOT NULL,          -- frozen at checkout
    line_inr     DECIMAL(12,2) NOT NULL,
    line_usd     DECIMAL(12,2) NOT NULL,
    PRIMARY KEY (order_id, product_id)
);

CREATE TABLE IF NOT EXISTS fact_shipment_events (
    order_id     BIGINT NOT NULL,
    status       VARCHAR NOT NULL,
    location     VARCHAR NOT NULL,
    happened_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (order_id, status)
);

CREATE TABLE IF NOT EXISTS ops_runs (
    run_id        VARCHAR PRIMARY KEY,
    mode          VARCHAR NOT NULL,              -- full or incremental
    started_at    TIMESTAMPTZ NOT NULL,
    finished_at   TIMESTAMPTZ NOT NULL,
    watermark     TIMESTAMPTZ NOT NULL,          -- changes up to here are loaded
    orders_loaded INTEGER NOT NULL,
    events_loaded INTEGER NOT NULL,
    checks_passed INTEGER NOT NULL
);
