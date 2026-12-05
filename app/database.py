from motor.motor_asyncio import AsyncIOMotorClient

from app.config import settings


client = AsyncIOMotorClient(
    settings.mongodb_uri,
    serverSelectionTimeoutMS=3000,
    connectTimeoutMS=3000,
)
db = client[settings.mongodb_database]


async def ensure_indexes():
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
