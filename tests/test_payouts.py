"""Payouts: shops are paid in INR for delivered orders, minus commission, and never twice."""
import json
import threading
from decimal import Decimal

import psycopg
import pytest

from conftest import TEST_URL
from oorubridge import db, payouts
from oorubridge.payments import SIGNATURE_HEADER, sign
from oorubridge.sellers import hash_key

ADMIN = {"x-admin-key": "dev-admin-key"}
SILK, BOOKS = {"x-seller-key": "key-silk"}, {"x-seller-key": "key-books"}


@pytest.fixture(scope="module")
def setup(client):
    with psycopg.connect(TEST_URL) as con:
        con.execute("UPDATE shop.sellers SET api_key_hash = %s WHERE seller_id = 3", (hash_key("key-silk"),))
        con.execute("UPDATE shop.sellers SET api_key_hash = %s, commission_pct = 5 WHERE seller_id = 6",
                    (hash_key("key-books"),))
    return client.post("/customers", json={"email": "payouts@example.com", "full_name": "Nandini Gowda",
                                           "destination": "DEN", "zip": "80202"}).json()["customer_id"]


def order(client, customer, items):
    return client.post("/orders", json={"customer_id": customer,
                                        "items": [{"product_id": p, "quantity": q} for p, q in items]}).json()


def deliver(client, o):
    body = json.dumps({"provider_ref": f"pi_po_{o['order_id']}", "order_id": o["order_id"],
                       "amount_usd": o["total_usd"], "status": "succeeded"}).encode()
    client.post("/webhooks/payments", content=body, headers={"content-type": "application/json", SIGNATURE_HEADER: sign(body)})
    for step in ("packed", "shipped_from_blr", "in_us_customs", "out_for_delivery", "delivered"):
        assert client.post(f"/orders/{o['order_id']}/events", json={"status": step, "location": "Bengaluru hub"}).status_code == 200


def test_only_delivered_orders_earn(client, setup):
    pending = order(client, setup, [(8, 1)])                       # Ilkal saree, never delivered
    delivered = order(client, setup, [(7, 1), (12, 2)])            # silk saree + 2 books (two shops)
    deliver(client, delivered)
    silk = client.get("/sellers/me/earnings", headers=SILK).json()
    assert silk["orders"] == 1 and silk["gross_inr"] == "14500.00"
    assert (silk["commission_inr"], silk["next_payout_inr"]) == ("1450.00", "13050.00")     # 10%
    books = client.get("/sellers/me/earnings", headers=BOOKS).json()
    assert (books["gross_inr"], books["commission_inr"], books["next_payout_inr"]) == ("390.00", "19.50", "370.50")  # 5%
    assert pending["order_id"] not in [s["order_id"] for s in silk["shares"]]


def test_payout_run_pays_each_share_once(client, setup):
    assert client.post("/admin/payouts/run").status_code == 403
    first = client.post("/admin/payouts/run", headers=ADMIN).json()
    by_seller = {p["seller_id"]: p for p in first}
    assert by_seller[3]["amount_inr"] == "13050.00" and by_seller[6]["amount_inr"] == "370.50"
    assert client.post("/admin/payouts/run", headers=ADMIN).json() == []          # nothing new to pay
    assert client.get("/sellers/me/earnings", headers=SILK).json()["next_payout_inr"] == "0.00"

    deliver(client, order(client, setup, [(8, 1)]))                                # a new delivery
    second = client.post("/admin/payouts/run", headers=ADMIN).json()
    assert [(p["seller_id"], p["amount_inr"], p["order_count"]) for p in second] == [(3, "2880.00", 1)]


def test_marking_a_payout_paid_records_the_bank_reference(client, setup):
    payout_id = client.get("/sellers/me/payouts", headers=SILK).json()[-1]["payout_id"]
    paid = client.post(f"/admin/payouts/{payout_id}/paid", json={"reference": "SBIN426117458362"}, headers=ADMIN)
    assert paid.status_code == 200 and paid.json()["status"] == "paid"
    again = client.post(f"/admin/payouts/{payout_id}/paid", json={"reference": "SBIN000000000001"}, headers=ADMIN)
    assert again.status_code == 409
    other = client.get("/sellers/me/payouts", headers=SILK).json()[0]["payout_id"]
    reused = client.post(f"/admin/payouts/{other}/paid", json={"reference": "SBIN426117458362"}, headers=ADMIN)
    assert reused.status_code == 409                                                # one transfer, one payout


def test_parallel_payout_runs_never_pay_twice(client, setup):
    for _ in range(3):
        deliver(client, order(client, setup, [(12, 1)]))
    results, barrier = [], threading.Barrier(5)

    def run():
        with db.connect() as con:
            barrier.wait()
            results.extend(payouts.run_payouts(con))

    threads = [threading.Thread(target=run) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    books = [p for p in results if p["seller_id"] == 6]
    assert len(books) == 1 and books[0]["order_count"] == 3 and books[0]["amount_inr"] == Decimal("555.75")
