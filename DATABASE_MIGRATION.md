# Database Migration and Backup Guide

## Safety

No existing collections are dropped or rewritten. Fashion collections are additive and use the existing MongoDB database.

Before a deployment:

1. Create a MongoDB snapshot or export.
2. Record the MongoDB deployment topology and confirm backup encryption.
3. Back up index configuration.
4. Deploy the application and call `ensure_indexes()`.
5. Verify unique indexes with a dry-run index report.
6. Seed no fake production products or customers.

## Added collections

`users`, `admins`, `roles`, `permissions`, `categories`, `collections`, `products`, `product_variants`, `carts`, `orders`, `order_items`, `payments`, `inventory_logs`, `coupons`, `shipping_zones`, `shipping_methods`, `wishlists`, `notifications`, `audit_logs`, and `checkout_idempotency`.

## Rollback

Application rollback does not remove fashion collections or records. Restore an existing snapshot only as a separately approved incident response. Existing finance data is not migrated or deleted.
