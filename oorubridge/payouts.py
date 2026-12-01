"""
Seller payouts in INR.

A shop earns its items' value (at the price frozen in the order) on every *delivered* order, minus OoruBridge's
commission. A payout run collects each shop's unpaid shares into one payout. Safety:
    each (order, shop) share can be in at most one payout   primary key on payout_lines
    two payout runs at the same moment                        a per-shop advisory lock serializes them
    money actually sent                                       staff record the bank reference (unique)
"""
from decimal import ROUND_HALF_UP, Decimal

UNPAID_SHARES = """
    SELECT oi.order_id, sum(oi.quantity * oi.price_inr) AS gross_inr, max(ev.happened_at) AS delivered_at
      FROM shop.order_items oi
      JOIN shop.products p USING (product_id)
      JOIN shop.orders o USING (order_id)
      JOIN shop.shipment_events ev ON ev.order_id = o.order_id AND ev.status = 'delivered'
     WHERE p.seller_id = %(seller)s AND o.status = 'delivered'
       AND NOT EXISTS (SELECT 1 FROM shop.payout_lines pl WHERE pl.order_id = oi.order_id AND pl.seller_id = %(seller)s)
     GROUP BY oi.order_id
     ORDER BY oi.order_id"""


def commission(gross: Decimal, pct: Decimal) -> Decimal:
    return (gross * pct / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def earnings(con, seller_id: int) -> dict:
    """What the shop will receive in the next payout."""
    pct = con.execute("SELECT commission_pct FROM shop.sellers WHERE seller_id = %s", (seller_id,)).fetchone()["commission_pct"]
    shares = con.execute(UNPAID_SHARES, {"seller": seller_id}).fetchall()
    gross = sum((s["gross_inr"] for s in shares), Decimal("0"))
    fee = commission(gross, pct)
    return {"orders": len(shares), "gross_inr": gross, "commission_pct": pct, "commission_inr": fee,
            "next_payout_inr": gross - fee, "shares": shares}


def run_payouts(con) -> list[dict]:
    """Create one pending payout per shop that has unpaid delivered orders. Safe to run twice, or in parallel."""
    created = []
    sellers = con.execute("SELECT seller_id, commission_pct FROM shop.sellers WHERE verified ORDER BY seller_id").fetchall()
    for s in sellers:
        with con.transaction():
            con.execute("SELECT pg_advisory_xact_lock(hashtext('payout'), %s::int)", (s["seller_id"],))
            shares = con.execute(UNPAID_SHARES, {"seller": s["seller_id"]}).fetchall()
            if not shares:
                continue
            gross = sum((r["gross_inr"] for r in shares), Decimal("0"))
            fee = commission(gross, s["commission_pct"])
            payout = con.execute("""
                INSERT INTO shop.payouts (seller_id, gross_inr, commission_inr, amount_inr, order_count)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING payout_id, seller_id, gross_inr, commission_inr, amount_inr, order_count, status, created_at""",
                (s["seller_id"], gross, fee, gross - fee, len(shares))).fetchone()
            with con.cursor() as cur:
                cur.executemany("INSERT INTO shop.payout_lines (order_id, seller_id, payout_id, gross_inr) "
                                "VALUES (%s, %s, %s, %s)",
                                [(r["order_id"], s["seller_id"], payout["payout_id"], r["gross_inr"]) for r in shares])
            created.append(payout)
    return created


def mark_paid(con, payout_id: int, reference: str) -> dict | None:
    return con.execute("""
        UPDATE shop.payouts SET status = 'paid', paid_at = now(), reference = %s
         WHERE payout_id = %s AND status = 'pending'
        RETURNING payout_id, seller_id, amount_inr, status, reference, paid_at""", (reference, payout_id)).fetchone()


def history(con, seller_id: int) -> list[dict]:
    return con.execute("""SELECT payout_id, gross_inr, commission_inr, amount_inr, order_count, status, reference,
                                 created_at, paid_at
                            FROM shop.payouts WHERE seller_id = %s ORDER BY created_at DESC, payout_id DESC""",
                       (seller_id,)).fetchall()
