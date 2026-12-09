"""Treasury timing in payables: when and how each invoice is paid (decision 0067).

Ara (2026-12-09): maximize cards, lines of credit and interest-bearing accounts; earn rewards
and interest; never pay interest, late fees or finance charges. The platform pays each invoice
on the last bank day that costs nothing, takes an early-pay discount where it is worth more
than the cash earns, and recommends a card only where the vendor takes one with no surcharge
and a card program is connected.

- payables.vendor_terms: the early-pay discount (percent and days), whether the vendor takes
  a card, and its card surcharge.
- payables.origination: what the property's cash earns, the card reward, and the card program
  (none until the Principal authorizes one).
- payables.payment_bill.discount: the discount taken on each invoice; the payment carries the
  net amount, and the books credit Purchase discounts at issue.

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-09
"""

from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
    ALTER TABLE payables.vendor_terms
        ADD COLUMN discount_pct numeric(5, 3) CHECK (discount_pct > 0 AND discount_pct < 10),
        ADD COLUMN discount_days smallint CHECK (discount_days >= 0),
        ADD COLUMN accepts_card boolean NOT NULL DEFAULT false,
        ADD COLUMN card_surcharge_pct numeric(5, 3) NOT NULL DEFAULT 0
            CHECK (card_surcharge_pct >= 0 AND card_surcharge_pct < 10),
        ADD CONSTRAINT vendor_terms_discount_whole
            CHECK ((discount_pct IS NULL) = (discount_days IS NULL)),
        ADD CONSTRAINT vendor_terms_discount_inside_terms
            CHECK (discount_days IS NULL OR discount_days < net_days);
    COMMENT ON COLUMN payables.vendor_terms.discount_pct IS
        'Early-pay discount, e.g. 2 for 2/10 net 30. Taken only when its annualized value is '
        'above the property''s cash yield.';

    ALTER TABLE payables.origination
        ADD COLUMN cash_yield_pct numeric(5, 3) NOT NULL DEFAULT 0
            CHECK (cash_yield_pct >= 0 AND cash_yield_pct < 25),
        ADD COLUMN card_reward_pct numeric(5, 3) NOT NULL DEFAULT 0
            CHECK (card_reward_pct >= 0 AND card_reward_pct < 10),
        ADD COLUMN card_program text CHECK (card_program IS NULL OR btrim(card_program) <> '');
    COMMENT ON COLUMN payables.origination.card_program IS
        'The card program invoices may be paid through. Null until the Principal authorizes '
        'one after its D16 §03 evaluation; until then every payment goes by ACH.';

    ALTER TABLE payables.payment_bill
        ADD COLUMN discount numeric(12, 2) NOT NULL DEFAULT 0
            CHECK (discount >= 0 AND discount < amount);
    COMMENT ON COLUMN payables.payment_bill.amount IS
        'The invoice amount this payment settles, before any discount.';
    """
    )


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
