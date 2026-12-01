-- 006 Seller accounts: onboarding, verification and API keys.
-- Only a SHA-256 of each API key is stored; the key itself is shown once at sign-up.
-- For payouts we keep the bank IFSC and the last 4 digits of the account, never the full account number.

ALTER TABLE shop.sellers
    ADD COLUMN contact_email   citext,
    ADD COLUMN api_key_hash    text UNIQUE,
    ADD COLUMN bank_ifsc       text CHECK (bank_ifsc ~ '^[A-Z]{4}0[A-Z0-9]{6}$'),
    ADD COLUMN bank_last4      text CHECK (bank_last4 ~ '^[0-9]{4}$'),
    ADD COLUMN commission_pct  numeric(4,2) NOT NULL DEFAULT 10 CHECK (commission_pct BETWEEN 0 AND 50),
    ADD COLUMN verified_at     timestamptz;
COMMENT ON COLUMN shop.sellers.api_key_hash IS 'SHA-256 of the seller API key (the key is never stored)';
COMMENT ON COLUMN shop.sellers.commission_pct IS 'OoruBridge commission on the item value; the rest is paid out in INR';

ALTER TABLE shop.sellers ALTER COLUMN verified SET DEFAULT false;
UPDATE shop.sellers SET verified_at = joined_at WHERE verified;
ALTER TABLE shop.sellers ADD CONSTRAINT sellers_verified_at CHECK (verified = (verified_at IS NOT NULL));
