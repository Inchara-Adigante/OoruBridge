-- Marts: the questions the dashboard answers. Views over the star schema, so they're always current.

CREATE TABLE IF NOT EXISTS festivals (name VARCHAR PRIMARY KEY, festival_day DATE NOT NULL);
INSERT OR IGNORE INTO festivals VALUES
    ('Makara Sankranti', DATE '2026-01-14'), ('Ugadi', DATE '2026-03-19'),
    ('Ganesh Chaturthi', DATE '2026-09-14'), ('Deepavali', DATE '2026-11-08');

-- Revenue and orders per day and city (cancelled orders excluded).
CREATE OR REPLACE VIEW mart_daily_revenue AS
SELECT CAST(created_at AS DATE) AS day, city, count(*) AS orders, sum(total_usd) AS revenue_usd,
       sum(subtotal_usd) AS item_value_usd, sum(shipping_usd) AS shipping_usd
  FROM fact_orders WHERE status <> 'cancelled'
 GROUP BY ALL;

-- What sells where: units and item revenue by city and category.
CREATE OR REPLACE VIEW mart_category_city AS
SELECT o.city, p.category, sum(i.quantity) AS units, sum(i.line_usd) AS item_revenue_usd,
       rank() OVER (PARTITION BY o.city ORDER BY sum(i.quantity) DESC) AS rank_in_city
  FROM fact_order_items i JOIN fact_orders o USING (order_id) JOIN dim_product p USING (product_id)
 WHERE o.status <> 'cancelled'
 GROUP BY o.city, p.category;

-- Delivery promise kept? Paid -> delivered, against each city's promised window.
CREATE OR REPLACE VIEW mart_delivery_sla AS
SELECT o.city, d.min_days || '-' || d.max_days AS promised_days, count(*) AS delivered_orders,
       round(quantile_cont(o.delivery_days, 0.5), 1) AS p50_days,
       round(quantile_cont(o.delivery_days, 0.9), 1) AS p90_days,
       round(100.0 * count(*) FILTER (WHERE o.delivery_days <= d.max_days) / count(*), 1) AS on_time_pct
  FROM fact_orders o JOIN dim_city d ON d.city = o.city
 WHERE o.status = 'delivered'
 GROUP BY o.city, d.min_days, d.max_days;

-- Shops: what they sold and what they earn after commission (delivered orders only).
CREATE OR REPLACE VIEW mart_seller_leaderboard AS
SELECT s.name AS seller, s.area, count(DISTINCT i.order_id) AS orders, sum(i.quantity) AS units,
       sum(i.line_inr) AS gross_inr, round(sum(i.line_inr) * (1 - s.commission_pct / 100), 2) AS earnings_inr,
       round(sum(i.line_inr) / count(DISTINCT i.order_id), 0) AS inr_per_order
  FROM fact_order_items i JOIN fact_orders o USING (order_id) JOIN dim_seller s USING (seller_id)
 WHERE o.status = 'delivered'
 GROUP BY s.name, s.area, s.commission_pct;

-- Festival demand: units per day by category in the 14 days before each festival vs. other days.
CREATE OR REPLACE VIEW mart_festival_uplift AS
WITH daily AS (
    SELECT CAST(o.created_at AS DATE) AS day, p.category, sum(i.quantity) AS units
      FROM fact_order_items i JOIN fact_orders o USING (order_id) JOIN dim_product p USING (product_id)
     WHERE o.status <> 'cancelled' GROUP BY ALL
), tagged AS (
    SELECT d.*, f.name AS festival
      FROM daily d LEFT JOIN festivals f ON d.day >= f.festival_day - 14 AND d.day < f.festival_day
), baseline AS (
    SELECT category, sum(units) / (SELECT count(DISTINCT day) FROM tagged WHERE festival IS NULL) AS per_day
      FROM tagged WHERE festival IS NULL GROUP BY category
)
SELECT t.festival, t.category, round(sum(t.units) / 14, 1) AS units_per_day, round(b.per_day, 1) AS normal_per_day,
       round(sum(t.units) / 14 / b.per_day, 2) AS uplift
  FROM tagged t JOIN baseline b USING (category)
 WHERE t.festival IS NOT NULL
 GROUP BY t.festival, t.category, b.per_day;

-- Loyalty: share of customers who ordered more than once, per city.
CREATE OR REPLACE VIEW mart_repeat_customers AS
SELECT city, count(*) AS customers, count(*) FILTER (WHERE orders > 1) AS repeat_customers,
       round(100.0 * count(*) FILTER (WHERE orders > 1) / count(*), 1) AS repeat_pct
  FROM (SELECT customer_id, city, count(*) AS orders FROM fact_orders WHERE status <> 'cancelled' GROUP BY ALL)
 GROUP BY city;
