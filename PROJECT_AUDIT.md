# All Fashion Project Audit

## Scope and preservation

This repository is an existing personal-finance application that has been extended with a Telegram Mini App storefront. The original finance APIs, collections, frontend, statement processing, and notification worker remain in place. No collection data is deleted or migrated. The repository `.env` was intentionally not opened or changed.

## Existing architecture

- Python 3.11+ FastAPI application; Motor is the asynchronous MongoDB driver.
- One combined FastAPI lifespan initializes Mongo indexes, the existing notification worker, and the optional Telegram bot.
- `bot.py` contains finance report commands and a partial store-admin command surface.
- Store/customer routes are mounted under `/api/v1` in `app/api/store.py`.
- Category and admin-management routes are mounted under `/api/admin` in `app/api/admin.py`.
- Existing finance endpoints and API-key authentication remain separate from Mini App signed sessions.
- The React/Vite storefront and backend are in the same repository.

## Dependencies and runtime

`requirements.txt` already includes FastAPI, Motor, Pydantic Settings, python-telegram-bot 21–22, pytest, and pytest-asyncio. No dependency replacement is needed. The configured database name defaults to `aba_money_tracker`, so fashion collections share the existing database but use separate collection names.

## Database observations

The existing schema is not the prompt's proposed single-document commerce schema:

- Products use bilingual names and base/sale price; variant stock is stored separately in `product_variants`.
- Orders use `PENDING`, `CONFIRMED`, `PROCESSING`, `SHIPPED`, `DELIVERED`, and `CANCELLED`; order items are snapshots.
- Payment records are separate and use provider/status fields.
- Categories are MongoDB-backed and slug-indexed.
- Admin identities are stored in `admins` using `telegram_id`, `role`, `permissions`, and `status`.
- Existing finance collections remain untouched.

Startup creates indexes but does not insert category seed data. The optional `scripts/seed_categories.py` is a separate manual action.

## Security and reliability findings

Addressed in this change:

- Store admin order and inventory operations now verify granular permissions; staff order reads and transitions are restricted to assigned orders.
- Order status changes use an expected-current-status filter and reject invalid/repeated transitions.
- Inventory adjustments use an atomic conditional increment and cannot reduce physical stock below reserved stock.
- Admin management and audit-log read APIs are available to Owner-authorized callers; only an Owner may create or grant the Owner role.
- Polling removes any previously registered webhook and uses a renewable MongoDB lease to keep multiple app instances from starting competing pollers.
- The payment transaction ID index excludes null/non-string values. Checkout no longer writes explicit null transaction IDs, which otherwise conflict with a unique sparse index.

Still incomplete:

- Store bot now lists recent orders with status callbacks, lists/searches products, reports stock/low-stock, lists customers, and reports all-time paid sales. It still lacks an interactive stock adjustment flow, date-bounded sales commands, and store notification delivery.
- Store-event notifications are not yet integrated with order/payment/stock changes. Existing notifications are for finance transactions.
- Payment verification endpoints and an ABA/PayWay adapter are not implemented. Manual verification must not be inferred from a customer screenshot.
- Several prompt-requested REST routes (product update/delete, payment verification, inventory listing, date-bounded sales reports, etc.) do not exist yet; see `API_COMPATIBILITY_REPORT.md`.
- True multi-document transaction boundaries for checkout, cancellation, and payment/order updates are not guaranteed on standalone MongoDB. Configure a replica set and implement/review transaction support before relying on all-or-nothing behavior.
- Startup index changes require a MongoDB user with index-management privileges.

## Verification

Baseline before this change: 88 tests passed.

After the changes: 95 tests passed. Telegram API and MongoDB integrations were mocked; no live provider, production webhook, or real database deployment was tested.

## Environment safety

`.env` remains ignored by Git and was not read. Use `.env.example` for variable names and keep actual credentials in the local environment or secret manager.
