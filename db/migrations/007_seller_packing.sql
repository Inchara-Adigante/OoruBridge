-- 007 Packing: an order can contain items from several shops. Each shop marks its part packed;
-- the order moves to 'packed' when the last shop does.

CREATE TABLE shop.seller_packing (
    order_id   bigint      NOT NULL REFERENCES shop.orders ON DELETE CASCADE,
    seller_id  bigint      NOT NULL REFERENCES shop.sellers,
    packed_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (order_id, seller_id)
);
COMMENT ON TABLE shop.seller_packing IS 'Which shops have packed their items of an order';
