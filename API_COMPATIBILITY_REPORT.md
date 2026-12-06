# API Compatibility Report

## Compatibility policy

Existing finance endpoints and the established `/api/v1` Mini App routes remain in place. New behavior uses the existing Mongo collections and router structure; no route is silently remapped to a different resource. The requested `/api/products`-style paths are not added as duplicates because equivalent routes already exist under `/api/v1` where applicable.

## Existing finance API

Finance routes remain in `app/main.py` and the existing API routers. Existing API-key authentication and response behavior are preserved. Telegram `/today`, `/week`, and `/month` retain their finance reports; authorized store admins additionally receive the corresponding sales report.

## Current commerce routes

| Capability | Current route | Status |
| --- | --- | --- |
| Telegram Mini App login | `POST /api/v1/auth/telegram` | Implemented; verifies Telegram initData and issues a signed bearer token. |
| Public active categories | `GET /api/v1/categories` | Implemented. |
| Admin category list/create/read/update/delete | `/api/admin/categories` | Implemented with category permissions and audit records. |
| Public products/search | `GET /api/v1/products`, `GET /api/v1/products/{product_id}` | Implemented. |
| Admin product list/create/update/archive | `/api/admin/products` | Implemented with search, status/category filters, pagination, variant stock summaries, slug uniqueness, permissions, and audit records. |
| Admin variant update | `PATCH /api/admin/variants/{variant_id}` | Implemented for SKU, size, color, price adjustment, and active state. |
| Collections | `/api/admin/collections` | List/create/update/deactivate routes implemented. |
| Customer cart | `GET /api/v1/cart`, `PUT /api/v1/cart/items`, `DELETE /api/v1/cart/items/{variant_id}` | Implemented; bearer session required. |
| Checkout | `POST /api/v1/checkout` | Implemented with server-calculated totals, deferred atomic stock reservation, coupon max-discount/usage-limit checks, optional active shipping-method selection, and `Idempotency-Key`; does not provide a multi-document transaction guarantee. |
| Customer orders | `GET /api/v1/orders`, `POST /api/v1/orders/{order_id}/cancel` | Implemented with customer ownership checks. |
| Admin orders/status/details | `GET /api/v1/admin/orders`, `GET /api/v1/admin/orders/{order_id}`, `PATCH /api/v1/admin/orders/{order_id}/status` | Implemented with permissions, staff assignment restriction, escaped search by order number/customer/phone, transition checks, and audit records. |
| Inventory list/low stock | `GET /api/admin/inventory`, `GET /api/admin/inventory/movements` | Implemented with pagination, size/color/product-or-SKU filters, low-stock filtering, and stock summary/value by currency. Summary is calculated over up to 20,000 active variants. |
| Inventory adjustment | `POST /api/v1/inventory/variants/{variant_id}/adjust` | Implemented with permission check, atomic guard, inventory log, and audit record. |
| Customers and order history | `GET /api/admin/customers`, `GET /api/admin/customers/{customer_id}/orders` | Implemented with name/username/phone/email search, pagination, paid-spend/order totals, and permission checks. |
| Sales reports | `GET /api/admin/reports/sales?period=today|week|month|year|all` | Implemented in configured timezone with paid revenue, pending payments, average order value, status breakdown, daily series, and best sellers. |
| Payment status (customer-owned order) | `GET /api/v1/payments/{order_id}/status` | Read-only status; not a provider verification API. |
| Manual payment review | `/api/admin/payments`, `POST /api/admin/payments/{id}/verify`, `POST /api/admin/payments/{id}/reject` | Implemented with permission checks, amount/currency matching, idempotent pending-state guards, verifier identity, and audit records. It is not an ABA provider API integration. |
| External refund records | `GET|POST /api/admin/payments/{id}/refund-records` | Audited records for externally completed refunds; atomic per-payment cap and duplicate-reference checks. This does not initiate a refund or contact a provider. |
| Coupons | `/api/admin/coupons` | List/create/update/deactivate routes implemented; checkout applies max discount and atomically enforces usage limits. |
| Shipping zones and methods | `/api/admin/shipping/zones`, `/api/admin/shipping/methods` | List/create/update/deactivate routes implemented. Checkout accepts an optional active shipping-method ID and snapshots its fee/name; existing clients retain the legacy zone-fee behavior. |
| Store settings | `GET|PATCH /api/admin/settings` | Implemented with audit records; settings supported by other services may be a separate follow-up. |
| Admin management | `GET|POST /api/admin/admins`, `PATCH /api/admin/admins/{admin_id}` | Implemented; create/update is Owner-only; list is protected by `staff.read`. |
| Audit log | `GET /api/admin/audit-logs` | Implemented with `audit_logs.read`. |
| React admin dashboard | `/admin` | Existing React/Vite JavaScript app includes catalog CRUD, dynamic categories, inventory metrics/history, searchable orders with details/print, customer paid-spend/order history, sales charts/CSV export, collections, shipping zones/methods, and explicitly external refund records; uses Telegram bearer authentication and backend permissions. Authenticated 401 responses expire the local session. |
| Telegram webhook | `POST /telegram/webhook` | Implemented; HTTPS configuration, secret header, update validation, and Mongo deduplication. |
| Telegram status | `/api/telegram/status` | Not implemented. |

## Requested routes not yet implemented

The following requested functions remain incomplete or intentionally differ from the requested contract:

- Product and order route prefixes differ from the proposed generic `/api/*` paths to preserve existing API compatibility.
- Product variant creation is supported as part of product creation; there is no dedicated variant-create/delete endpoint or image-upload service.
- Staff order assignment is not exposed as a dashboard workflow; staff order reads remain restricted to assigned orders.
- `GET /api/telegram/status` is not implemented. Store notifications use an internal outbox; there is no dashboard API exposing delivery status.
- ABA provider payment creation/callback verification remains unimplemented pending official merchant documentation and credentials; manual verification is explicitly not provider verification.
- MongoDB multi-document transactions are not guaranteed by checkout or payment/order review workflows.

Do not treat these as supported dashboard capabilities until implemented and tested.

## Data contract differences

Commerce records intentionally use the existing bilingual storefront schema (for example `name_en`, `base_price`, and separate variant records), rather than replacing it with the prompt's `name`, `price`, and embedded `variants` shape. Orders use `delivery_fee` and `shipping_address`; the current order status vocabulary includes `DELIVERED` and `CANCELLED`. The integrated dashboard follows these response schemas and must not assume the proposed field names.

All list routes should be treated as version-specific contracts. Existing public product/category routes use their current pagination/filter shape; no global response envelope has been imposed because that would break clients.
