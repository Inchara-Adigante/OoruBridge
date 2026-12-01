"""
Seller accounts: onboarding, verification by OoruBridge staff, and API-key authentication.

A new shop signs up and receives an API key once; we store only its SHA-256. The shop's products stay hidden
from customers (catalog, quotes, checkout) until staff verify the shop. Staff endpoints use the admin key from
OORU_ADMIN_KEY. For payouts we keep the bank IFSC and the last 4 digits of the account, never the full number.
"""
import hashlib
import hmac
import os
import secrets

import psycopg

ADMIN_KEY = os.getenv("OORU_ADMIN_KEY", "dev-admin-key")


class Unauthorized(PermissionError):
    pass


class Duplicate(ValueError):
    pass


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_api_key() -> str:
    return "ooru_sk_" + secrets.token_urlsafe(24)


def is_admin(key: str | None) -> bool:
    return key is not None and hmac.compare_digest(key, ADMIN_KEY)


def create_seller(con, name: str, area: str, specialty: str, contact_email: str, bank_ifsc: str,
                  bank_account: str) -> tuple[dict, str]:
    """Register an unverified shop. Returns (seller, api_key); the key can't be recovered later."""
    key = new_api_key()
    try:
        row = con.execute("""
            INSERT INTO shop.sellers (name, area, specialty, contact_email, api_key_hash, bank_ifsc, bank_last4)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING seller_id, name, area, specialty, contact_email, verified, bank_ifsc, bank_last4,
                      commission_pct, joined_at""",
            (name, area, specialty, contact_email, hash_key(key), bank_ifsc.upper(), bank_account[-4:])).fetchone()
    except psycopg.errors.UniqueViolation as e:
        raise Duplicate(f"a shop called {name!r} is already registered") from e
    return row, key


def seller_for_key(con, key: str | None) -> dict:
    if not key:
        raise Unauthorized("missing seller API key")
    row = con.execute("""SELECT seller_id, name, area, specialty, contact_email, verified, verified_at, bank_ifsc,
                                bank_last4, commission_pct, rating, joined_at
                           FROM shop.sellers WHERE api_key_hash = %s""", (hash_key(key),)).fetchone()
    if row is None:
        raise Unauthorized("unknown seller API key")
    return row


def verify_seller(con, seller_id: int) -> dict | None:
    return con.execute("""UPDATE shop.sellers SET verified = true, verified_at = coalesce(verified_at, now())
                           WHERE seller_id = %s
                       RETURNING seller_id, name, verified, verified_at""", (seller_id,)).fetchone()


def pending_sellers(con) -> list[dict]:
    return con.execute("SELECT seller_id, name, area, specialty, contact_email, joined_at FROM shop.sellers "
                       "WHERE NOT verified ORDER BY joined_at").fetchall()
