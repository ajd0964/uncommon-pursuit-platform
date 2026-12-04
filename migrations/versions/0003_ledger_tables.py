"""Ledger tables: python-accounting's schema, created in the ledger schema.

The DDL below was generated once from the forked library's SQLAlchemy metadata
(vendor/python-accounting at upstream b77367e) for PostgreSQL, and is frozen here so the
schema never changes underneath us when the library code does. A later change to the
library's models needs its own migration.

The library addresses its tables unqualified; the platform's ledger connections set
search_path to "ledger" (upp.ledger.ledger_engine), so they resolve here.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

DDL = """
CREATE TYPE status AS ENUM ('OPEN', 'ADJUSTING', 'CLOSED');

CREATE TYPE accounttype AS ENUM ('NON_CURRENT_ASSET', 'CONTRA_ASSET', 'INVENTORY', 'BANK', 'CURRENT_ASSET', 'RECEIVABLE', 'NON_CURRENT_LIABILITY', 'CONTROL', 'CURRENT_LIABILITY', 'PAYABLE', 'RECONCILIATION', 'EQUITY', 'OPERATING_REVENUE', 'OPERATING_EXPENSE', 'NON_OPERATING_REVENUE', 'DIRECT_EXPENSE', 'OVERHEAD_EXPENSE', 'OTHER_EXPENSE');

CREATE TYPE transactiontype AS ENUM ('CASH_SALE', 'CLIENT_INVOICE', 'CREDIT_NOTE', 'CLIENT_RECEIPT', 'CASH_PURCHASE', 'SUPPLIER_BILL', 'DEBIT_NOTE', 'SUPPLIER_PAYMENT', 'CONTRA_ENTRY', 'JOURNAL_ENTRY');

CREATE TYPE balancetransactions AS ENUM ('CLIENT_INVOICE', 'SUPPLIER_BILL', 'JOURNAL_ENTRY');

CREATE TYPE balancetype AS ENUM ('DEBIT', 'CREDIT');

CREATE TABLE recyclable (
	deleted_at TIMESTAMP WITHOUT TIME ZONE, 
	destroyed_at TIMESTAMP WITHOUT TIME ZONE, 
	recycled_type VARCHAR(255) NOT NULL, 
	id SERIAL NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE "user" (
	name VARCHAR(255) NOT NULL, 
	email VARCHAR(255) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	id SERIAL NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE currency (
	id INTEGER NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	code VARCHAR(3) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id)
);

CREATE TABLE recycled (
	recycled_id INTEGER NOT NULL, 
	restored_at TIMESTAMP WITHOUT TIME ZONE, 
	entity_id INTEGER NOT NULL, 
	id SERIAL NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(recycled_id) REFERENCES recyclable (id)
);

CREATE TABLE reporting_period (
	id INTEGER NOT NULL, 
	calendar_year INTEGER NOT NULL, 
	period_count INTEGER NOT NULL, 
	status status NOT NULL, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (calendar_year, entity_id), 
	UNIQUE (period_count, entity_id), 
	FOREIGN KEY(id) REFERENCES recyclable (id)
);

CREATE TABLE category (
	id INTEGER NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	category_account_type accounttype NOT NULL, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id)
);

CREATE TABLE entity (
	id INTEGER NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	multi_currency BOOLEAN NOT NULL, 
	mid_year_balances BOOLEAN NOT NULL, 
	year_start INTEGER NOT NULL, 
	locale VARCHAR(5) NOT NULL, 
	currency_id INTEGER, 
	reporting_period_id INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(currency_id) REFERENCES currency (id), 
	FOREIGN KEY(reporting_period_id) REFERENCES reporting_period (id)
);

CREATE TABLE account (
	id INTEGER NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	description VARCHAR(1000), 
	account_code INTEGER NOT NULL, 
	account_type accounttype NOT NULL, 
	currency_id INTEGER NOT NULL, 
	category_id INTEGER, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(currency_id) REFERENCES currency (id), 
	FOREIGN KEY(category_id) REFERENCES category (id)
);

CREATE TABLE transaction (
	id INTEGER NOT NULL, 
	transaction_date TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	transaction_no VARCHAR(255), 
	transaction_type transactiontype NOT NULL, 
	narration VARCHAR(1000) NOT NULL, 
	reference VARCHAR(255), 
	main_account_amount DECIMAL(13, 4) NOT NULL, 
	credited BOOLEAN NOT NULL, 
	compound BOOLEAN NOT NULL, 
	currency_id INTEGER NOT NULL, 
	account_id INTEGER NOT NULL, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (transaction_no, entity_id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(currency_id) REFERENCES currency (id), 
	FOREIGN KEY(account_id) REFERENCES account (id)
);

CREATE TABLE balance (
	id INTEGER NOT NULL, 
	transaction_date TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	reference VARCHAR(255), 
	transaction_no VARCHAR(255) NOT NULL, 
	transaction_type balancetransactions NOT NULL, 
	amount DECIMAL(13, 4) NOT NULL, 
	balance_type balancetype NOT NULL, 
	currency_id INTEGER NOT NULL, 
	account_id INTEGER NOT NULL, 
	reporting_period_id INTEGER NOT NULL, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(currency_id) REFERENCES currency (id), 
	FOREIGN KEY(account_id) REFERENCES account (id), 
	FOREIGN KEY(reporting_period_id) REFERENCES reporting_period (id)
);

CREATE TABLE tax (
	id INTEGER NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	code VARCHAR(5) NOT NULL, 
	rate DECIMAL(13, 4) NOT NULL, 
	account_id INTEGER, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(account_id) REFERENCES account (id)
);

CREATE TABLE line_item (
	id INTEGER NOT NULL, 
	narration VARCHAR(1000) NOT NULL, 
	quantity DECIMAL(13, 4) NOT NULL, 
	amount DECIMAL(13, 4) NOT NULL, 
	credited BOOLEAN NOT NULL, 
	tax_inclusive BOOLEAN NOT NULL, 
	account_id INTEGER NOT NULL, 
	transaction_id INTEGER, 
	tax_id INTEGER, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(account_id) REFERENCES account (id), 
	FOREIGN KEY(transaction_id) REFERENCES transaction (id), 
	FOREIGN KEY(tax_id) REFERENCES tax (id)
);

CREATE TABLE assignment (
	assignment_date TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	transaction_id INTEGER, 
	assigned_id INTEGER NOT NULL, 
	assigned_type VARCHAR(255) NOT NULL, 
	assigned_no VARCHAR(255) NOT NULL, 
	amount DECIMAL(13, 4) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	id SERIAL NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(transaction_id) REFERENCES transaction (id)
);

CREATE TABLE ledger (
	id INTEGER NOT NULL, 
	transaction_date TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	entry_type balancetype NOT NULL, 
	amount DECIMAL(13, 4) NOT NULL, 
	hash VARCHAR(500), 
	transaction_id INTEGER NOT NULL, 
	currency_id INTEGER NOT NULL, 
	post_account_id INTEGER NOT NULL, 
	folio_account_id INTEGER NOT NULL, 
	line_item_id INTEGER, 
	tax_id INTEGER, 
	entity_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(id) REFERENCES recyclable (id), 
	FOREIGN KEY(transaction_id) REFERENCES transaction (id) ON DELETE RESTRICT, 
	FOREIGN KEY(currency_id) REFERENCES currency (id) ON DELETE RESTRICT, 
	FOREIGN KEY(post_account_id) REFERENCES account (id) ON DELETE RESTRICT, 
	FOREIGN KEY(folio_account_id) REFERENCES account (id) ON DELETE RESTRICT, 
	FOREIGN KEY(line_item_id) REFERENCES line_item (id) ON DELETE RESTRICT, 
	FOREIGN KEY(tax_id) REFERENCES tax (id) ON DELETE RESTRICT
);

ALTER TABLE assignment ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE currency ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE recycled ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE account ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE ledger ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE transaction ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE line_item ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE category ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE tax ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE balance ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE "user" ADD FOREIGN KEY(entity_id) REFERENCES entity (id);

ALTER TABLE reporting_period ADD FOREIGN KEY(entity_id) REFERENCES entity (id);
"""


def upgrade() -> None:
    op.execute("SET LOCAL search_path TO ledger")
    op.execute(DDL)
    op.execute("SET LOCAL search_path TO DEFAULT")


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations.")
