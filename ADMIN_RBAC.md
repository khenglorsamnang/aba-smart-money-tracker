# Admin Roles and Permissions

## Identity

Store admin authentication uses the Telegram ID in the signed bearer session, then loads an active record from `admins`. A Telegram ID submitted in the request body does not establish admin identity. IDs in `TELEGRAM_ADMIN_IDS` are trusted bootstrap Owners.

Admin records currently use `telegram_id`, `role`, `permissions`, and `status` (`active`/`inactive`).

## Roles

- **Owner**: wildcard access. Only an Owner can create or assign another Owner. Owner creation stores the wildcard permission.
- **Manager**: product/category CRUD, inventory read/adjust, order read/confirm/reject/ship/complete, customer read, coupon/shipping read/manage, and reports read.
- **Staff**: order read and customer read by default. Staff can only read or transition orders whose `assigned_admin_id` matches their Telegram ID. No order-assignment endpoint exists yet.

Explicit permission entries are additive to role defaults. Do not grant `*` through the admin API; it is reserved for Owner records. The sensitive `payments.refund` permission is not included in Manager defaults.

## Permission identifiers

The admin API accepts:

The API recognizes `products.read/create/update/delete/publish`, `categories.read/create/update/delete`, `inventory.read/adjust/stock_in/stock_out`, `orders.read/confirm/reject/pack/ship/complete`, `payments.read/verify/reject/refund`, `customers.read`, `coupons.read/manage`, `shipping.read/manage`, `reports.read`, `staff.read/manage`, `settings.manage`, and `audit_logs.read`.

`payments.refund` permits writing an audit-linked record of an externally completed refund. It does not initiate a payment-provider operation.

## Admin endpoints

- `GET /api/admin/admins` — requires `staff.read`.
- `POST /api/admin/admins` — Owner only; duplicate Telegram IDs return conflict.
- `PATCH /api/admin/admins/{admin_id}` — Owner only; updates are audited. An Owner cannot deactivate their own record.
- `GET /api/admin/audit-logs` — requires `audit_logs.read`.
- `GET /api/admin/customers/{customer_id}/orders` — requires `customers.read`.
- `GET /api/admin/payments/{payment_id}/refund-records` — requires `payments.read`.
- `POST /api/admin/payments/{payment_id}/refund-records` — requires `payments.refund`; reference must be unique per payment and cumulative recorded amounts are capped at the original payment amount.

Store order and inventory mutations also verify their operation-specific permission and write audit records. Order detail reads enforce assigned-order restrictions for Staff. Audit logs should not contain provider secrets or customer payment credentials.

## Operational cautions

- Bootstrap IDs in environment configuration are privileged; protect deployment settings.
- There is no UI role enforcement substitute; the backend performs permission checks.
- Staff assignments must be made through a reviewed administrative workflow before staff can act on orders.
- Manual payment verify/reject endpoints exist and validate amount/currency, but ABA provider verification and refund APIs are not integrated.
