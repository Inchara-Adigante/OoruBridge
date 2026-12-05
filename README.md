# OoruBridge

[![CI](https://github.com/Inchara-Adigante/OoruBridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Inchara-Adigante/OoruBridge/actions/workflows/ci.yml)

**Shop from Bengaluru, delivered to San Jose and Denver.**

*Ooru* (ಊರು) means hometown in Kannada. OoruBridge connects Bengaluru's neighbourhood shops (the sweet house in
Malleshwaram, the masala mill in Basavanagudi, the silk centre in Chickpet) with people in the US who miss them.
Customers see one honest, all-in price in dollars before they order: item cost, international shipping, estimated
import duty and fees, plus a delivery window and a warning if something perishable might not survive the trip.

> **Status:** stages 0–6 are done. Customers shop in English or Kannada, see one all-in price, order without
> overselling, pay through a signed webhook and follow their parcel to the door. Shops manage their own catalog,
> packing and INR payouts. Staff verify shops and follow the business on a dashboard fed by an
> hourly, quality-checked pipeline into a DuckDB warehouse, scheduled with Airflow.

![OoruBridge storefront](docs/images/storefront-en.png)

## Storefront

Served by the same app at `http://localhost:8000`. Browse by category or search, pick San Jose or Denver, and the
cart shows the all-in price (items, air shipping by weight, estimated duty, fee) and the delivery window as you go,
with a warning when something perishable might not survive the trip. Checkout creates the account and places the
order with an idempotency key, so a double click or a retry after a network error can't create two orders. Tracking
shows each step from the Bengaluru shop to the door, with an estimated delivery window.

**English and ಕನ್ನಡ.** Every text, category, order status and city name exists in both languages
([i18n.json](oorubridge/static/i18n.json)); dates are shown in the chosen language, and the choice is remembered.
Tests check that every key is translated, that the Kannada strings really are Kannada script, and that placeholders
match. Product names and seller-entered text stay as the shop wrote them.

| Kannada, dark mode | Tracking in Kannada | Phone |
|---|---|---|
| ![Storefront in Kannada](docs/images/storefront-kn-dark.png) | ![Tracking in Kannada](docs/images/tracking-kn.png) | ![Phone](docs/images/storefront-kn-mobile.png) |

Plain HTML, CSS and JavaScript, no build step. Light and dark themes, keyboard-friendly, no horizontal scrolling
on phones.

## How it works

```mermaid
flowchart LR
    S["Bengaluru shops<br/>Malleshwaram · Basavanagudi<br/>Chickpet · Gandhi Bazaar"] -->|catalog in INR| DB[("PostgreSQL<br/>sellers · products<br/>rate cards · orders")]
    C["Customer in<br/>San Jose or Denver"] -->|cart| API["OoruBridge API<br/>(FastAPI)"]
    API --> DB
    API -->|"all-in quote in USD:<br/>items + shipping + duty + fee"| C
    API -.->|next| O["Orders, payments<br/>and tracking<br/>BLR → US customs → door"]
```

## The quote

For each cart the API returns:

| Part | How it's calculated |
|---|---|
| Items | Prices in rupees, converted at the current exchange rate |
| Shipping | Air courier rate card by parcel weight (items + packaging), plus a destination surcharge |
| Duty | Estimated US import duty by product category (sweets, spices, textiles, books...) |
| Service fee | 5% of the item value |
| Delivery | 6–9 days to San Jose, 7–10 days to Denver |
| Warnings | Perishables whose shelf life is too short for the trip; parcels over the 20 kg limit |

Example: one Mysore silk saree and two packs of chiroti to San Jose:

```bash
curl -X POST localhost:8000/quotes -H 'content-type: application/json' \
  -d '{"destination": "SJC", "items": [{"product_id": 7, "quantity": 1}, {"product_id": 2, "quantity": 2}]}'
```
```json
{
  "subtotal_inr": "15260.00", "subtotal_usd": "181.67",
  "shipping_usd": "42.00", "duty_usd": "21.62", "service_fee_usd": "9.08",
  "total_usd": "254.37",
  "delivery_days": {"min": 6, "max": 9},
  "warnings": ["Chiroti (12 pieces) keeps 7 days; delivery to San Jose takes up to 9 days, so it may arrive close to or past its best-before date"]
}
```

All amounts use `Decimal` and are rounded per line, so the parts always add up to the total (also enforced by a
`CHECK` constraint on orders).

> Exchange rate, shipping rates and duty percentages in this repo are **sample values for development**, not
> customs or shipping advice. US import rules for personal shipments change; production would load them from the
> carrier and current customs guidance.

## API

| Endpoint | What it does |
|---|---|
| `GET /products?category=&area=&q=&max_price_inr=` | Browse the catalog by category, Bengaluru area, search text or price |
| `GET /destinations` | Cities we deliver to, with delivery windows |
| `POST /quotes` | All-in landed cost for a cart |
| `POST /customers` · `GET /customers/{id}` | Sign up; the ZIP code must be in the chosen delivery area |
| `POST /orders` | Checkout at today's prices and exchange rate; send an `idempotency_key` to retry safely |
| `GET /orders/{id}` | Order with items, totals and its tracking timeline |
| `POST /orders/{id}/cancel` | Cancel before the parcel is packed; stock goes back to the shop |
| `GET /customers/{id}/orders` | Order history, newest first |
| `POST /webhooks/payments` | Payment provider callback: signed with HMAC-SHA256, safe to deliver twice |
| `POST /orders/{id}/events` | Shop, courier or customs moves the order to its next step |
| `GET /orders/{id}/tracking` | Where the parcel is, progress, and estimated delivery dates |
| `POST /sellers` | A Bengaluru shop signs up and gets its API key (shown once) |
| `GET /sellers/me` | The shop's profile (header `X-Seller-Key`) |
| `GET /admin/sellers/pending` · `POST /admin/sellers/{id}/verify` | Staff verify new shops (header `X-Admin-Key`) |
| `GET/POST /sellers/me/products` · `PATCH /sellers/me/products/{id}` | A shop's own catalog: add products, change prices, adjust stock (+/−), deactivate |
| `GET /sellers/me/orders` · `POST /sellers/me/orders/{id}/packed` | Paid orders the shop still has to pack; mark its part packed |
| `GET /sellers/me/earnings` · `GET /sellers/me/payouts` | What the next payout will be, and past payouts |
| `POST /admin/payouts/run` · `POST /admin/payouts/{id}/paid` | Staff create payouts and record the bank transfer reference |
| `GET /insights/popular-items` · `/delivery-times` · `/festival-demand` · `/seller-revenue` | Staff analytics (header `X-Admin-Key`) |
| `GET /sellers/me/revenue` | A shop's own monthly orders, units and revenue |
| `GET /health` | Health check |

Interactive docs at `http://localhost:8000/docs`.

## Checkout guarantees

| Guarantee | How |
|---|---|
| A shop's stock is never oversold, even when many people order the last item at the same moment | Product rows are locked `FOR UPDATE` during checkout; tested with 20 concurrent shoppers for 5 jars: exactly 5 orders |
| No deadlocks between checkouts | Every checkout and cancellation locks products in the same order (by id) |
| An order never changes after it's placed | Prices and the INR/USD rate are copied into the order; totals must add up (`CHECK` constraint) |
| A retried "Place order" never creates a second order | Optional idempotency key, unique per customer; two simultaneous retries also return the same order |
| We only accept orders we can deliver | The customer's ZIP code must start with a prefix of their delivery area (San Jose 950/951, Denver 800–802) |
| A failed checkout leaves nothing behind | Everything happens in one transaction: out of stock means no order, no stock change |

## Sellers

New shops sign up themselves and receive an API key once; only its SHA-256 is stored, so a database leak doesn't
expose keys. A shop's products stay hidden from customers (catalog, quotes and checkout) until OoruBridge staff verify
the shop. For payouts we store the bank IFSC and the last 4 digits of the account, never the full account number.

- **Stock changes are deltas** ("+50 made today", "−2 damaged"), never "set to 50": a delta can't overwrite a sale
  that happened a millisecond earlier. Tested with 19 checkouts and 5 restocks at the same moment.
- **New prices apply to new orders only**; orders keep the price they were placed at.
- **One order, several shops.** Each shop sees only its own items to pack and marks its part done; the order moves
  to *packed* in the same transaction as the last shop's confirmation.
- **Payouts in INR.** A shop earns its items' value (at the order's frozen price) once the order is *delivered*,
  minus OoruBridge's commission (10% by default, set per shop). A payout run gathers each shop's unpaid shares;
  every (order, shop) share can be in only one payout (primary key), parallel runs are serialized per shop, and the
  bank reference is unique, so one transfer can't be recorded twice.

## Insights

Analytics views in the `insights` schema answer the questions the team and the shops ask. To see them with data,
simulate a year of orders (demand shaped by the Bengaluru festival calendar, every order with a full delivery
timeline) and write the report:

```bash
python scripts/migrate.py --reset --seed && python -m oorubridge.simulate && python scripts/insights_report.py
```

Highlights from [docs/insights.md](docs/insights.md) (simulated data):

| Question | Answer |
|---|---|
| Does the festival calendar matter? | In the two weeks before **Deepavali**, sweets sell **3.4×** and sarees **3.2×** their normal daily volume; Ugadi lifts spices 1.5× |
| Are we delivering on time? | **96%** within the promised window; median 5.8 days to San Jose, 6.8 to Denver (US customs takes ~1 day longer for Denver parcels via Chicago) |
| What sells? | Malleshwaram sweets are the top 3 in both cities; filter coffee is 4th |
| Who earns the most? | Chickpet Silk Centre: ₹97.9 lakh from 622 orders (₹15,732 an order), against ₹787 an order for sweets |

## Analytics pipeline

The shop database is built for orders, not analysis. `python -m oorubridge.pipeline` copies what changed into a
DuckDB warehouse with a star schema, in about a second:

```mermaid
flowchart LR
    PG[("PostgreSQL<br/>shop")] -->|"incremental extract<br/>(events after the watermark)"| LAKE[("Parquet lake<br/>lake/raw/run=…")]
    LAKE -->|"upsert by key<br/>one transaction"| WH[("DuckDB warehouse<br/>star schema")]
    WH --> DQ{"9 quality checks<br/>+ reconciliation"}
    DQ -->|pass: commit, move watermark| MARTS["marts: revenue, category × city,<br/>delivery SLA, shops, festivals, repeat buyers"]
    DQ -->|fail: roll back, delete the run's files| RETRY["next run retries<br/>the same changes"]
```

- **Incremental.** Shipment events are an append-only change log, so a run takes the orders created or touched since
  the last watermark (with all their events) and snapshots the small dimension tables. The watermark trails "now" by
  5 minutes and the load upserts by key, so a transaction that commits late is picked up next time and nothing is
  counted twice.
- **Quality gates.** Totals add up, every order has items, keys resolve, statuses match the latest event, delivered
  orders have a delivery time, and the warehouse has exactly as many orders as the shop. Any failure rolls the load
  back and keeps the watermark, so the next run retries.
- **Tested:** two incremental loads (with new orders and orders moving forward in between) produce **exactly the
  same tables as a full rebuild**, row by row in both directions; a failing check leaves the warehouse untouched;
  re-running changes nothing.
- **No personal data.** Customers are kept as city and ZIP prefix only; no names, emails or full ZIP codes.

On the simulated year (4,491 orders, 30,652 events) a full rebuild takes 0.6 s; the marts reproduce the insights
above exactly (96% on time, Deepavali sweets 3.4×), a cross-check between the two implementations.

## Insights dashboard

`streamlit run dashboard/app.py` opens a dashboard for staff that reads **only the warehouse** (read-only), never the
shop database, so analysis can't slow down checkout:

![Insights dashboard](docs/images/dashboard.png)

- **Headline numbers:** revenue, orders, average order, share delivered on time, median delivery time.
- **Revenue by week** for each city, with the four festivals marked: the Deepavali peak is easy to see.
- **What sells where** (units by category and city) and **festival demand** (how much more of each category sells in
  the two weeks before each festival).
- **Delivery promise** per city and the **shops** ranked by sales, with their earnings in lakh rupees.
- **Pipeline health:** when the last run finished, how many checks passed, and recent runs.
- Filter by city and date range. Tested headlessly with Streamlit's `AppTest`: every section renders, and the
  numbers match the warehouse before and after filtering.

## Orchestration

The jobs around the pipeline are plain functions in `oorubridge/orchestrate.py`, so they run the same from Airflow,
cron or a terminal (`make pipeline`); a non-zero exit status means something needs attention.

```mermaid
flowchart LR
    L["load<br/>extract → lake → upsert → checks"] --> F{"freshness<br/>last run recent?<br/>nothing missed?"}
    L --> P["prune lake<br/>runs older than 14 days,<br/>keeps the latest full run"]
```

| DAG | Schedule | What it does |
|---|---|---|
| `oorubridge_analytics_hourly` | every hour | incremental load, freshness check, lake clean-up |
| `oorubridge_analytics_weekly_rebuild` | Sunday 02:00 UTC | the same with a full rebuild |

- **One run at a time** (`max_active_runs=1`, no catch-up): each load starts from the last run's watermark.
- **Retries with backoff** on the load (2 retries, 2 → 15 minutes). A failed quality check leaves the watermark where
  it was, so a retry loads exactly the same changes. The freshness check never retries: a stale warehouse is
  something to alert on.
- **Freshness** fails if the last successful run is older than 2 hours, or if the shop has orders that changed more
  than 2 hours ago and still aren't in the warehouse.
- **Tested:** the jobs against a real database (fresh, stale, missed changes, clean-up, exit codes); the DAGs import in
  real Airflow 2.10 in their own CI job and are wired as above. Both DAGs also ran end to end with `airflow dags test`.

## Payments and tracking

```mermaid
stateDiagram-v2
    direction LR
    [*] --> placed
    placed --> paid : signed payment webhook
    paid --> packed : shop
    packed --> shipped_from_blr : Bengaluru air cargo
    shipped_from_blr --> in_us_customs
    in_us_customs --> out_for_delivery
    out_for_delivery --> delivered
    placed --> cancelled
    paid --> cancelled : payment flagged for refund
```

- **Payments:** the provider's webhook must carry a valid HMAC-SHA256 signature. Each event is stored once (by its
  provider reference), so retries never double-count. The amount must equal the order total. Money that arrives for
  a cancelled or already-paid order is kept and flagged for refund, never silently lost.
- **Tracking:** an order moves forward one step at a time. A database trigger enforces it, so no client can skip or
  reverse a step, and cancelling is only possible before the parcel is packed. Once it leaves Bengaluru, the tracking
  page shows an estimated delivery window (6–9 days to San Jose, 7–10 to Denver).

## Run it

Requirements: Python 3.11+ and PostgreSQL 16 (local, or `docker compose up -d`).

```bash
make venv            # virtualenv + dependencies
make setup           # create the database, apply migrations, load the sample catalog
make run             # storefront on http://localhost:8000, API docs on /docs
make test            # 73 tests: pricing, checkout and concurrency races, payments, tracking, sellers, payouts, insights, pipeline, storefront
```

With Docker's database, first run `export DATABASE_URL=postgresql://postgres:postgres@localhost:5432/oorubridge`.

## Project structure

```
OoruBridge/
├── oorubridge/
│   ├── pricing.py        landed-cost rules (pure functions, no database)
│   ├── db.py             queries, checkout, cancellation, tracking
│   ├── payments.py       signed, idempotent payment webhooks
│   ├── sellers.py        onboarding, hashed API keys, verification
│   ├── inventory.py      shops' own catalog, stock deltas, multi-shop packing
│   ├── payouts.py        INR payouts with commission, each share paid once
│   ├── simulate.py       a year of festival-shaped order history
│   ├── pipeline.py       PostgreSQL -> Parquet lake -> DuckDB warehouse, incremental, quality-gated
│   ├── orchestrate.py    scheduled jobs: load, freshness check, lake clean-up (CLI + used by the DAGs)
│   ├── static/           storefront: index.html, app.js, styles.css, i18n.json (English + Kannada)
│   └── api.py            FastAPI app (customers, sellers, staff) + storefront
├── dashboard/            app.py: Streamlit insights dashboard (reads the warehouse only)
├── dags/                 Airflow DAGs: hourly incremental load, weekly full rebuild
├── db/
│   ├── migrations/       001 schema · 002 ZIP rules · 003 idempotency · 004 payments · 005 status rules
│   │                     006 seller accounts · 007 packing · 008 payouts · 009 insights
│   └── seed/             sample Bengaluru shops and products
├── sql/                  warehouse.sql (star schema) · marts.sql
├── scripts/              migrate.py (once-only, checksummed; --seed) · insights_report.py
├── docs/                 insights.md, screenshots
├── tests/                81 tests across every feature · tests_airflow/ (DAG checks, own CI job)
└── docker-compose.yml · Makefile · .github/workflows/ci.yml
```

## Roadmap

| Stage | Scope | Status |
|---|---|---|
| **0. Setup** | Schema, sample catalog, landed-cost quote API, tests, CI | ✅ Done |
| **1. Orders** | Customers with delivery-area checks, checkout with prices and exchange rate frozen, stock that can't be oversold, safe retries, cancellation, order history | ✅ Done |
| **2. Payments & tracking** | Signed, idempotent payment webhooks; refunds flagged; step-by-step tracking enforced by the database, with delivery estimates | ✅ Done |
| **3. Seller tools** | Onboarding with hashed API keys and staff verification, own catalog and stock deltas, multi-shop packing, payouts in INR | ✅ Done |
| **4. Data & insights** | Insight views (best sellers per city, delivery performance, festival demand, shop revenue), staff and shop endpoints, a year of simulated history, generated report | ✅ Done |
| **5. Frontend** | Storefront in English and Kannada: catalog, live all-in cart, checkout, tracking; light/dark, phone-friendly | ✅ Done |
| **6. Data platform** | Incremental pipeline to a DuckDB star schema with quality gates, insights dashboard, Airflow orchestration with freshness checks | ✅ Done |

## Tech

Python, FastAPI, Pydantic, PostgreSQL 16 (PL/pgSQL triggers, advisory locks, analytics views), psycopg 3, DuckDB, Parquet (PyArrow), Streamlit, Altair, Apache Airflow, HTML/CSS/JavaScript, pytest, Docker, GitHub Actions.
