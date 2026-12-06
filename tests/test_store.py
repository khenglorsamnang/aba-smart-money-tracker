import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import quote

import pytest
from fastapi import HTTPException
from bson import ObjectId

from app.config import settings
from app.security import create_session_token, require_store_session, verify_telegram_init_data
from app.rbac import get_active_admin, permission_allowed
from app.api import store


def telegram_init_data(telegram_id: int = 123456):
    user = json.dumps({"id": telegram_id, "first_name": "Test", "language_code": "en"}, separators=(",", ":"))
    values = {
        "auth_date": str(int(time.time())),
        "query_id": "test-query",
        "user": user,
    }
    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret_key = hmac.new(
        b"WebAppData",
        settings.telegram_bot_token.encode(),
        hashlib.sha256,
    ).digest()
    signature = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    values["hash"] = signature
    return "&".join(f"{key}={quote(str(value), safe='')}" for key, value in values.items())


def test_verify_rejects_invalid_signature(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", "test-bot-token")
    with pytest.raises(HTTPException) as exc:
        verify_telegram_init_data("auth_date=1&hash=bad&user=%7B%7D")
    assert exc.value.status_code == 401


def test_verify_accepts_valid_init_data(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", "test-bot-token")
    identity = verify_telegram_init_data(telegram_init_data())
    assert identity["telegram_id"] == 123456
    assert identity["telegram_user"]["first_name"] == "Test"


@pytest.mark.asyncio
async def test_store_session_round_trip(monkeypatch):
    monkeypatch.setattr(settings, "session_secret", "test-session-secret")
    token = create_session_token(123456)
    session = await require_store_session(f"Bearer {token}")
    assert session["telegram_id"] == 123456


@pytest.mark.asyncio
async def test_store_session_rejects_tampering(monkeypatch):
    monkeypatch.setattr(settings, "session_secret", "test-session-secret")
    token = create_session_token(123456)
    payload, signature = token.rsplit(".", 1)
    tampered_signature = ("0" if signature[0] != "0" else "1") + signature[1:]
    with pytest.raises(HTTPException) as exc:
        await require_store_session(f"Bearer {payload}.{tampered_signature}")
    assert exc.value.status_code == 401


def test_rbac_owner_wildcard_and_role_permissions():
    owner = {"role": "owner", "permissions": ["*"]}
    manager = {"role": "manager", "permissions": []}
    staff = {"role": "staff", "permissions": ["orders.confirm"]}

    assert permission_allowed(owner, "settings.manage")
    assert permission_allowed(manager, "inventory.adjust")
    assert not permission_allowed(manager, "staff.manage")
    assert permission_allowed(staff, "orders.confirm")
    assert not permission_allowed(staff, "orders.complete")


def test_coupon_discount_respects_cap_and_subtotal():
    discount = store.calculate_coupon_discount(
        Decimal("200"),
        {
            "type": "percent",
            "value": 20,
            "minimum_subtotal": 0,
            "max_discount": 15,
        },
        datetime.now(timezone.utc),
    )
    assert discount == Decimal("15")


def test_coupon_discount_rejects_exhausted_usage_limit():
    with pytest.raises(HTTPException) as exc:
        store.calculate_coupon_discount(
            Decimal("50"),
            {
                "type": "fixed",
                "value": 10,
                "minimum_subtotal": 0,
                "usage_limit": 2,
                "usage_count": 2,
            },
            datetime.now(timezone.utc),
        )
    assert exc.value.status_code == 400
    assert exc.value.detail == "Coupon usage limit has been reached"


@pytest.mark.asyncio
async def test_inactive_admin_is_rejected(monkeypatch):
    class Admins:
        async def find_one(self, query):
            return None

    class Database:
        admins = Admins()

    monkeypatch.setattr("app.rbac.db", Database())
    monkeypatch.setattr(settings, "telegram_admin_ids", "")
    assert await get_active_admin(999) is None


@pytest.mark.asyncio
async def test_order_status_update_is_transition_checked_and_audited(monkeypatch):
    order_id = ObjectId()
    audit_rows = []

    class Orders:
        status = "PENDING"

        async def find_one(self, query, projection=None):
            return {"_id": order_id, "order_status": self.status, "items": []}

        async def find_one_and_update(self, query, update, return_document=None):
            if self.status != query["order_status"]:
                return None
            self.status = update["$set"]["order_status"]
            return {"_id": order_id, "order_status": self.status, "items": []}

    class AuditLogs:
        async def insert_one(self, document):
            audit_rows.append(document)

    orders = Orders()
    monkeypatch.setattr(store, "db", type("Database", (), {"orders": orders, "audit_logs": AuditLogs()})())

    async def active_manager(_telegram_id):
        return {"role": "manager", "permissions": []}

    monkeypatch.setattr(store, "get_active_admin", active_manager)
    notification_calls = []

    async def enqueue_notification(*args, **kwargs):
        notification_calls.append((args, kwargs))

    monkeypatch.setattr(store, "enqueue_store_notification", enqueue_notification)
    session = {"telegram_id": 321}
    payload = store.OrderStatusIn(order_status="CONFIRMED")

    result = await store.admin_update_order_status(str(order_id), payload, session)
    assert result == {"order_status": "CONFIRMED"}
    assert audit_rows[0]["metadata"] == {
        "old_status": "PENDING",
        "order_status": "CONFIRMED",
    }
    assert notification_calls[0][0][1] == "order.confirmed"

    with pytest.raises(HTTPException) as exc:
        await store.admin_update_order_status(str(order_id), payload, session)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_staff_order_detail_is_limited_to_assigned_orders(monkeypatch):
    order_id = ObjectId()

    class Orders:
        async def find_one(self, query):
            return {
                "_id": order_id,
                "customer_id": ObjectId(),
                "assigned_admin_id": 321,
                "order_status": "PENDING",
            }

    monkeypatch.setattr(
        store,
        "db",
        type("Database", (), {"orders": Orders()})(),
    )
    async def active_staff(_telegram_id):
        return {"role": "staff", "permissions": ["orders.read"]}

    monkeypatch.setattr(store, "get_active_admin", active_staff)
    result = await store.admin_order_detail(
        str(order_id),
        {"telegram_id": 321},
    )
    assert result["id"] == str(order_id)
    assert "customer_id" not in result

    monkeypatch.setattr(
        store,
        "get_active_admin",
        active_staff,
    )
    with pytest.raises(HTTPException) as exc:
        await store.admin_order_detail(str(order_id), {"telegram_id": 654})
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_admin_order_search_escapes_user_input_and_filters_status(monkeypatch):
    captured = {}

    class Cursor:
        def sort(self, field, direction):
            return self

        def skip(self, count):
            return self

        def limit(self, count):
            return self

        async def to_list(self, count):
            return []

    class Orders:
        def find(self, query):
            captured["query"] = query
            return Cursor()

    monkeypatch.setattr(store, "db", type("Database", (), {"orders": Orders()})())

    async def active_owner(_telegram_id):
        return {"role": "owner", "permissions": ["*"]}

    monkeypatch.setattr(store, "get_active_admin", active_owner)
    await store.admin_orders(
        status="PENDING",
        search="ABC+123",
        page=1,
        limit=20,
        session={"telegram_id": 321},
    )

    assert captured["query"]["order_status"] == "PENDING"
    assert captured["query"]["$or"][0]["order_number"] == {
        "$regex": "ABC\\+123",
        "$options": "i",
    }


@pytest.mark.asyncio
async def test_inventory_adjustment_uses_atomic_guard_and_audit(monkeypatch):
    variant_id = ObjectId()
    product_id = ObjectId()
    calls = {}
    audit_rows = []

    class Variants:
        async def find_one(self, query):
            return {
                "_id": variant_id,
                "product_id": product_id,
                "stock": 9,
                "reserved_stock": 1,
            }

        async def find_one_and_update(self, query, update, return_document=None):
            calls["query"] = query
            calls["update"] = update
            return {"_id": variant_id, "stock": 7, "reserved_stock": 3}

    class Products:
        async def find_one(self, query, projection=None):
            return {"name_en": "Hoodie", "low_stock_threshold": 5}

    class InventoryLogs:
        async def insert_one(self, document):
            calls["inventory_log"] = document

    class AuditLogs:
        async def insert_one(self, document):
            audit_rows.append(document)

    monkeypatch.setattr(
        store,
        "db",
        type(
            "Database",
            (),
            {
                "product_variants": Variants(),
                "products": Products(),
                "inventory_logs": InventoryLogs(),
                "audit_logs": AuditLogs(),
            },
        )(),
    )

    async def active_manager(_telegram_id):
        return {"role": "manager", "permissions": []}

    monkeypatch.setattr(store, "get_active_admin", active_manager)
    transition_calls = []

    async def enqueue_transition(*args, **kwargs):
        transition_calls.append((args, kwargs))

    monkeypatch.setattr(store, "enqueue_inventory_transition", enqueue_transition)
    result = await store.adjust_inventory(
        str(variant_id),
        store.InventoryAdjustmentIn(quantity_change=-2, reason="Count correction"),
        {"telegram_id": 321},
    )

    assert result == {"stock": 7}
    assert "$expr" in calls["query"]
    assert calls["update"]["$inc"] == {"stock": -2}
    assert audit_rows[0]["metadata"]["reason"] == "Count correction"
    assert transition_calls[0][1]["old_available"] == 8
    assert transition_calls[0][1]["new_available"] == 4


@pytest.mark.asyncio
async def test_staff_cannot_adjust_inventory_without_explicit_permission(monkeypatch):
    async def active_staff(_telegram_id):
        return {"role": "staff", "permissions": []}

    monkeypatch.setattr(store, "get_active_admin", active_staff)

    with pytest.raises(HTTPException) as exc:
        await store.adjust_inventory(
            str(ObjectId()),
            store.InventoryAdjustmentIn(quantity_change=1, reason="Count correction"),
            {"telegram_id": 321},
        )
    assert exc.value.status_code == 403
