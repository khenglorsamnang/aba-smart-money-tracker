# Implementation Plan and Status

This plan reflects the current repository and the changes completed in this pass. It is not a claim that every feature in the master prompt is production-ready.

| Phase | Current status | Remaining work |
| --- | --- | --- |
| Audit and compatibility | Complete for current code paths; see `PROJECT_AUDIT.md` and `API_COMPATIBILITY_REPORT.md`. | Re-audit after additional store functionality is added. |
| Commerce data and indexes | Partial: Existing collections are preserved; core indexes cover unique category/product/collection slugs, SKU, orders, coupon codes, and provider references. | Add migration checks for legacy duplicate values and transaction-backed multi-document writes. |
| RBAC | Partial: Owner/Manager/Staff permission checks, assigned-order restriction, owner-only admin management, audit reads, and a permission-aware dashboard are implemented. | Add audited staff assignment and broader endpoint authorization tests; review permission overrides and role lifecycle. |
| Telegram bot | Partial: order list/status callbacks, product search/list, stock summary, customer list, period-bounded sales, and low-stock views are implemented; polling/webhook lifecycle is guarded and updates are deduplicated. | Add interactive stock adjustment and deeper callback tests. |
| Notifications | Partial: an idempotent store-notification outbox now queues new-order, payment, order-status, and low/out-of-stock events for active admins with retry/dead-letter tracking. | Exercise delivery/retry behavior against mocked Telegram and MongoDB; add operational status visibility. |
| Payments | Manual verification/rejection and permission-gated, capped external refund records are implemented. | Obtain official ABA merchant docs/credentials before implementing provider operations; add end-to-end refund-record tests. |
| REST/dashboard APIs | Partial: catalog, categories, collections, inventory metrics/history, searchable order details/status, customer paid-spend/history, period-based reports/charts/CSV export, payments/refund records, coupons, shipping zones/methods, staff, settings, and audit APIs are wired to `/admin`. | Add staff assignment workflow, multi-currency report presentation, and broader endpoint-level tests. |
| Security/reliability | Partial: Telegram initData, bearer session, API key, webhook secret, atomic stock adjustment, transition guards, polling lease, and permission-gated admin operations. | Add rate limiting, full transaction/idempotency guarantees, deployment topology checks, and broader API authorization tests. |
| Documentation/tests | Audit, compatibility, bot setup, and RBAC docs added; focused tests cover product pagination/sorting, customer aggregates, order search, and API response/session-expiry behavior. | Add tests for payment verification, order lifecycle/cancellation under failure, store notifications, reports, and live Mongo replica-set behavior. |

## Completed implementation in this pass

1. Enforced granular permission checks on store admin operations.
2. Restricted Staff order access to orders explicitly assigned to that Telegram admin ID.
3. Enforced allowed, one-time order status transitions with an atomic expected-status update and audit record.
4. Changed inventory adjustment to a conditional atomic increment that preserves reserved stock.
5. Added Owner-authorized admin list/create/update and audit-log read endpoints.
6. Prevented competing polling processes with a renewable MongoDB lease; polling deletes an existing webhook first.
7. Corrected unique provider transaction ID indexing for records without a provider ID.
8. Added `APP_ENV` and requested ABA PayWay environment-name aliases while preserving legacy names; labeled numeric Telegram IDs are normalized.
9. Replaced store bot placeholder replies with database-backed order, product, inventory, customer, and paid-sales views; order callbacks verify permission and current status and create audit records.
10. Added a responsive admin dashboard at `/admin` with role-aware navigation and live API views/actions for products, variants, categories, inventory, orders, payments, customers, coupons, shipping, reports, staff, and settings.
11. Added unique slug indexes and slug handling for products; applied coupon max-discount and atomic usage-limit checks during checkout, and moved stock reservation until after catalog/coupon validation.
12. Connected checkout, order transitions, manual payment verification/rejection, and inventory threshold crossings to the store-notification outbox; notification failures are logged and do not roll back completed business writes.
13. Added assigned-order-protected order details and customer order history; exposed dynamic collection management and editable shipping methods in the dashboard.
14. Added audit-linked external refund records with atomic per-payment cumulative caps and duplicate-reference checks. No provider refund is initiated.
15. Expanded the admin UI with API-backed product/category workflows, inventory summaries and filters, order search/details/print, customer order/spend summaries, and sales period charts/CSV export; session-expiry responses clear the local dashboard token.
