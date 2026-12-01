"""
OoruBridge API and storefront: Bengaluru shops sell to customers in San Jose and Denver.

    customers   browse, all-in quotes, checkout, tracking (and the web storefront at /)
    sellers     onboarding, own catalog and stock, packing, earnings and payouts
    staff       seller verification, payout runs, insights

Run:  uvicorn oorubridge.api:app --reload      then open http://localhost:8000 (shop) or /docs (API)
"""
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from oorubridge import db, inventory, payments, payouts, sellers
from oorubridge.pricing import QuoteError, quote

app = FastAPI(title="OoruBridge", version="1.0.0",
              description="Shop from Bengaluru, delivered to San Jose and Denver.")


def get_con() -> Iterator:
    with db.connect() as con:
        yield con


class CartItem(BaseModel):
    product_id: int
    quantity: int = Field(ge=1, le=20)


class QuoteRequest(BaseModel):
    destination: str = Field(examples=["SJC"], description="SJC (San Jose) or DEN (Denver)")
    items: list[CartItem] = Field(min_length=1)


class NewCustomer(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    full_name: str = Field(min_length=1, max_length=200)
    destination: str = Field(examples=["SJC"])
    zip: str = Field(pattern=r"^[0-9]{5}$", examples=["95112"])


class NewOrder(BaseModel):
    customer_id: int
    items: list[CartItem] = Field(min_length=1)
    idempotency_key: str | None = Field(None, min_length=8, max_length=100,
                                        description="Send the same key when retrying, to avoid a duplicate order")


def merge_quantities(items: list[CartItem]) -> dict[int, int]:
    qty: dict[int, int] = {}
    for item in items:                       # the same product twice in a cart counts once
        qty[item.product_id] = qty.get(item.product_id, 0) + item.quantity
    return qty


class PaymentEvent(BaseModel):
    provider_ref: str = Field(min_length=4, max_length=100)
    order_id: int
    amount_usd: Decimal = Field(ge=0, decimal_places=2)
    status: str = Field(pattern="^(succeeded|failed)$")


class TrackingEvent(BaseModel):
    status: str = Field(examples=["shipped_from_blr"])
    location: str = Field(min_length=2, max_length=200, examples=["Bengaluru air cargo hub"])


class NewSeller(BaseModel):
    name: str = Field(min_length=2, max_length=100, examples=["Jayanagar Sweet Mane"])
    area: str = Field(min_length=2, max_length=60, examples=["Jayanagar"], description="Bengaluru locality")
    specialty: str = Field(min_length=2, max_length=200)
    contact_email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    bank_ifsc: str = Field(pattern=r"^[A-Za-z]{4}0[A-Za-z0-9]{6}$", examples=["SBIN0001234"])
    bank_account: str = Field(pattern=r"^[0-9]{9,18}$", description="Only the last 4 digits are stored")


class NewProduct(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    category: str = Field(examples=["sweets_snacks"])
    description: str = Field("", max_length=500)
    price_inr: Decimal = Field(gt=0, decimal_places=2)
    weight_g: int = Field(gt=0, le=20000)
    shelf_life_days: int | None = Field(None, gt=0)
    stock: int = Field(0, ge=0)


class ProductUpdate(BaseModel):
    price_inr: Decimal | None = Field(None, gt=0, decimal_places=2)
    add_stock: int = Field(0, description="Change in stock, e.g. 50 after a new batch or -2 for damaged items")
    active: bool | None = None
    description: str | None = Field(None, max_length=500)


class PayoutPaid(BaseModel):
    reference: str = Field(min_length=6, max_length=40, examples=["SBIN426117458362"],
                           description="Bank transfer reference (e.g. NEFT UTR)")


def current_seller(x_seller_key: str | None = Header(None), con=Depends(get_con)) -> dict:
    try:
        return sellers.seller_for_key(con, x_seller_key)
    except sellers.Unauthorized as e:
        raise HTTPException(401, str(e)) from e


def require_admin(x_admin_key: str | None = Header(None)) -> None:
    if not sellers.is_admin(x_admin_key):
        raise HTTPException(403, "admin key required")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/destinations")
def list_destinations(con=Depends(get_con)) -> list[dict]:
    return [d.__dict__ for d in db.destinations(con).values()]


@app.get("/products")
def list_products(category: str | None = None, area: str | None = None,
                  q: str | None = Query(None, description="Search name and description"),
                  max_price_inr: Decimal | None = None, con=Depends(get_con)) -> list[dict]:
    return db.list_products(con, category, area, q, max_price_inr)


@app.post("/quotes")
def create_quote(req: QuoteRequest, con=Depends(get_con)) -> dict:
    dests = db.destinations(con)
    dest = dests.get(req.destination.upper())
    if dest is None:
        raise HTTPException(400, f"we deliver to {', '.join(sorted(dests))}; got {req.destination!r}")
    qty = merge_quantities(req.items)
    products = db.products_by_id(con, list(qty))
    missing = sorted(set(qty) - set(products))
    if missing:
        raise HTTPException(404, f"unknown product(s): {missing}")
    try:
        q = quote([(products[pid], n) for pid, n in qty.items()], dest, db.FX_INR_PER_USD,
                  db.rate_card(con), db.duty_rates(con))
    except QuoteError as e:
        raise HTTPException(422, str(e)) from e
    return {**q.__dict__, "delivery_days": {"min": q.delivery_days[0], "max": q.delivery_days[1]}}


@app.post("/customers", status_code=201)
def create_customer(req: NewCustomer, con=Depends(get_con)) -> dict:
    dest = req.destination.upper()
    if dest not in db.destinations(con):
        raise HTTPException(400, f"we don't deliver to {req.destination!r} yet")
    try:
        return db.create_customer(con, req.email, req.full_name.strip(), dest, req.zip)
    except psycopg.errors.UniqueViolation as e:
        raise HTTPException(409, "an account with this email already exists") from e
    except psycopg.errors.CheckViolation as e:
        raise HTTPException(422, e.diag.message_primary) from e


@app.get("/customers/{customer_id}")
def get_customer(customer_id: int, con=Depends(get_con)) -> dict:
    customer = db.get_customer(con, customer_id)
    if customer is None:
        raise HTTPException(404, "customer not found")
    return customer


@app.post("/orders", status_code=201)
def place_order(req: NewOrder, response: Response, con=Depends(get_con)) -> dict:
    """Place an order at today's prices and exchange rate. Retrying with the same idempotency_key is safe."""
    try:
        order_id, created = db.place_order(con, req.customer_id, merge_quantities(req.items), req.idempotency_key)
    except db.NotFound as e:
        raise HTTPException(404, str(e)) from e
    except db.OutOfStock as e:
        raise HTTPException(409, {"message": "not enough stock", "items": e.short}) from e
    except QuoteError as e:
        raise HTTPException(422, str(e)) from e
    if not created:
        response.status_code = 200
    return db.get_order(con, order_id)


@app.get("/orders/{order_id}")
def get_order(order_id: int, con=Depends(get_con)) -> dict:
    order = db.get_order(con, order_id)
    if order is None:
        raise HTTPException(404, "order not found")
    return order


@app.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, con=Depends(get_con)) -> dict:
    try:
        db.cancel_order(con, order_id)
    except db.NotFound as e:
        raise HTTPException(404, str(e)) from e
    except db.CannotCancel as e:
        raise HTTPException(409, str(e)) from e
    return db.get_order(con, order_id)


@app.get("/customers/{customer_id}/orders")
def customer_orders(customer_id: int, con=Depends(get_con)) -> list[dict]:
    if db.get_customer(con, customer_id) is None:
        raise HTTPException(404, "customer not found")
    return db.customer_orders(con, customer_id)


@app.post("/webhooks/payments")
async def payment_webhook(request: Request, signature: str | None = Header(None, alias=payments.SIGNATURE_HEADER),
                          con=Depends(get_con)) -> dict:
    """Called by the payment provider. Signed with HMAC-SHA256; safe to deliver more than once."""
    body = await request.body()
    if not payments.signature_ok(body, signature):
        raise HTTPException(401, "invalid signature")
    try:
        event = PaymentEvent.model_validate_json(body)
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False)) from e
    try:
        result = payments.record_payment(con, event.order_id, event.provider_ref, event.amount_usd, event.status)
    except db.NotFound as e:
        raise HTTPException(404, str(e)) from e
    except payments.AmountMismatch as e:
        raise HTTPException(422, str(e)) from e
    return {"result": result}


@app.post("/orders/{order_id}/events")
def add_tracking_event(order_id: int, ev: TrackingEvent, con=Depends(get_con)) -> dict:
    """For the shop, the courier and customs updates: move the order to its next step."""
    if ev.status not in db.JOURNEY:
        raise HTTPException(422, f"status must be one of {db.JOURNEY}")
    try:
        db.advance_order(con, order_id, ev.status, ev.location)
    except db.NotFound as e:
        raise HTTPException(404, str(e)) from e
    except db.BadTransition as e:
        raise HTTPException(409, str(e)) from e
    return db.tracking(con, order_id)


@app.get("/orders/{order_id}/tracking")
def get_tracking(order_id: int, con=Depends(get_con)) -> dict:
    t = db.tracking(con, order_id)
    if t is None:
        raise HTTPException(404, "order not found")
    return t


@app.post("/sellers", status_code=201)
def register_seller(req: NewSeller, con=Depends(get_con)) -> dict:
    """A Bengaluru shop signs up. The API key is returned once; products stay hidden until staff verify the shop."""
    try:
        seller, key = sellers.create_seller(con, req.name.strip(), req.area.strip(), req.specialty.strip(),
                                            req.contact_email, req.bank_ifsc, req.bank_account)
    except sellers.Duplicate as e:
        raise HTTPException(409, str(e)) from e
    return {**seller, "api_key": key, "note": "store this key now; it can't be shown again"}


@app.get("/sellers/me")
def seller_profile(seller=Depends(current_seller)) -> dict:
    return seller


@app.get("/admin/sellers/pending", dependencies=[Depends(require_admin)])
def pending_sellers(con=Depends(get_con)) -> list[dict]:
    return sellers.pending_sellers(con)


@app.post("/admin/sellers/{seller_id}/verify", dependencies=[Depends(require_admin)])
def verify_seller(seller_id: int, con=Depends(get_con)) -> dict:
    row = sellers.verify_seller(con, seller_id)
    if row is None:
        raise HTTPException(404, "seller not found")
    return row


@app.get("/sellers/me/products")
def seller_products(seller=Depends(current_seller), con=Depends(get_con)) -> list[dict]:
    """The shop's own products, including inactive ones, with low-stock flags."""
    return inventory.my_products(con, seller["seller_id"])


@app.post("/sellers/me/products", status_code=201)
def seller_add_product(req: NewProduct, seller=Depends(current_seller), con=Depends(get_con)) -> dict:
    try:
        return inventory.add_product(con, seller["seller_id"], **req.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.patch("/sellers/me/products/{product_id}")
def seller_update_product(product_id: int, req: ProductUpdate, seller=Depends(current_seller),
                          con=Depends(get_con)) -> dict:
    """New prices apply to new orders only; existing orders keep the price they were placed at."""
    try:
        return inventory.update_product(con, seller["seller_id"], product_id, **req.model_dump())
    except inventory.Forbidden as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.get("/sellers/me/orders")
def seller_orders(seller=Depends(current_seller), con=Depends(get_con)) -> list[dict]:
    """Paid orders with this shop's items still to pack, oldest first."""
    return inventory.orders_to_pack(con, seller["seller_id"])


@app.post("/sellers/me/orders/{order_id}/packed")
def seller_packed(order_id: int, seller=Depends(current_seller), con=Depends(get_con)) -> dict:
    try:
        return inventory.mark_packed(con, seller["seller_id"], seller["name"], order_id)
    except inventory.Forbidden as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/sellers/me/earnings")
def seller_earnings(seller=Depends(current_seller), con=Depends(get_con)) -> dict:
    """Delivered orders not paid out yet, and the amount of the next payout after commission."""
    return payouts.earnings(con, seller["seller_id"])


@app.get("/sellers/me/payouts")
def seller_payouts(seller=Depends(current_seller), con=Depends(get_con)) -> list[dict]:
    return payouts.history(con, seller["seller_id"])


@app.post("/admin/payouts/run", dependencies=[Depends(require_admin)])
def run_payouts(con=Depends(get_con)) -> list[dict]:
    """Create a pending payout for every shop with unpaid delivered orders. Running it again pays nothing twice."""
    return payouts.run_payouts(con)


@app.post("/admin/payouts/{payout_id}/paid", dependencies=[Depends(require_admin)])
def payout_paid(payout_id: int, req: PayoutPaid, con=Depends(get_con)) -> dict:
    try:
        row = payouts.mark_paid(con, payout_id, req.reference)
    except psycopg.errors.UniqueViolation as e:
        raise HTTPException(409, "this bank reference is already recorded on another payout") from e
    if row is None:
        raise HTTPException(409, "payout not found or already paid")
    return row


INSIGHT_ORDER = {"popular_items": "city, rank_in_city, product", "delivery_times": "city",
                 "seller_revenue": "month, seller", "festival_demand": "festival, uplift DESC"}


def insight(con, view: str, where: str = "", params: tuple = ()) -> list[dict]:
    return con.execute(f"SELECT * FROM insights.{view} {where} ORDER BY {INSIGHT_ORDER[view]}", params).fetchall()


@app.get("/insights/popular-items", dependencies=[Depends(require_admin)])
def popular_items(city: str | None = None, top: int = Query(10, ge=1, le=100), con=Depends(get_con)) -> list[dict]:
    """Best sellers per city by units (cancelled orders excluded)."""
    return insight(con, "popular_items", "WHERE rank_in_city <= %s AND (%s::text IS NULL OR city ILIKE %s)",
                   (top, city, city))


@app.get("/insights/delivery-times", dependencies=[Depends(require_admin)])
def delivery_times(con=Depends(get_con)) -> list[dict]:
    """Paid-to-delivered days (p50, p90), share delivered within the promised window, and time in US customs."""
    return insight(con, "delivery_times")


@app.get("/insights/festival-demand", dependencies=[Depends(require_admin)])
def festival_demand(festival: str | None = None, con=Depends(get_con)) -> list[dict]:
    """Units per day in the two weeks before each festival vs. normal days, by category."""
    return insight(con, "festival_demand", "WHERE %s::text IS NULL OR festival ILIKE %s", (festival, festival))


@app.get("/insights/seller-revenue", dependencies=[Depends(require_admin)])
def seller_revenue(con=Depends(get_con)) -> list[dict]:
    return insight(con, "seller_revenue")


@app.get("/sellers/me/revenue")
def my_revenue(seller=Depends(current_seller), con=Depends(get_con)) -> list[dict]:
    """The shop's own monthly orders, units and revenue in INR."""
    return insight(con, "seller_revenue", "WHERE seller = %s", (seller["name"],))


# The storefront (English and Kannada) is served from the same app. Mounted last, so API routes match first.
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="storefront")
