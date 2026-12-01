"""
Seller tools: the shop's own catalog, stock, and the paid orders it has to pack.

Stock changes are deltas ("+50 made today", "-2 damaged"), not absolute values: a delta commutes with checkouts
happening at the same moment, while "set stock to 50" would silently overwrite a sale made in between.
"""
import psycopg

from oorubridge import db

LOW_STOCK = 10


class Forbidden(PermissionError):
    pass


def my_products(con, seller_id: int) -> list[dict]:
    rows = con.execute("""SELECT product_id, name, category, description, price_inr, weight_g, shelf_life_days,
                                 stock, active
                            FROM shop.products WHERE seller_id = %s ORDER BY name""", (seller_id,)).fetchall()
    for r in rows:
        r["low_stock"] = r["active"] and r["stock"] < LOW_STOCK
    return rows


def add_product(con, seller_id: int, **fields) -> dict:
    try:
        return con.execute("""
            INSERT INTO shop.products (seller_id, name, category, description, price_inr, weight_g, shelf_life_days, stock)
            VALUES (%(seller_id)s, %(name)s, %(category)s, %(description)s, %(price_inr)s, %(weight_g)s,
                    %(shelf_life_days)s, %(stock)s)
            RETURNING product_id, name, category, price_inr, weight_g, shelf_life_days, stock, active""",
            {"seller_id": seller_id, **fields}).fetchone()
    except psycopg.errors.ForeignKeyViolation as e:
        raise ValueError(f"unknown category {fields['category']!r}") from e
    except psycopg.errors.UniqueViolation as e:
        raise ValueError(f"you already list a product called {fields['name']!r}") from e


def update_product(con, seller_id: int, product_id: int, price_inr=None, add_stock: int = 0, active=None,
                   description=None) -> dict:
    """Change price, availability or description, and adjust stock by a delta. Never below zero."""
    with con.transaction():
        row = con.execute("SELECT seller_id, stock FROM shop.products WHERE product_id = %s FOR UPDATE",
                          (product_id,)).fetchone()
        if row is None or row["seller_id"] != seller_id:
            raise Forbidden("product not found in your shop")
        if row["stock"] + add_stock < 0:
            raise ValueError(f"only {row['stock']} in stock; can't remove {-add_stock}")
        return con.execute("""
            UPDATE shop.products
               SET price_inr = coalesce(%s, price_inr), stock = stock + %s,
                   active = coalesce(%s, active), description = coalesce(%s, description)
             WHERE product_id = %s
            RETURNING product_id, name, price_inr, stock, active, description""",
            (price_inr, add_stock, active, description, product_id)).fetchone()


def orders_to_pack(con, seller_id: int) -> list[dict]:
    """Paid orders with this shop's items that it hasn't packed yet, oldest first."""
    orders = con.execute("""
        SELECT o.order_id, o.destination, o.created_at
          FROM shop.orders o
         WHERE o.status = 'paid'
           AND EXISTS (SELECT 1 FROM shop.order_items oi JOIN shop.products p USING (product_id)
                        WHERE oi.order_id = o.order_id AND p.seller_id = %(s)s)
           AND NOT EXISTS (SELECT 1 FROM shop.seller_packing sp WHERE sp.order_id = o.order_id AND sp.seller_id = %(s)s)
         ORDER BY o.created_at, o.order_id""", {"s": seller_id}).fetchall()
    for o in orders:
        o["items"] = con.execute("""
            SELECT p.product_id, p.name, oi.quantity FROM shop.order_items oi JOIN shop.products p USING (product_id)
             WHERE oi.order_id = %s AND p.seller_id = %s ORDER BY p.name""", (o["order_id"], seller_id)).fetchall()
    return orders


def mark_packed(con, seller_id: int, seller_name: str, order_id: int) -> dict:
    """Record that this shop packed its items. The last shop to pack moves the order to 'packed'."""
    with con.transaction():
        order = con.execute("SELECT status FROM shop.orders WHERE order_id = %s FOR UPDATE", (order_id,)).fetchone()
        shops = {r["seller_id"]: r["name"] for r in con.execute("""
            SELECT DISTINCT s.seller_id, s.name FROM shop.order_items oi
              JOIN shop.products p USING (product_id) JOIN shop.sellers s USING (seller_id)
             WHERE oi.order_id = %s""", (order_id,))}
        if order is None or seller_id not in shops:
            raise Forbidden("order not found among your orders")
        if order["status"] != "paid":
            raise ValueError(f"order is {order['status']}; only paid orders are packed")
        con.execute("INSERT INTO shop.seller_packing (order_id, seller_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (order_id, seller_id))
        packed = {r["seller_id"] for r in con.execute("SELECT seller_id FROM shop.seller_packing WHERE order_id = %s",
                                                      (order_id,))}
        waiting = sorted(name for sid, name in shops.items() if sid not in packed)
        if not waiting:                                 # same transaction: the order can't be left half-updated
            db.advance_order(con, order_id, "packed", f"Packed in Bengaluru ({', '.join(sorted(shops.values()))})")
    return {"order_id": order_id, "order_status": "packed" if not waiting else "paid", "waiting_for": waiting}
