"""Seller tools: own catalog, stock deltas that never lose a sale, and multi-shop packing."""
import json
import threading

import psycopg
import pytest

from conftest import TEST_URL
from oorubridge import db
from oorubridge.payments import SIGNATURE_HEADER, sign
from oorubridge.sellers import hash_key

SWEETS, COFFEE = {"x-seller-key": "key-sweets"}, {"x-seller-key": "key-coffee"}


@pytest.fixture(scope="module")
def keys(client):
    with psycopg.connect(TEST_URL) as con:
        con.execute("UPDATE shop.sellers SET api_key_hash = %s WHERE seller_id = 1", (hash_key("key-sweets"),))
        con.execute("UPDATE shop.sellers SET api_key_hash = %s WHERE seller_id = 4", (hash_key("key-coffee"),))
    return True


@pytest.fixture(scope="module")
def customer(client):
    return client.post("/customers", json={"email": "inv@example.com", "full_name": "Latha Rao",
                                           "destination": "SJC", "zip": "95110"}).json()["customer_id"]


def stock(pid):
    with psycopg.connect(TEST_URL) as con:
        return con.execute("SELECT stock FROM shop.products WHERE product_id = %s", (pid,)).fetchone()[0]


def pay(client, order):
    body = json.dumps({"provider_ref": f"pi_inv_{order['order_id']}", "order_id": order["order_id"],
                       "amount_usd": order["total_usd"], "status": "succeeded"}).encode()
    client.post("/webhooks/payments", content=body,
                headers={"content-type": "application/json", SIGNATURE_HEADER: sign(body)})


def test_seller_sees_only_their_products_with_low_stock_flags(client, keys):
    client.patch("/sellers/me/products/2", json={"add_stock": -(stock(2) - 4)}, headers=SWEETS)   # chiroti down to 4
    mine = client.get("/sellers/me/products", headers=SWEETS).json()
    assert {p["name"] for p in mine} == {"Mysore Pak (500 g)", "Chiroti (12 pieces)", "Kodubale (400 g)"}
    assert [p["name"] for p in mine if p["low_stock"]] == ["Chiroti (12 pieces)"]


def test_new_product_goes_live_in_the_catalog(client, keys):
    r = client.post("/sellers/me/products", headers=SWEETS, json={
        "name": "Dharwad Peda (250 g)", "category": "sweets_snacks", "price_inr": 260, "weight_g": 280,
        "shelf_life_days": 25, "stock": 40})
    assert r.status_code == 201
    assert any(p["name"] == "Dharwad Peda (250 g)" for p in client.get("/products", params={"q": "peda"}).json())
    dup = client.post("/sellers/me/products", headers=SWEETS, json={
        "name": "Dharwad Peda (250 g)", "category": "sweets_snacks", "price_inr": 260, "weight_g": 280})
    bad = client.post("/sellers/me/products", headers=SWEETS, json={
        "name": "Mystery", "category": "electronics", "price_inr": 10, "weight_g": 10})
    assert (dup.status_code, bad.status_code) == (422, 422)


def test_shops_can_only_change_their_own_products(client, keys):
    assert client.patch("/sellers/me/products/9", json={"price_inr": 1}, headers=SWEETS).status_code == 404
    assert client.patch("/sellers/me/products/1", json={"add_stock": -100000}, headers=SWEETS).status_code == 422
    assert client.patch("/sellers/me/products/1", json={"price_inr": 1}).status_code == 401


def test_new_prices_never_change_existing_orders(client, keys, customer):
    order = client.post("/orders", json={"customer_id": customer, "items": [{"product_id": 9, "quantity": 1}]}).json()
    client.patch("/sellers/me/products/9", json={"price_inr": 500}, headers=COFFEE)
    assert client.get(f"/orders/{order['order_id']}").json()["items"][0]["price_inr"] == "380.00"
    new = client.post("/quotes", json={"destination": "SJC", "items": [{"product_id": 9, "quantity": 1}]}).json()
    assert new["subtotal_inr"] == "500.00"


def test_restocking_during_checkouts_never_loses_a_sale(client, keys, customer):
    client.patch("/sellers/me/products/3", json={"add_stock": 100 - stock(3)}, headers=SWEETS)     # start at 100
    barrier, lock, sold = threading.Barrier(20), threading.Lock(), []

    def shopper():
        barrier.wait()
        with db.connect() as con:
            db.place_order(con, customer, {3: 1})
        with lock:
            sold.append(1)

    def restock():
        barrier.wait()
        for _ in range(5):
            client.patch("/sellers/me/products/3", json={"add_stock": 10}, headers=SWEETS)

    threads = [threading.Thread(target=shopper) for _ in range(19)] + [threading.Thread(target=restock)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert stock(3) == 100 - len(sold) + 50 == 131


def test_order_from_two_shops_is_packed_when_both_have_packed(client, keys, customer):
    order = client.post("/orders", json={"customer_id": customer, "items": [
        {"product_id": 1, "quantity": 1}, {"product_id": 10, "quantity": 1}]}).json()
    oid = order["order_id"]
    assert client.post(f"/sellers/me/orders/{oid}/packed", headers=SWEETS).status_code == 409   # not paid yet
    pay(client, order)

    todo = client.get("/sellers/me/orders", headers=SWEETS).json()
    assert [(o["order_id"], [i["name"] for i in o["items"]]) for o in todo] == [(oid, ["Mysore Pak (500 g)"])]
    first = client.post(f"/sellers/me/orders/{oid}/packed", headers=SWEETS).json()
    assert first == {"order_id": oid, "order_status": "paid", "waiting_for": ["Gandhi Bazaar Coffee Works"]}
    assert client.get("/sellers/me/orders", headers=SWEETS).json() == []
    last = client.post(f"/sellers/me/orders/{oid}/packed", headers=COFFEE).json()
    assert last["order_status"] == "packed" and last["waiting_for"] == []
    t = client.get(f"/orders/{oid}/tracking").json()
    assert t["status"] == "packed" and "Malleshwaram Sweet House" in t["timeline"][-1]["location"]
    assert client.post(f"/sellers/me/orders/{oid}/packed", headers=SWEETS).status_code == 409
    other = client.post("/orders", json={"customer_id": customer, "items": [{"product_id": 7, "quantity": 1}]}).json()
    assert client.post(f"/sellers/me/orders/{other['order_id']}/packed", headers=SWEETS).status_code == 404
