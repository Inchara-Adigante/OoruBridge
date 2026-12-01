"""
Simulated order history, so the insights have a year of realistic data to work with.

Demand follows the Bengaluru festival calendar: in the weeks before Sankranti, Ugadi, Ganesh Chaturthi and
Deepavali, diaspora customers order more sweets and new clothes. Every order gets a full timeline
(paid -> packed -> shipped -> US customs -> out for delivery -> delivered) with realistic, sometimes late, delays.
Totals come from the same pricing code as live quotes, so every constraint in the schema holds.

Usage (from Python):  simulate.generate(con, start=date(2025, 12, 1), days=365, seed=42)
"""
import random
from datetime import date, datetime, time, timedelta, timezone

from oorubridge import db
from oorubridge.pricing import quote

# Festival days (2026). The two weeks before each one are "festival weeks" with extra demand.
FESTIVALS = {
    "Makara Sankranti": date(2026, 1, 14),
    "Ugadi": date(2026, 3, 19),
    "Ganesh Chaturthi": date(2026, 9, 14),
    "Deepavali": date(2026, 11, 8),
}
# How much more each category sells in a festival's run-up (1.0 = normal).
FESTIVAL_BOOST = {
    "Makara Sankranti": {"sweets_snacks": 2.2, "textiles": 1.3},
    "Ugadi": {"sweets_snacks": 2.0, "spices": 1.8, "textiles": 1.5},
    "Ganesh Chaturthi": {"sweets_snacks": 2.4, "handicrafts": 1.5},
    "Deepavali": {"sweets_snacks": 3.5, "textiles": 3.0, "handicrafts": 1.8, "coffee_tea": 1.4},
}
# Everyday demand per product, by category: snacks and coffee are bought often, sarees and books rarely.
CATEGORY_DEMAND = {"sweets_snacks": 1.6, "coffee_tea": 1.4, "spices": 1.2, "textiles": 0.5,
                   "handicrafts": 0.4, "books": 0.3}
BASE_ORDERS_PER_DAY = 10
ZIPS = {"SJC": ["95110", "95112", "95117", "95123", "95131", "95134", "95014", "95051"],
        "DEN": ["80202", "80205", "80210", "80014", "80111", "80120"]}


def festival_on(day: date) -> str | None:
    for name, fday in FESTIVALS.items():
        if fday - timedelta(days=14) <= day < fday:
            return name
    return None


def at(day: date, rng: random.Random) -> datetime:
    """A US-evening-ish order time (customers in Pacific/Mountain time), stored in UTC."""
    return datetime.combine(day, time(rng.randint(1, 7), rng.randint(0, 59)), tzinfo=timezone.utc) + timedelta(days=1)


def generate(con, start: date, days: int, seed: int = 42, customers: int = 1200) -> dict:
    rng = random.Random(seed)
    dests, rates, duties = db.destinations(con), db.rate_card(con), db.duty_rates(con)
    products = db.products_by_id(con, [r["product_id"] for r in con.execute("SELECT product_id FROM shop.products")])
    catalog = list(products.values())
    normal = sum(CATEGORY_DEMAND.get(p.category, 1.0) for p in catalog)
    fx = db.FX_INR_PER_USD
    today = datetime.now(timezone.utc).date()

    with con.transaction():
        cust_ids = []
        for i in range(customers):
            dest = "SJC" if rng.random() < 0.6 else "DEN"
            cust_ids.append((con.execute(
                "INSERT INTO shop.customers (email, full_name, destination, zip) VALUES (%s, %s, %s, %s) "
                "RETURNING customer_id", (f"sim{seed}.{i}@example.com", f"Customer {i}", dest,
                                          rng.choice(ZIPS[dest]))).fetchone()["customer_id"], dest))
        n_orders = 0
        for d in range(days):
            day = start + timedelta(days=d)
            fest = festival_on(day)
            boost = FESTIVAL_BOOST.get(fest, {})
            weights = [CATEGORY_DEMAND.get(p.category, 1.0) * boost.get(p.category, 1.0) for p in catalog]
            expected = BASE_ORDERS_PER_DAY * (1 + 0.25 * (day.weekday() >= 4)) * (sum(weights) / normal)
            for _ in range(max(0, round(rng.gauss(expected, expected ** 0.5)))):
                customer, dest_code = rng.choice(cust_ids)
                dest = dests[dest_code]
                cart: dict[int, int] = {}
                for _ in range(rng.choice([1, 1, 2, 2, 3])):
                    p = rng.choices(catalog, weights=weights)[0]
                    cart[p.product_id] = min(cart.get(p.product_id, 0) + rng.choice([1, 1, 2, 3]), 20)
                try:
                    q = quote([(products[pid], n) for pid, n in cart.items()], dest, fx, rates, duties)
                except ValueError:
                    continue                                   # too heavy for one parcel: the customer splits it
                placed = at(day, rng)
                timeline = [("placed", placed, "OoruBridge checkout")]
                cancelled = rng.random() < 0.03
                if cancelled:
                    timeline.append(("cancelled", placed + timedelta(hours=rng.uniform(1, 20)), "Cancelled by customer"))
                else:
                    t = placed + timedelta(minutes=rng.uniform(1, 30))
                    timeline.append(("paid", t, "Payment confirmed"))
                    late = rng.random() < 0.12                 # customs holds, weather, festival backlog
                    steps = [("packed", rng.uniform(0.4, 1.8) + (0.8 if fest else 0), "Bengaluru shop"),
                             ("shipped_from_blr", rng.uniform(0.5, 1.2), "Kempegowda airport cargo"),
                             ("in_us_customs", rng.uniform(1.0, 2.0), "SFO customs" if dest_code == "SJC" else "ORD customs"),
                             ("out_for_delivery", rng.uniform(1.0, 2.5) + (3 if late else 0) + (1 if dest_code == "DEN" else 0),
                              dest.city),
                             ("delivered", rng.uniform(0.1, 0.5), "Front door")]
                    for status, gap_days, where in steps:
                        t += timedelta(days=gap_days)
                        if t.date() > today:
                            break
                        timeline.append((status, t, where))
                status = timeline[-1][0]
                oid = con.execute("""
                    INSERT INTO shop.orders (customer_id, destination, status, fx_inr_per_usd, subtotal_usd, shipping_usd,
                                             duty_usd, service_fee_usd, total_usd, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING order_id""",
                    (customer, dest_code, status, fx, q.subtotal_usd, q.shipping_usd, q.duty_usd, q.service_fee_usd,
                     q.total_usd, placed)).fetchone()["order_id"]
                with con.cursor() as cur:
                    cur.executemany("INSERT INTO shop.order_items (order_id, product_id, quantity, price_inr) "
                                    "VALUES (%s, %s, %s, %s)",
                                    [(oid, pid, n, products[pid].price_inr) for pid, n in cart.items()])
                    cur.executemany("INSERT INTO shop.shipment_events (order_id, status, location, happened_at) "
                                    "VALUES (%s, %s, %s, %s)", [(oid, s, w, t) for s, t, w in timeline])
                if not cancelled:
                    con.execute("INSERT INTO shop.payments (order_id, provider_ref, amount_usd, status, received_at) "
                                "VALUES (%s, %s, %s, 'succeeded', %s)", (oid, f"sim_{seed}_{oid}", q.total_usd, timeline[1][1]))
                n_orders += 1
    return {"customers": customers, "orders": n_orders, "from": start, "to": start + timedelta(days=days - 1)}


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=date.fromisoformat, default=date(2025, 11, 20))
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    with db.connect() as con:
        print(generate(con, args.start, args.days, args.seed))


if __name__ == "__main__":
    main()
