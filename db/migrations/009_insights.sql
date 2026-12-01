-- 009 Insights: read-only views over orders and tracking, for the OoruBridge team and for shops.

CREATE SCHEMA IF NOT EXISTS insights;
COMMENT ON SCHEMA insights IS 'Analytics views: popular items, delivery performance, seller revenue, festival demand';

-- What sells in each city, ranked by units (excludes cancelled orders).
CREATE VIEW insights.popular_items AS
SELECT d.city, p.name AS product, p.category, s.name AS seller,
       sum(oi.quantity) AS units, count(DISTINCT o.order_id) AS orders,
       round(sum(oi.quantity * oi.price_inr / o.fx_inr_per_usd), 2) AS item_revenue_usd,
       rank() OVER (PARTITION BY d.city ORDER BY sum(oi.quantity) DESC) AS rank_in_city
  FROM shop.orders o
  JOIN shop.order_items oi USING (order_id)
  JOIN shop.products p USING (product_id)
  JOIN shop.sellers s USING (seller_id)
  JOIN shop.destinations d ON d.code = o.destination
 WHERE o.status <> 'cancelled'
 GROUP BY d.city, p.product_id, p.name, p.category, s.name;

-- Delivery performance per city: paid -> delivered, against the promised window; time spent in US customs.
CREATE VIEW insights.delivery_times AS
WITH t AS (
    SELECT o.order_id, o.destination,
           max(e.happened_at) FILTER (WHERE e.status = 'paid') AS paid,
           max(e.happened_at) FILTER (WHERE e.status = 'in_us_customs') AS customs,
           max(e.happened_at) FILTER (WHERE e.status = 'out_for_delivery') AS out_for_delivery,
           max(e.happened_at) FILTER (WHERE e.status = 'delivered') AS delivered
      FROM shop.orders o JOIN shop.shipment_events e USING (order_id)
     WHERE o.status = 'delivered'
     GROUP BY o.order_id, o.destination
)
SELECT d.city, count(*) AS delivered_orders, d.min_days || '-' || d.max_days AS promised_days,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM delivered - paid) / 86400)::numeric, 1) AS p50_days,
       round(percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM delivered - paid) / 86400)::numeric, 1) AS p90_days,
       round(100.0 * count(*) FILTER (WHERE delivered - paid <= make_interval(days => d.max_days)) / count(*), 1) AS on_time_pct,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM out_for_delivery - customs) / 86400)::numeric, 1)
           AS customs_p50_days
  FROM t JOIN shop.destinations d ON d.code = t.destination
 GROUP BY d.city, d.min_days, d.max_days;

-- Shop revenue by month (INR at the order's frozen prices).
CREATE VIEW insights.seller_revenue AS
SELECT s.name AS seller, date_trunc('month', o.created_at)::date AS month,
       count(DISTINCT o.order_id) AS orders, sum(oi.quantity) AS units, sum(oi.quantity * oi.price_inr) AS gross_inr
  FROM shop.orders o
  JOIN shop.order_items oi USING (order_id)
  JOIN shop.products p USING (product_id)
  JOIN shop.sellers s USING (seller_id)
 WHERE o.status <> 'cancelled'
 GROUP BY s.name, date_trunc('month', o.created_at);

-- Festival demand: orders per day in the two weeks before each festival, compared with all other days.
CREATE TABLE insights.festivals (
    name         text PRIMARY KEY,
    festival_day date NOT NULL
);
COMMENT ON TABLE insights.festivals IS 'Bengaluru festival calendar; demand is measured over the 14 days before each day';
INSERT INTO insights.festivals VALUES
    ('Makara Sankranti', '2026-01-14'), ('Ugadi', '2026-03-19'),
    ('Ganesh Chaturthi', '2026-09-14'), ('Deepavali', '2026-11-08');

CREATE VIEW insights.festival_demand AS
WITH daily AS (
    SELECT o.created_at::date AS day, p.category, sum(oi.quantity) AS units
      FROM shop.orders o JOIN shop.order_items oi USING (order_id) JOIN shop.products p USING (product_id)
     WHERE o.status <> 'cancelled'
     GROUP BY 1, 2
), tagged AS (
    SELECT d.*, f.name AS festival
      FROM daily d LEFT JOIN insights.festivals f ON d.day >= f.festival_day - 14 AND d.day < f.festival_day
), span AS (
    SELECT count(DISTINCT day) FILTER (WHERE festival IS NULL) AS normal_days FROM tagged
), baseline AS (
    SELECT category, sum(units)::numeric / (SELECT normal_days FROM span) AS units_per_day
      FROM tagged WHERE festival IS NULL GROUP BY category
)
SELECT t.festival, t.category,
       round(sum(t.units)::numeric / 14, 1) AS units_per_day,
       round(b.units_per_day, 1) AS normal_units_per_day,
       round(sum(t.units)::numeric / 14 / nullif(b.units_per_day, 0), 2) AS uplift
  FROM tagged t JOIN baseline b USING (category)
 WHERE t.festival IS NOT NULL
 GROUP BY t.festival, t.category, b.units_per_day;
