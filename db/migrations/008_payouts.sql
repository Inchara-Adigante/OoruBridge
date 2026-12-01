-- 008 Seller payouts in INR. Shops earn on delivered orders, minus OoruBridge's commission.
-- payout_lines has one row per (order, shop): its primary key makes paying the same share twice impossible.

CREATE TYPE shop.payout_status AS ENUM ('pending', 'paid');

CREATE TABLE shop.payouts (
    payout_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    seller_id       bigint             NOT NULL REFERENCES shop.sellers,
    gross_inr       numeric(12,2)      NOT NULL CHECK (gross_inr >= 0),
    commission_inr  numeric(12,2)      NOT NULL CHECK (commission_inr >= 0),
    amount_inr      numeric(12,2)      NOT NULL,
    order_count     integer            NOT NULL CHECK (order_count > 0),
    status          shop.payout_status NOT NULL DEFAULT 'pending',
    reference       text UNIQUE,                       -- bank transfer reference (e.g. NEFT UTR)
    created_at      timestamptz        NOT NULL DEFAULT now(),
    paid_at         timestamptz,
    CHECK (amount_inr = gross_inr - commission_inr),
    CHECK ((status = 'paid') = (paid_at IS NOT NULL AND reference IS NOT NULL))
);
COMMENT ON TABLE shop.payouts IS 'Money sent to a shop for a batch of delivered orders';

CREATE TABLE shop.payout_lines (
    order_id   bigint        NOT NULL REFERENCES shop.orders,
    seller_id  bigint        NOT NULL REFERENCES shop.sellers,
    payout_id  bigint        NOT NULL REFERENCES shop.payouts,
    gross_inr  numeric(12,2) NOT NULL CHECK (gross_inr >= 0),
    PRIMARY KEY (order_id, seller_id)
);
COMMENT ON TABLE shop.payout_lines IS 'Which shop''s share of which order a payout covers (each share is paid at most once)';
CREATE INDEX payout_lines_payout ON shop.payout_lines (payout_id);
