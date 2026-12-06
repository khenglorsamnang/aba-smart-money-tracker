from motor.motor_asyncio import AsyncIOMotorClient

from app.config import settings


client = AsyncIOMotorClient(
    settings.mongodb_uri,
    serverSelectionTimeoutMS=3000,
    connectTimeoutMS=3000,
)
db = client[settings.mongodb_database]


async def ensure_indexes():
    await db.telegram_updates.create_index("update_id", unique=True)
    await db.telegram_updates.create_index([("received_at", 1)], expireAfterSeconds=30 * 24 * 60 * 60)
    await db.telegram_bot_locks.create_index("expires_at", expireAfterSeconds=0)
    await db.users.create_index("telegram_id", unique=True, sparse=True)
    await db.admins.create_index("telegram_id", unique=True)
    await db.categories.create_index([("status", 1), ("sort_order", 1)])
    await db.categories.create_index("slug", unique=True)
    await db.categories.create_index([("parent_id", 1), ("status", 1), ("sort_order", 1)])
    await db.roles.create_index("name", unique=True)
    await db.permissions.create_index("identifier", unique=True)
    await db.collections.create_index([("status", 1), ("sort_order", 1)])
    await db.collections.create_index("slug", unique=True, sparse=True)
    await db.products.create_index([("status", 1), ("featured", -1), ("created_at", -1)])
    await db.products.create_index("slug", unique=True, sparse=True)
    await db.products.create_index([("category_id", 1), ("status", 1)])
    await db.products.create_index([("name_en", "text"), ("name_km", "text")])
    await db.product_variants.create_index("sku", unique=True)
    await db.product_variants.create_index([("product_id", 1), ("active", 1)])
    await db.carts.create_index("user_id", unique=True)
    await db.orders.create_index("order_number", unique=True)
    await db.orders.create_index([("customer_id", 1), ("created_at", -1)])
    await db.orders.create_index([("order_status", 1), ("created_at", -1)])
    await db.order_items.create_index([("order_id", 1)])
    payment_indexes = await db.payments.index_information()
    for index_name, options in payment_indexes.items():
        if (
            options.get("key") == [("provider_transaction_id", 1)]
            and options.get("unique")
            and options.get("sparse")
        ):
            # The prior sparse index also indexed explicit null values from checkout records.
            await db.payments.drop_index(index_name)
    await db.payments.create_index(
        "provider_transaction_id",
        unique=True,
        partialFilterExpression={"provider_transaction_id": {"$type": "string"}},
        name="provider_transaction_id_unique",
    )
    await db.payments.create_index([("order_id", 1), ("created_at", -1)])
    await db.inventory_logs.create_index([("variant_id", 1), ("created_at", -1)])
    await db.coupons.create_index("code", unique=True)
    await db.shipping_zones.create_index([("province", 1), ("district", 1)])
    await db.shipping_methods.create_index([("active", 1), ("sort_order", 1)])
    await db.shipping_methods.create_index("code", unique=True, sparse=True)
    await db.wishlists.create_index([("user_id", 1), ("product_id", 1)], unique=True)
    await db.notifications.create_index([("user_id", 1), ("created_at", -1)])
    await db.audit_logs.create_index([("actor_id", 1), ("created_at", -1)])
    await db.checkout_idempotency.create_index(
        [("user_id", 1), ("key", 1)], unique=True
    )
    await db.transactions.create_index("transaction_id", unique=True)
    await db.transactions.create_index("reference_number")
    await db.transactions.create_index([("occurred_at", -1)])
    await db.transactions.create_index([("created_at", -1)])
    await db.transactions.create_index(
        [("currency", 1), ("direction", 1), ("occurred_at", -1)]
    )
    await db.transactions.create_index([("category", 1), ("occurred_at", -1)])
    await db.transactions.create_index(
        [
            ("verification_status", 1),
            ("is_deleted", 1),
            ("currency", 1),
            ("occurred_at", -1),
        ]
    )
    await db.transactions.create_index([("statement_id", 1), ("transaction_id", 1)])
    await db.users.create_index("email", unique=True, sparse=True)
    await db.bank_accounts.create_index([("user_id", 1), ("account_id", 1)], unique=True)
    await db.statement_imports.create_index("sha256", unique=True)
    await db.statement_imports.create_index([("created_at", -1)])
    await db.transaction_categories.create_index([("user_id", 1), ("name", 1)], unique=True)
    await db.notification_logs.create_index(
        [("transaction_id", 1), ("notification_type", 1)], unique=True
    )
    await db.notification_logs.create_index(
        [("status", 1), ("next_attempt_at", 1), ("lease_until", 1)]
    )
    await db.store_notification_logs.create_index(
        [("status", 1), ("next_attempt_at", 1), ("lease_until", 1)]
    )
    await db.transaction_events.create_index(
        [("provider", 1), ("event_id", 1)], unique=True
    )
    await db.transaction_events.create_index(
        [("status", 1), ("received_at", 1)]
    )
    await db.transactions.create_index(
        [("source_provider", 1), ("account_id", 1), ("external_reference", 1)],
        unique=True,
        name="provider_account_external_reference_unique",
        partialFilterExpression={
            "source_provider": {"$type": "string"},
            "account_id": {"$type": "string"},
            "external_reference": {"$type": "string"},
        },
    )
    await db.monthly_summaries.create_index(
        [("user_id", 1), ("year", 1), ("month", 1), ("currency", 1)], unique=True
    )
    balance_indexes = await db.verified_balances.index_information()
    await db.verified_balances.create_index(
        [("account_id", 1), ("currency", 1)],
        unique=True,
        name="account_currency_unique",
    )
    await db.verified_balances.create_index(
        [("verified", 1), ("currency", 1), ("balance_date", -1)],
        name="verified_currency_date",
    )
    if "currency_1" in balance_indexes and balance_indexes["currency_1"].get("unique"):
        await db.verified_balances.drop_index("currency_1")
