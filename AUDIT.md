# Repository Audit

## Existing architecture

- FastAPI application with a combined lifespan in `app/main.py`.
- Motor-based asynchronous MongoDB access in `app/database.py`.
- Existing finance domain: transactions, statement imports, categories, balances, notification jobs, and analytics.
- API-key authentication for the existing personal-finance dashboard.
- Telegram webhook and bot command implementation in `bot.py` and `app/main.py`.
- React 19 + Vite dashboard in `frontend/`.
- Python and frontend test suites are currently passing (72 backend tests and 4 frontend tests).

## Current MongoDB collections

The existing database includes finance collections such as `transactions`, `verified_balances`, `statement_imports`, `notification_logs`, `transaction_events`, `transaction_categories`, and `monthly_summaries`.

## Compatibility findings

- The existing FastAPI, Motor, Telegram webhook, logging, and test infrastructure are reusable.
- The existing API-key mechanism is appropriate only for the existing finance/admin tooling; it is not suitable for Telegram customer identity.
- Existing finance models and routes are unrelated to fashion commerce and will be preserved rather than deleted or migrated.
- No production fashion models, checkout, stock reservation, payment provider, or Telegram Mini App customer session currently exist.
- No merchant ABA credentials or an approved provider contract are present.

## Migration safety

- No existing collection is dropped or rewritten.
- Fashion collections are added separately under the existing database.
- Existing MongoDB data remains available and unchanged.
- Destructive migrations require a separate reviewed, backed-up rollout.

## Implementation phases

1. Commerce schemas, indexes, Telegram customer auth, and modular commerce routes.
2. Cart, checkout, coupon, inventory, order isolation, and idempotency.
3. Premium dark React Telegram storefront and English/Khmer UI.
4. Admin API/dashboard and Telegram admin authorization.
5. Payment abstraction, COD, documentation, tests, and deployment verification.
