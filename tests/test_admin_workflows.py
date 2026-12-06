from decimal import Decimal

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api import admin


@pytest.mark.asyncio
async def test_refund_record_is_atomic_capped_audited_and_external_only(monkeypatch):
    payment_id = ObjectId()
    calls = {}

    class Payments:
        async def find_one_and_update(self, query, update, return_document=None):
            calls["query"] = query
            calls["update"] = update
            return {"recorded_refund_amount": 25}

    class AuditLogs:
        async def insert_one(self, document):
            calls["audit"] = document

    monkeypatch.setattr(
        admin,
        "db",
        type("Database", (), {"payments": Payments(), "audit_logs": AuditLogs()})(),
    )
    result = await admin.admin_record_refund(
        str(payment_id),
        admin.RefundRecordIn(
            amount=Decimal("25"),
            currency="USD",
            external_reference="ABA-REF-001",
            note="Refund completed manually in the provider portal",
        ),
        {"telegram_id": 321},
    )

    assert calls["query"]["status"] == "PAID"
    assert calls["query"]["$expr"]["$lte"][0]["$add"][1] == 25.0
    assert calls["update"]["$inc"] == {"recorded_refund_amount": 25.0}
    assert calls["update"]["$push"]["refund_records"]["record_type"] == "external_refund_record"
    assert calls["audit"]["action"] == "payment.refund.record"
    assert result["recorded_refund_amount"] == 25


@pytest.mark.asyncio
async def test_refund_record_rejects_amount_over_remaining_payment(monkeypatch):
    payment_id = ObjectId()

    class Payments:
        async def find_one_and_update(self, query, update, return_document=None):
            return None

        async def find_one(self, query, projection=None):
            return {
                "status": "PAID",
                "currency": "USD",
                "recorded_refund_amount": 95,
                "refund_records": [],
            }

    monkeypatch.setattr(
        admin,
        "db",
        type("Database", (), {"payments": Payments()})(),
    )
    with pytest.raises(HTTPException) as exc:
        await admin.admin_record_refund(
            str(payment_id),
            admin.RefundRecordIn(
                amount=Decimal("10"),
                currency="USD",
                external_reference="ABA-REF-002",
                note="Partial refund processed externally",
            ),
            {"telegram_id": 321},
        )
    assert exc.value.status_code == 409
    assert exc.value.detail == "Refund amount exceeds the remaining refundable amount"


@pytest.mark.asyncio
async def test_shipping_method_creation_normalizes_code_and_audits(monkeypatch):
    collection_id = ObjectId()
    calls = {}

    class ShippingMethods:
        async def insert_one(self, document):
            calls["document"] = document
            return type("InsertResult", (), {"inserted_id": collection_id})()

    class AuditLogs:
        async def insert_one(self, document):
            calls["audit"] = document

    monkeypatch.setattr(
        admin,
        "db",
        type(
            "Database",
            (),
            {"shipping_methods": ShippingMethods(), "audit_logs": AuditLogs()},
        )(),
    )
    result = await admin.admin_create_shipping_method(
        admin.ShippingMethodCreate(
            code="Standard Delivery",
            name="Standard delivery",
            delivery_fee=Decimal("3.50"),
        ),
        {"telegram_id": 321},
    )

    assert result == {"id": str(collection_id)}
    assert calls["document"]["code"] == "standard-delivery"
    assert calls["document"]["delivery_fee"] == 3.5
    assert calls["audit"]["action"] == "shipping.method.create"


@pytest.mark.asyncio
async def test_admin_product_list_returns_paginated_items_with_category_and_sort(monkeypatch):
    product_id = ObjectId()
    captured = {}
    product = {
        "_id": product_id,
        "name_en": "Jacket",
        "category_id": "category-1",
        "base_price": 42,
        "created_at": "2026-12-01",
    }

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def sort(self, sort_spec):
            captured["sort_spec"] = sort_spec
            return self

        def skip(self, count):
            captured["skip"] = count
            return self

        def limit(self, count):
            captured["limit"] = count
            return self

        async def to_list(self, count):
            return self.rows[:count]

    class Products:
        async def count_documents(self, query):
            captured["query"] = query
            return 1

        def find(self, query):
            captured["find_query"] = query
            return Cursor([product])

    class Variants:
        def find(self, query):
            return Cursor([])

    monkeypatch.setattr(
        admin,
        "db",
        type(
            "Database",
            (),
            {"products": Products(), "product_variants": Variants()},
        )(),
    )
    response = await admin.admin_list_products(
        search=None,
        category_id="category-1",
        status="active",
        sort="price_asc",
        page=2,
        limit=10,
    )

    assert response["items"][0]["_id"] == str(product_id)
    assert response["items"][0]["variants"] == []
    assert response["total"] == 1
    assert captured["query"] == {
        "category_id": "category-1",
        "status": "active",
    }
    assert captured["sort_spec"] == [("base_price", 1)]
    assert captured["skip"] == 10
    assert captured["limit"] == 10


@pytest.mark.asyncio
async def test_admin_customer_list_includes_order_totals_and_email_search(monkeypatch):
    customer_id = ObjectId()
    captured = {}
    customer = {
        "_id": customer_id,
        "first_name": "Alex",
        "email": "alex@example.test",
        "created_at": "2026-12-01",
    }

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def sort(self, field, direction):
            return self

        def skip(self, count):
            return self

        def limit(self, count):
            return self

        async def to_list(self, count):
            return self.rows[:count]

    class Users:
        async def count_documents(self, query):
            captured["query"] = query
            return 1

        def find(self, query, projection):
            captured["projection"] = projection
            return Cursor([customer])

    class Orders:
        def aggregate(self, pipeline):
            captured["pipeline"] = pipeline
            return Cursor([{
                "_id": customer_id,
                "total_orders": 2,
                "total_spent": 39.5,
            }])

    monkeypatch.setattr(
        admin,
        "db",
        type("Database", (), {"users": Users(), "orders": Orders()})(),
    )
    response = await admin.admin_list_customers(search="alex@example.test", page=1, limit=10)

    assert response["items"][0]["total_orders"] == 2
    assert response["items"][0]["total_spent"] == 39.5
    assert response["items"][0]["email"] == "alex@example.test"
    assert any("email" in clause for clause in captured["query"]["$or"])
    assert captured["pipeline"][0]["$match"]["customer_id"]["$in"] == [customer_id]
