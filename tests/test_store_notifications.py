import pytest

from app.config import settings
from app.services import store_notifications


@pytest.mark.asyncio
async def test_notification_enqueue_is_idempotent_and_respects_store_setting(monkeypatch):
    calls = []

    class StoreSettings:
        async def find_one(self, query, projection):
            return {"notifications_enabled": True}

    class NotificationLogs:
        async def update_one(self, query, update, upsert):
            calls.append((query, update, upsert))

    class Database:
        store_settings = StoreSettings()
        store_notification_logs = NotificationLogs()

    monkeypatch.setattr(store_notifications, "db", Database())
    monkeypatch.setattr(settings, "telegram_notifications_enabled", True)

    await store_notifications.enqueue_store_notification(
        "order-1:order.new",
        "order.new",
        {"order_number": "AF-1"},
    )

    assert calls[0][0] == {"_id": "order-1:order.new"}
    assert calls[0][1]["$setOnInsert"]["event_type"] == "order.new"
    assert calls[0][1]["$setOnInsert"]["payload"] == {"order_number": "AF-1"}
    assert calls[0][2] is True


@pytest.mark.asyncio
async def test_inventory_notification_only_queues_threshold_crossings(monkeypatch):
    calls = []

    async def enqueue(event_id, event_type, payload):
        calls.append((event_id, event_type, payload))

    monkeypatch.setattr(
        store_notifications,
        "enqueue_store_notification",
        enqueue,
    )

    await store_notifications.enqueue_inventory_transition(
        "variant:low",
        product_name="Hoodie",
        sku="HD-1",
        old_available=8,
        new_available=4,
        threshold=5,
    )
    await store_notifications.enqueue_inventory_transition(
        "variant:unchanged",
        product_name="Hoodie",
        sku="HD-1",
        old_available=4,
        new_available=3,
        threshold=5,
    )
    await store_notifications.enqueue_inventory_transition(
        "variant:out",
        product_name="Hoodie",
        sku="HD-1",
        old_available=1,
        new_available=0,
        threshold=5,
    )

    assert [call[1] for call in calls] == [
        "inventory.low_stock",
        "inventory.out_of_stock",
    ]
