"""Seller onboarding: API keys, staff verification, and unverified shops hidden from customers."""
import psycopg
import pytest

from conftest import TEST_URL

ADMIN = {"x-admin-key": "dev-admin-key"}
SHOP = {"name": "Jayanagar Sweet Mane", "area": "Jayanagar", "specialty": "Holige and festival sweets",
        "contact_email": "mane@example.com", "bank_ifsc": "sbin0004567", "bank_account": "123456789012"}


@pytest.fixture(scope="module")
def shop(client):
    r = client.post("/sellers", json=SHOP)
    assert r.status_code == 201
    s = r.json()
    with psycopg.connect(TEST_URL) as con:                      # the shop lists one product
        con.execute("""INSERT INTO shop.products (seller_id, name, category, price_inr, weight_g, shelf_life_days, stock)
                       VALUES (%s, 'Kayi Holige (6 pieces)', 'sweets_snacks', 300, 450, 20, 50)""", (s["seller_id"],))
    return s


def test_sign_up_returns_a_key_once_and_stores_only_its_hash(client, shop):
    assert shop["api_key"].startswith("ooru_sk_") and shop["verified"] is False
    assert (shop["bank_ifsc"], shop["bank_last4"]) == ("SBIN0004567", "9012")
    with psycopg.connect(TEST_URL) as con:
        stored = con.execute("SELECT api_key_hash, bank_last4 FROM shop.sellers WHERE seller_id = %s",
                             (shop["seller_id"],)).fetchone()
    assert stored[0] != shop["api_key"] and len(stored[0]) == 64          # SHA-256 hex, not the key
    assert stored[1] == "9012"                                            # never the full account number


def test_seller_authenticates_with_the_key(client, shop):
    me = client.get("/sellers/me", headers={"x-seller-key": shop["api_key"]}).json()
    assert me["name"] == "Jayanagar Sweet Mane"
    assert client.get("/sellers/me", headers={"x-seller-key": "ooru_sk_wrong"}).status_code == 401
    assert client.get("/sellers/me").status_code == 401


def test_duplicate_shop_names_are_refused(client, shop):
    assert client.post("/sellers", json={**SHOP, "contact_email": "other@example.com"}).status_code == 409


def test_unverified_shop_is_hidden_until_staff_verify_it(client, shop):
    def visible():
        return any(p["name"] == "Kayi Holige (6 pieces)" for p in client.get("/products").json())

    assert not visible()
    with psycopg.connect(TEST_URL) as con:
        holige = con.execute("SELECT product_id FROM shop.products WHERE name = 'Kayi Holige (6 pieces)'").fetchone()[0]
    quote = client.post("/quotes", json={"destination": "SJC", "items": [{"product_id": holige, "quantity": 1}]})
    assert quote.status_code == 404                                      # can't be quoted or ordered either

    assert client.post(f"/admin/sellers/{shop['seller_id']}/verify").status_code == 403
    assert [p["seller_id"] for p in client.get("/admin/sellers/pending", headers=ADMIN).json()] == [shop["seller_id"]]
    v = client.post(f"/admin/sellers/{shop['seller_id']}/verify", headers=ADMIN).json()
    assert v["verified"] is True and v["verified_at"]
    assert visible()
    assert client.post("/quotes", json={"destination": "SJC",
                                        "items": [{"product_id": holige, "quantity": 1}]}).status_code == 200
    assert client.get("/admin/sellers/pending", headers=ADMIN).json() == []
    assert client.post("/admin/sellers/9999/verify", headers=ADMIN).status_code == 404


def test_bad_sign_up_data(client):
    assert client.post("/sellers", json={**SHOP, "name": "X Shop", "bank_ifsc": "BAD"}).status_code == 422
    assert client.post("/sellers", json={**SHOP, "name": "Y Shop", "bank_account": "12ab"}).status_code == 422
