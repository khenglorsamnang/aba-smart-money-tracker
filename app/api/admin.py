from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Literal
from zoneinfo import ZoneInfo

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pydantic import BaseModel, Field, field_validator

from app.database import db
from app.rbac import ROLE_PERMISSIONS, get_active_admin, permission_allowed, require_permission
from app.security import require_store_session
from app.config import settings
from app.api.store import ProductIn, create_product
from app.services.store_notifications import (
    enqueue_inventory_transition,
    enqueue_store_notification,
)


router = APIRouter(prefix="/api/admin")
utc_now = lambda: datetime.now(timezone.utc)


def object_id(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        raise HTTPException(status_code=400, detail="Invalid ObjectId") from None


def _serialize_value(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {key: _serialize_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize_value(item) for item in value]
    return value


def serialize(document: dict) -> dict:
    return _serialize_value(document)


@router.get("/me")
async def admin_me(session=Depends(require_store_session)):
    admin = await get_active_admin(session["telegram_id"])
    if not admin:
        raise HTTPException(status_code=403, detail="Active admin account required")
    permissions = set(admin.get("permissions") or [])
    permissions.update(ROLE_PERMISSIONS.get(admin.get("role"), set()))
    return {
        "telegram_id": admin["telegram_id"],
        "name": admin.get("name"),
        "role": admin.get("role"),
        "permissions": sorted(permissions),
    }


class ProductUpdate(BaseModel):
    name_km: str | None = Field(default=None, min_length=1, max_length=200)
    name_en: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=220)
    description_km: str | None = Field(default=None, max_length=5000)
    description_en: str | None = Field(default=None, max_length=5000)
    category_id: str | None = None
    collection_id: str | None = None
    images: list[str] | None = Field(default=None, max_length=20)
    base_price: Decimal | None = Field(default=None, gt=0)
    sale_price: Decimal | None = Field(default=None, gt=0)
    currency: Literal["KHR", "USD"] | None = None
    low_stock_threshold: int | None = Field(default=None, ge=0, le=100000)
    status: Literal["active", "draft", "archived"] | None = None
    featured: bool | None = None


@router.get("/products", dependencies=[Depends(require_permission("products.read"))])
async def admin_list_products(
    search: str | None = None,
    category_id: str | None = None,
    status: str | None = None,
    sort: Literal["newest", "name_asc", "name_desc", "price_asc", "price_desc"] = "newest",
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=25, ge=1, le=100),
):
    query = {}
    if search:
        query["$text"] = {"$search": search}
    if category_id:
        query["category_id"] = category_id
    if status:
        query["status"] = status
    total = await db.products.count_documents(query)
    sort_spec = {
        "newest": [("created_at", -1)],
        "name_asc": [("name_en", 1)],
        "name_desc": [("name_en", -1)],
        "price_asc": [("base_price", 1)],
        "price_desc": [("base_price", -1)],
    }[sort]
    rows = await db.products.find(query).sort(sort_spec).skip(
        (page - 1) * limit
    ).limit(limit).to_list(limit)
    product_ids = [row["_id"] for row in rows]
    variants = await db.product_variants.find(
        {"product_id": {"$in": product_ids}}
    ).to_list(max(limit * 200, 1))
    variants_by_product = {}
    for variant in variants:
        variants_by_product.setdefault(variant["product_id"], []).append(variant)
    items = []
    for product in rows:
        item = serialize(product)
        item["variants"] = serialize(variants_by_product.get(product["_id"], []))
        item["total_stock"] = sum(
            variant.get("stock", 0) for variant in variants_by_product.get(product["_id"], [])
        )
        item["available_stock"] = sum(
            max(0, variant.get("stock", 0) - variant.get("reserved_stock", 0))
            for variant in variants_by_product.get(product["_id"], [])
        )
        items.append(item)
    return {"items": items, "page": page, "limit": limit, "total": total}


@router.post("/products", status_code=201)
async def admin_create_product(
    payload: ProductIn,
    actor=Depends(require_permission("products.create")),
):
    return await create_product(payload, actor)


@router.patch("/products/{product_id}")
async def admin_update_product(
    product_id: str,
    payload: ProductUpdate,
    actor=Depends(require_permission("products.update")),
):
    product_oid = object_id(product_id)
    existing = await db.products.find_one({"_id": product_oid})
    if not existing:
        raise HTTPException(status_code=404, detail="Product not found")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No product fields supplied")
    if (
        "status" in updates
        and updates["status"] != existing.get("status")
        and not permission_allowed(actor["admin"], "products.publish")
    ):
        raise HTTPException(status_code=403, detail="Permission required: products.publish")
    if "slug" in updates:
        if updates["slug"] is None:
            raise HTTPException(status_code=422, detail="Product slug cannot be null")
        updates["slug"] = re.sub(r"[^a-z0-9]+", "-", updates["slug"].casefold()).strip("-")
        duplicate = await db.products.find_one({
            "slug": updates["slug"],
            "_id": {"$ne": product_oid},
        })
        if duplicate:
            raise HTTPException(status_code=409, detail="Product slug already exists")
    base_price = updates.get("base_price", existing.get("base_price"))
    sale_price = updates.get("sale_price", existing.get("sale_price"))
    if sale_price is not None and Decimal(str(sale_price)) > Decimal(str(base_price)):
        raise HTTPException(status_code=422, detail="Sale price cannot exceed base price")
    for key in ("base_price", "sale_price"):
        if key in updates and updates[key] is not None:
            updates[key] = float(updates[key])
    updates["updated_at"] = utc_now()
    try:
        updated = await db.products.find_one_and_update(
            {"_id": product_oid},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Product slug already exists") from None
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "product.update",
        "target_type": "product",
        "target_id": product_id,
        "metadata": {
            "old": {key: existing.get(key) for key in updates if key != "updated_at"},
            "new": {key: updated.get(key) for key in updates if key != "updated_at"},
        },
        "created_at": updates["updated_at"],
    })
    return serialize(updated)


@router.delete("/products/{product_id}")
async def admin_archive_product(
    product_id: str,
    actor=Depends(require_permission("products.delete")),
):
    product_oid = object_id(product_id)
    product = await db.products.find_one_and_update(
        {"_id": product_oid, "status": {"$ne": "archived"}},
        {"$set": {"status": "archived", "updated_at": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found or already archived")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "product.archive",
        "target_type": "product",
        "target_id": product_id,
        "metadata": {"name_en": product.get("name_en")},
        "created_at": product["updated_at"],
    })
    return {"archived": True, "id": product_id}


class VariantUpdate(BaseModel):
    sku: str | None = Field(default=None, min_length=1, max_length=80)
    size: str | None = Field(default=None, min_length=1, max_length=40)
    color: str | None = Field(default=None, min_length=1, max_length=40)
    price_adjustment: Decimal | None = None
    active: bool | None = None


@router.patch("/variants/{variant_id}")
async def admin_update_variant(
    variant_id: str,
    payload: VariantUpdate,
    actor=Depends(require_permission("products.update")),
):
    variant_oid = object_id(variant_id)
    variant = await db.product_variants.find_one({"_id": variant_oid})
    if not variant:
        raise HTTPException(status_code=404, detail="Variant not found")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No variant fields supplied")
    if "price_adjustment" in updates:
        updates["price_adjustment"] = float(updates["price_adjustment"])
    updates["updated_at"] = utc_now()
    try:
        updated = await db.product_variants.find_one_and_update(
            {"_id": variant_oid},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Variant SKU already exists") from None
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "variant.update",
        "target_type": "variant",
        "target_id": variant_id,
        "metadata": {
            "old": {key: variant.get(key) for key in updates if key != "updated_at"},
            "new": {key: updated.get(key) for key in updates if key != "updated_at"},
        },
        "created_at": updates["updated_at"],
    })
    return serialize(updated)


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    status: Literal["active", "inactive"] = "active"
    sort_order: int = Field(default=0, ge=0)

    @field_validator("slug")
    @classmethod
    def normalize_collection_slug(cls, value: str) -> str:
        value = value.strip().lower().replace(" ", "-")
        if not value:
            raise ValueError("Collection slug must not be blank")
        return value


class CollectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    status: Literal["active", "inactive"] | None = None
    sort_order: int | None = Field(default=None, ge=0)


@router.get("/collections", dependencies=[Depends(require_permission("products.read"))])
async def admin_list_collections(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    total = await db.collections.count_documents({})
    rows = await db.collections.find({}).sort(
        [("sort_order", 1), ("name", 1)]
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.post("/collections", status_code=201)
async def admin_create_collection(
    payload: CollectionCreate,
    actor=Depends(require_permission("products.create")),
):
    now = utc_now()
    document = {**payload.model_dump(), "created_at": now, "updated_at": now}
    try:
        result = await db.collections.insert_one(document)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Collection slug already exists") from None
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "collection.create",
        "target_type": "collection",
        "target_id": str(result.inserted_id),
        "metadata": {"slug": payload.slug, "name": payload.name},
        "created_at": now,
    })
    return {"id": str(result.inserted_id)}


@router.patch("/collections/{collection_id}")
async def admin_update_collection(
    collection_id: str,
    payload: CollectionUpdate,
    actor=Depends(require_permission("products.update")),
):
    collection_oid = object_id(collection_id)
    collection = await db.collections.find_one({"_id": collection_oid})
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No collection fields supplied")
    if "slug" in updates:
        if updates["slug"] is None:
            raise HTTPException(status_code=422, detail="Collection slug cannot be null")
        updates["slug"] = updates["slug"].strip().lower().replace(" ", "-")
        duplicate = await db.collections.find_one({
            "slug": updates["slug"],
            "_id": {"$ne": collection_oid},
        })
        if duplicate:
            raise HTTPException(status_code=409, detail="Collection slug already exists")
    updates["updated_at"] = utc_now()
    updated = await db.collections.find_one_and_update(
        {"_id": collection_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "collection.update",
        "target_type": "collection",
        "target_id": collection_id,
        "metadata": {"old": {key: collection.get(key) for key in updates}, "new": updates},
        "created_at": updates["updated_at"],
    })
    return serialize(updated)


@router.delete("/collections/{collection_id}")
async def admin_archive_collection(
    collection_id: str,
    actor=Depends(require_permission("products.delete")),
):
    collection_oid = object_id(collection_id)
    collection = await db.collections.find_one_and_update(
        {"_id": collection_oid, "status": {"$ne": "inactive"}},
        {"$set": {"status": "inactive", "updated_at": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found or already inactive")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "collection.archive",
        "target_type": "collection",
        "target_id": collection_id,
        "metadata": {"slug": collection.get("slug")},
        "created_at": collection["updated_at"],
    })
    return {"archived": True, "id": collection_id}


@router.get("/inventory", dependencies=[Depends(require_permission("inventory.read"))])
async def admin_list_inventory(
    low_stock: bool = False,
    product_id: str | None = None,
    size: str | None = None,
    color: str | None = None,
    search: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    query = {"active": True}
    variants = await db.product_variants.find(query).sort("updated_at", -1).to_list(20000)
    product_ids = list({row["product_id"] for row in variants})
    products = await db.products.find({"_id": {"$in": product_ids}}).to_list(
        max(len(product_ids), 1)
    )
    products_by_id = {row["_id"]: row for row in products}
    records = []
    summary = {
        "variants": 0,
        "stock_on_hand": 0,
        "available_stock": 0,
        "low_stock": 0,
        "out_of_stock": 0,
        "stock_value_by_currency": {},
    }
    stock_values: dict[str, Decimal] = {}
    for variant in variants:
        product = products_by_id.get(variant["product_id"], {})
        available = max(0, variant.get("stock", 0) - variant.get("reserved_stock", 0))
        threshold = product.get("low_stock_threshold", 5)
        product_name = product.get("name_en") or product.get("name_km") or "Unnamed product"
        unit_value = Decimal(str(product.get("sale_price") or product.get("base_price") or 0))
        unit_value += Decimal(str(variant.get("price_adjustment", 0)))
        currency = product.get("currency", "USD")
        summary["variants"] += 1
        summary["stock_on_hand"] += variant.get("stock", 0)
        summary["available_stock"] += available
        if available <= threshold:
            summary["low_stock"] += 1
        if available == 0:
            summary["out_of_stock"] += 1
        stock_values[currency] = stock_values.get(currency, Decimal("0")) + (
            unit_value * available
        )
        record = {
            "id": str(variant["_id"]),
            "product_id": str(variant["product_id"]),
            "product_name": product_name,
            "sku": variant.get("sku"),
            "size": variant.get("size"),
            "color": variant.get("color"),
            "stock": variant.get("stock", 0),
            "reserved_stock": variant.get("reserved_stock", 0),
            "available_stock": available,
            "low_stock_threshold": threshold,
            "updated_at": variant.get("updated_at"),
        }
        if product_id and record["product_id"] != product_id:
            continue
        if size and (record["size"] or "").casefold() != size.strip().casefold():
            continue
        if color and (record["color"] or "").casefold() != color.strip().casefold():
            continue
        if search and not re.search(
            re.escape(search.strip()),
            f"{product_name} {record['sku'] or ''}",
            re.IGNORECASE,
        ):
            continue
        if low_stock and available > threshold:
            continue
        records.append(record)
    summary["stock_value_by_currency"] = {
        currency: float(value) for currency, value in stock_values.items()
    }
    records.sort(key=lambda row: row["available_stock"])
    total = len(records)
    start = (page - 1) * limit
    return {
        "items": records[start : start + limit],
        "page": page,
        "limit": limit,
        "total": total,
        "summary": summary,
    }


@router.get("/inventory/movements", dependencies=[Depends(require_permission("inventory.read"))])
async def admin_inventory_movements(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    total = await db.inventory_logs.count_documents({})
    rows = await db.inventory_logs.find({}).sort(
        "created_at", -1
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.get("/customers", dependencies=[Depends(require_permission("customers.read"))])
async def admin_list_customers(
    search: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    query = {"status": {"$ne": "blocked"}}
    if search:
        pattern = re.escape(search.strip())
        query["$or"] = [
            {"first_name": {"$regex": pattern, "$options": "i"}},
            {"last_name": {"$regex": pattern, "$options": "i"}},
            {"username": {"$regex": pattern, "$options": "i"}},
            {"phone": {"$regex": pattern, "$options": "i"}},
            {"email": {"$regex": pattern, "$options": "i"}},
        ]
    total = await db.users.count_documents(query)
    rows = await db.users.find(
        query,
        {
            "telegram_id": 1,
            "first_name": 1,
            "last_name": 1,
            "username": 1,
            "phone": 1,
            "email": 1,
            "created_at": 1,
        },
    ).sort("created_at", -1).skip((page - 1) * limit).limit(limit).to_list(limit)
    order_summaries = await db.orders.aggregate([
        {
            "$match": {
                "customer_id": {"$in": [row["_id"] for row in rows]},
                "order_status": {"$nin": ["CANCELLED", "REJECTED"]},
            }
        },
        {
            "$group": {
                "_id": "$customer_id",
                "total_orders": {"$sum": 1},
                "total_spent": {
                    "$sum": {
                        "$cond": [
                            {"$eq": ["$payment_status", "PAID"]},
                            "$total",
                            0,
                        ]
                    }
                },
            }
        },
    ]).to_list(max(len(rows), 1))
    summary_by_customer = {item["_id"]: item for item in order_summaries}
    items = []
    for customer in rows:
        item = serialize(customer)
        summary = summary_by_customer.get(customer["_id"], {})
        item["total_orders"] = summary.get("total_orders", 0)
        item["total_spent"] = summary.get("total_spent", 0)
        items.append(item)
    return {"items": items, "page": page, "limit": limit, "total": total}


@router.get(
    "/customers/{customer_id}/orders",
    dependencies=[Depends(require_permission("customers.read"))],
)
async def admin_customer_orders(
    customer_id: str,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    customer_oid = object_id(customer_id)
    if not await db.users.find_one({"_id": customer_oid}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="Customer not found")
    query = {"customer_id": customer_oid}
    total = await db.orders.count_documents(query)
    rows = await db.orders.find(query).sort(
        "created_at", -1
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.get("/reports/sales", dependencies=[Depends(require_permission("reports.read"))])
async def admin_sales_report(
    period: Literal["today", "week", "month", "year", "all"] = "today",
):
    now_local = datetime.now(ZoneInfo(settings.timezone))
    if period == "today":
        start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "week":
        start_local = (now_local - timedelta(days=now_local.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    elif period == "month":
        start_local = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elif period == "year":
        start_local = now_local.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        start_local = None
    active_order_match = {"order_status": {"$nin": ["CANCELLED", "REJECTED"]}}
    if start_local:
        active_order_match["created_at"] = {
            "$gte": start_local.astimezone(timezone.utc),
            "$lte": now_local.astimezone(timezone.utc),
        }
    match = {**active_order_match, "payment_status": "PAID"}
    summary = await db.orders.aggregate([
        {"$match": match},
        {
            "$group": {
                "_id": None,
                "revenue": {"$sum": "$total"},
                "paid_orders": {"$sum": 1},
            }
        },
    ]).to_list(1)
    pending = await db.orders.count_documents({
        **({"created_at": active_order_match["created_at"]} if "created_at" in active_order_match else {}),
        "payment_status": "PENDING",
        "order_status": {"$nin": ["CANCELLED", "REJECTED"]},
    })
    total_orders = await db.orders.count_documents(active_order_match)
    orders_by_status = await db.orders.aggregate([
        {"$match": active_order_match},
        {"$group": {"_id": "$order_status", "orders": {"$sum": 1}}},
        {"$sort": {"orders": -1}},
    ]).to_list(20)
    revenue_series = await db.orders.aggregate([
        {"$match": match},
        {
            "$group": {
                "_id": {
                    "$dateToString": {
                        "format": "%Y-%m-%d",
                        "date": "$created_at",
                        "timezone": settings.timezone,
                    }
                },
                "revenue": {"$sum": "$total"},
                "orders": {"$sum": 1},
            }
        },
        {"$sort": {"_id": 1}},
    ]).to_list(4000)
    best_sellers = await db.orders.aggregate([
        {"$match": match},
        {"$unwind": "$items"},
        {
            "$group": {
                "_id": {
                    "$ifNull": [
                        "$items.name_en",
                        {"$ifNull": ["$items.sku", "Unknown product"]},
                    ]
                },
                "quantity": {"$sum": "$items.quantity"},
            }
        },
        {"$sort": {"quantity": -1}},
        {"$limit": 5},
    ]).to_list(5)
    data = summary[0] if summary else {"revenue": 0, "paid_orders": 0}
    revenue = Decimal(str(data["revenue"]))
    order_count = data["paid_orders"]
    return {
        "period": period,
        "timezone": settings.timezone,
        "revenue": str(revenue),
        "paid_orders": order_count,
        "total_orders": total_orders,
        "pending_payments": pending,
        "average_order_value": str(revenue / order_count if order_count else Decimal("0")),
        "orders_by_status": [
            {"status": row["_id"] or "UNKNOWN", "orders": row["orders"]}
            for row in orders_by_status
        ],
        "revenue_series": [
            {
                "date": row["_id"],
                "revenue": str(row["revenue"]),
                "orders": row["orders"],
            }
            for row in revenue_series
        ],
        "best_sellers": [
            {"name": row["_id"], "quantity": row["quantity"]}
            for row in best_sellers
        ],
    }


class ManualPaymentVerification(BaseModel):
    verified_amount: Decimal = Field(gt=0)
    currency: Literal["USD", "KHR"]
    provider_reference: str = Field(min_length=3, max_length=160)
    verification_note: str = Field(min_length=15, max_length=1000)


class PaymentRejection(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class RefundRecordIn(BaseModel):
    amount: Decimal = Field(gt=0)
    currency: Literal["USD", "KHR"]
    external_reference: str = Field(min_length=3, max_length=160)
    note: str = Field(min_length=15, max_length=1000)

    @field_validator("external_reference", "note")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Value must not be blank")
        return normalized


@router.get("/payments", dependencies=[Depends(require_permission("payments.read"))])
async def admin_list_payments(
    status: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    query = {"status": status} if status else {}
    total = await db.payments.count_documents(query)
    rows = await db.payments.find(
        query,
        {
            "order_id": 1,
            "provider": 1,
            "provider_transaction_id": 1,
            "provider_reference": 1,
            "amount": 1,
            "currency": 1,
            "status": 1,
            "recorded_refund_amount": 1,
            "verified_by": 1,
            "verified_at": 1,
            "created_at": 1,
        },
    ).sort("created_at", -1).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.get(
    "/payments/{payment_id}/refund-records",
    dependencies=[Depends(require_permission("payments.read"))],
)
async def admin_payment_refund_records(payment_id: str):
    payment = await db.payments.find_one(
        {"_id": object_id(payment_id)},
        {"refund_records": 1, "recorded_refund_amount": 1},
    )
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    return {
        "items": serialize(payment.get("refund_records", [])),
        "recorded_refund_amount": payment.get("recorded_refund_amount", 0),
    }


@router.post("/payments/{payment_id}/refund-records", status_code=201)
async def admin_record_refund(
    payment_id: str,
    payload: RefundRecordIn,
    actor=Depends(require_permission("payments.refund")),
):
    payment_oid = object_id(payment_id)
    now = utc_now()
    refund_record = {
        "amount": float(payload.amount),
        "currency": payload.currency,
        "external_reference": payload.external_reference.strip(),
        "note": payload.note.strip(),
        "recorded_by": actor["telegram_id"],
        "recorded_at": now,
        "record_type": "external_refund_record",
    }
    payment = await db.payments.find_one_and_update(
        {
            "_id": payment_oid,
            "status": "PAID",
            "currency": payload.currency,
            "refund_records.external_reference": {
                "$ne": refund_record["external_reference"],
            },
            "$expr": {
                "$lte": [
                    {
                        "$add": [
                            {"$ifNull": ["$recorded_refund_amount", 0]},
                            float(payload.amount),
                        ]
                    },
                    "$amount",
                ]
            },
        },
        {
            "$inc": {"recorded_refund_amount": float(payload.amount)},
            "$push": {"refund_records": refund_record},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not payment:
        existing = await db.payments.find_one(
            {"_id": payment_oid},
            {"status": 1, "currency": 1, "refund_records.external_reference": 1},
        )
        if not existing:
            raise HTTPException(status_code=404, detail="Payment not found")
        if existing.get("status") != "PAID":
            raise HTTPException(status_code=409, detail="Only paid payments can have refund records")
        if existing.get("currency") != payload.currency:
            raise HTTPException(status_code=422, detail="Refund currency must match the payment")
        if any(
            item.get("external_reference") == refund_record["external_reference"]
            for item in existing.get("refund_records", [])
        ):
            raise HTTPException(status_code=409, detail="Refund reference already recorded")
        raise HTTPException(status_code=409, detail="Refund amount exceeds the remaining refundable amount")

    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "payment.refund.record",
        "target_type": "payment",
        "target_id": payment_id,
        "metadata": {
            "amount": refund_record["amount"],
            "currency": payload.currency,
            "external_reference": refund_record["external_reference"],
        },
        "created_at": now,
    })
    return {
        "payment_id": payment_id,
        "recorded_refund_amount": payment.get("recorded_refund_amount", 0),
        "refund_record": serialize(refund_record),
    }


@router.post("/payments/{payment_id}/verify")
async def admin_verify_payment(
    payment_id: str,
    payload: ManualPaymentVerification,
    actor=Depends(require_permission("payments.verify")),
):
    payment_oid = object_id(payment_id)
    payment = await db.payments.find_one({"_id": payment_oid, "status": "PENDING"})
    if not payment:
        raise HTTPException(status_code=404, detail="Pending payment not found")
    order_id = payment.get("order_id")
    order = await db.orders.find_one({
        "_id": order_id,
        "order_status": {"$nin": ["CANCELLED", "REJECTED"]},
        "payment_status": "PENDING",
    })
    if not order:
        raise HTTPException(status_code=409, detail="Order is not eligible for payment verification")
    payment_amount = Decimal(str(payment.get("amount", 0)))
    order_currency = payment.get("currency", order.get("currency"))
    if (
        payload.verified_amount != payment_amount
        or payload.currency != order_currency
        or payload.verified_amount != Decimal(str(order.get("total", 0)))
    ):
        raise HTTPException(status_code=422, detail="Verified amount or currency does not match the order")

    now = utc_now()
    verified = await db.payments.find_one_and_update(
        {
            "_id": payment_oid,
            "status": "PENDING",
            "amount": payment.get("amount"),
            "currency": payment.get("currency"),
        },
        {
            "$set": {
                "status": "PAID",
                "provider_reference": payload.provider_reference,
                "verified_by": actor["telegram_id"],
                "verified_at": now,
                "verification_method": "manual",
                "verification_note": payload.verification_note,
                "updated_at": now,
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if not verified:
        raise HTTPException(status_code=409, detail="Payment was already processed")
    updated_order = await db.orders.find_one_and_update(
        {
            "_id": order_id,
            "payment_status": "PENDING",
            "order_status": {"$nin": ["CANCELLED", "REJECTED"]},
        },
        {"$set": {"payment_status": "PAID", "updated_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not updated_order:
        await db.payments.update_one(
            {
                "_id": payment_oid,
                "status": "PAID",
                "verified_by": actor["telegram_id"],
                "verified_at": now,
            },
            {
                "$set": {"status": "PENDING", "updated_at": utc_now()},
                "$unset": {
                    "provider_reference": "",
                    "verified_by": "",
                    "verified_at": "",
                    "verification_method": "",
                    "verification_note": "",
                },
            },
        )
        raise HTTPException(status_code=409, detail="Order payment status changed; verification was not applied")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "payment.verify.manual",
        "target_type": "payment",
        "target_id": payment_id,
        "metadata": {
            "order_id": str(order_id),
            "amount": str(payload.verified_amount),
            "currency": payload.currency,
            "provider_reference": payload.provider_reference,
        },
        "created_at": now,
    })
    shipping_address = order.get("shipping_address") or {}
    await enqueue_store_notification(
        f"{order_id}:payment.confirmed",
        "payment.confirmed",
        {
            "order_id": str(order_id),
            "order_number": order.get("order_number"),
            "customer_name": shipping_address.get("name"),
            "phone": shipping_address.get("phone"),
            "total": order.get("total"),
            "currency": order.get("currency", "USD"),
            "payment_method": order.get("payment_method"),
            "payment_status": "PAID",
            "order_status": order.get("order_status"),
        },
    )
    return {"payment_status": "PAID", "verified_by": actor["telegram_id"]}


@router.post("/payments/{payment_id}/reject")
async def admin_reject_payment(
    payment_id: str,
    payload: PaymentRejection,
    actor=Depends(require_permission("payments.reject")),
):
    payment_oid = object_id(payment_id)
    existing_payment = await db.payments.find_one(
        {"_id": payment_oid},
        {"order_id": 1},
    )
    order = (
        await db.orders.find_one({"_id": existing_payment["order_id"]})
        if existing_payment and existing_payment.get("order_id")
        else None
    )
    payment = await db.payments.find_one_and_update(
        {"_id": payment_oid, "status": "PENDING"},
        {
            "$set": {
                "status": "REJECTED",
                "rejection_reason": payload.reason,
                "verified_by": actor["telegram_id"],
                "verified_at": utc_now(),
                "updated_at": utc_now(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if not payment:
        raise HTTPException(status_code=409, detail="Payment is missing or already processed")
    await db.orders.update_one(
        {"_id": payment["order_id"], "payment_status": "PENDING"},
        {"$set": {"payment_status": "REJECTED", "updated_at": utc_now()}},
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "payment.reject",
        "target_type": "payment",
        "target_id": payment_id,
        "metadata": {"reason": payload.reason, "order_id": str(payment["order_id"])},
        "created_at": payment["verified_at"],
    })
    shipping_address = (order or {}).get("shipping_address") or {}
    await enqueue_store_notification(
        f"{payment['order_id']}:payment.rejected",
        "payment.rejected",
        {
            "order_id": str(payment["order_id"]),
            "order_number": (order or {}).get("order_number"),
            "customer_name": shipping_address.get("name"),
            "phone": shipping_address.get("phone"),
            "total": (order or {}).get("total"),
            "currency": (order or {}).get("currency", "USD"),
            "payment_method": (order or {}).get("payment_method"),
            "payment_status": "REJECTED",
            "order_status": (order or {}).get("order_status"),
        },
    )
    return {"payment_status": "REJECTED"}


class CouponCreate(BaseModel):
    code: str = Field(min_length=3, max_length=40)
    type: Literal["percent", "fixed"]
    value: Decimal = Field(gt=0)
    minimum_subtotal: Decimal = Field(default=Decimal("0"), ge=0)
    max_discount: Decimal | None = Field(default=None, gt=0)
    usage_limit: int | None = Field(default=None, gt=0)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    active: bool = True

    @field_validator("code")
    @classmethod
    def normalize_coupon_code(cls, value: str) -> str:
        value = value.strip().upper()
        if not value:
            raise ValueError("Coupon code must not be blank")
        return value


class CouponUpdate(BaseModel):
    value: Decimal | None = Field(default=None, gt=0)
    minimum_subtotal: Decimal | None = Field(default=None, ge=0)
    max_discount: Decimal | None = Field(default=None, gt=0)
    usage_limit: int | None = Field(default=None, gt=0)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    active: bool | None = None


@router.get("/coupons", dependencies=[Depends(require_permission("coupons.read"))])
async def admin_list_coupons(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    total = await db.coupons.count_documents({})
    rows = await db.coupons.find({}).sort(
        "created_at", -1
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.post("/coupons", status_code=201)
async def admin_create_coupon(
    payload: CouponCreate,
    actor=Depends(require_permission("coupons.manage")),
):
    if payload.type == "percent" and payload.value > 100:
        raise HTTPException(status_code=422, detail="Percent coupon cannot exceed 100")
    if payload.ends_at and payload.starts_at and payload.ends_at <= payload.starts_at:
        raise HTTPException(status_code=422, detail="Coupon end must be after start")
    now = utc_now()
    document = payload.model_dump()
    document.update({
        "value": float(payload.value),
        "minimum_subtotal": float(payload.minimum_subtotal),
        "max_discount": float(payload.max_discount) if payload.max_discount else None,
        "usage_count": 0,
        "created_at": now,
        "updated_at": now,
    })
    try:
        result = await db.coupons.insert_one(document)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Coupon code already exists") from None
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "coupon.create",
        "target_type": "coupon",
        "target_id": str(result.inserted_id),
        "metadata": {"code": payload.code, "type": payload.type},
        "created_at": now,
    })
    return {"id": str(result.inserted_id), "code": payload.code}


@router.patch("/coupons/{coupon_id}")
async def admin_update_coupon(
    coupon_id: str,
    payload: CouponUpdate,
    actor=Depends(require_permission("coupons.manage")),
):
    coupon_oid = object_id(coupon_id)
    coupon = await db.coupons.find_one({"_id": coupon_oid})
    if not coupon:
        raise HTTPException(status_code=404, detail="Coupon not found")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No coupon fields supplied")
    starts_at = updates.get("starts_at", coupon.get("starts_at"))
    ends_at = updates.get("ends_at", coupon.get("ends_at"))
    if ends_at and starts_at and ends_at <= starts_at:
        raise HTTPException(status_code=422, detail="Coupon end must be after start")
    if coupon.get("type") == "percent" and updates.get("value", coupon.get("value", 0)) > 100:
        raise HTTPException(status_code=422, detail="Percent coupon cannot exceed 100")
    for key in ("value", "minimum_subtotal", "max_discount"):
        if key in updates and updates[key] is not None:
            updates[key] = float(updates[key])
    updates["updated_at"] = utc_now()
    updated = await db.coupons.find_one_and_update(
        {"_id": coupon_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "coupon.update",
        "target_type": "coupon",
        "target_id": coupon_id,
        "metadata": {"code": coupon.get("code"), "updated_fields": list(updates)},
        "created_at": updates["updated_at"],
    })
    return serialize(updated)


@router.delete("/coupons/{coupon_id}")
async def admin_deactivate_coupon(
    coupon_id: str,
    actor=Depends(require_permission("coupons.manage")),
):
    coupon_oid = object_id(coupon_id)
    coupon = await db.coupons.find_one_and_update(
        {"_id": coupon_oid, "active": True},
        {"$set": {"active": False, "updated_at": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if not coupon:
        raise HTTPException(status_code=404, detail="Active coupon not found")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "coupon.deactivate",
        "target_type": "coupon",
        "target_id": coupon_id,
        "metadata": {"code": coupon.get("code")},
        "created_at": coupon["updated_at"],
    })
    return {"active": False, "id": coupon_id}


class ShippingZoneCreate(BaseModel):
    province: str = Field(min_length=1, max_length=100)
    district: str = Field(min_length=1, max_length=100)
    delivery_fee: Decimal = Field(ge=0)
    estimated_delivery: str = Field(default="", max_length=100)
    active: bool = True


class ShippingZoneUpdate(BaseModel):
    province: str | None = Field(default=None, min_length=1, max_length=100)
    district: str | None = Field(default=None, min_length=1, max_length=100)
    delivery_fee: Decimal | None = Field(default=None, ge=0)
    estimated_delivery: str | None = Field(default=None, max_length=100)
    active: bool | None = None


class ShippingMethodCreate(BaseModel):
    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    delivery_fee: Decimal = Field(ge=0)
    estimated_delivery: str = Field(default="", max_length=100)
    active: bool = True
    sort_order: int = Field(default=0, ge=0)

    @field_validator("code")
    @classmethod
    def normalize_method_code(cls, value: str) -> str:
        normalized = value.strip().lower().replace(" ", "-")
        if not normalized:
            raise ValueError("Shipping method code must not be blank")
        return normalized


class ShippingMethodUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    delivery_fee: Decimal | None = Field(default=None, ge=0)
    estimated_delivery: str | None = Field(default=None, max_length=100)
    active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0)


@router.get("/shipping/zones", dependencies=[Depends(require_permission("shipping.read"))])
async def admin_list_shipping_zones(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    total = await db.shipping_zones.count_documents({})
    rows = await db.shipping_zones.find({}).sort(
        [("province", 1), ("district", 1)]
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.post("/shipping/zones", status_code=201)
async def admin_create_shipping_zone(
    payload: ShippingZoneCreate,
    actor=Depends(require_permission("shipping.manage")),
):
    now = utc_now()
    document = {
        **payload.model_dump(),
        "delivery_fee": float(payload.delivery_fee),
        "created_at": now,
        "updated_at": now,
    }
    duplicate = await db.shipping_zones.find_one({
        "province": payload.province,
        "district": payload.district,
    })
    if duplicate:
        raise HTTPException(status_code=409, detail="Shipping zone already exists") from None
    result = await db.shipping_zones.insert_one(document)
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "shipping.zone.create",
        "target_type": "shipping_zone",
        "target_id": str(result.inserted_id),
        "metadata": {"province": payload.province, "district": payload.district},
        "created_at": now,
    })
    return {"id": str(result.inserted_id)}


@router.patch("/shipping/zones/{zone_id}")
async def admin_update_shipping_zone(
    zone_id: str,
    payload: ShippingZoneUpdate,
    actor=Depends(require_permission("shipping.manage")),
):
    zone_oid = object_id(zone_id)
    zone = await db.shipping_zones.find_one({"_id": zone_oid})
    if not zone:
        raise HTTPException(status_code=404, detail="Shipping zone not found")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No shipping zone fields supplied")
    province = updates.get("province", zone.get("province"))
    district = updates.get("district", zone.get("district"))
    duplicate = await db.shipping_zones.find_one({
        "province": province,
        "district": district,
        "_id": {"$ne": zone_oid},
    })
    if duplicate:
        raise HTTPException(status_code=409, detail="Shipping zone already exists")
    if "delivery_fee" in updates:
        updates["delivery_fee"] = float(updates["delivery_fee"])
    updates["updated_at"] = utc_now()
    updated = await db.shipping_zones.find_one_and_update(
        {"_id": zone_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "shipping.zone.update",
        "target_type": "shipping_zone",
        "target_id": zone_id,
        "metadata": {
            "old": {key: zone.get(key) for key in updates if key != "updated_at"},
            "new": {key: updated.get(key) for key in updates if key != "updated_at"},
        },
        "created_at": updates["updated_at"],
    })
    return serialize(updated)


@router.delete("/shipping/zones/{zone_id}")
async def admin_disable_shipping_zone(
    zone_id: str,
    actor=Depends(require_permission("shipping.manage")),
):
    zone = await db.shipping_zones.find_one_and_update(
        {"_id": object_id(zone_id), "active": True},
        {"$set": {"active": False, "updated_at": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if not zone:
        raise HTTPException(status_code=404, detail="Active shipping zone not found")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "shipping.zone.deactivate",
        "target_type": "shipping_zone",
        "target_id": zone_id,
        "metadata": {"province": zone.get("province"), "district": zone.get("district")},
        "created_at": zone["updated_at"],
    })
    return {"active": False, "id": zone_id}


@router.get("/shipping/methods", dependencies=[Depends(require_permission("shipping.read"))])
async def admin_list_shipping_methods(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    total = await db.shipping_methods.count_documents({})
    rows = await db.shipping_methods.find({}).sort(
        [("sort_order", 1), ("name", 1)]
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": serialize(rows), "page": page, "limit": limit, "total": total}


@router.post("/shipping/methods", status_code=201)
async def admin_create_shipping_method(
    payload: ShippingMethodCreate,
    actor=Depends(require_permission("shipping.manage")),
):
    now = utc_now()
    document = payload.model_dump()
    document["delivery_fee"] = float(document["delivery_fee"])
    document["created_at"] = now
    document["updated_at"] = now
    try:
        result = await db.shipping_methods.insert_one(document)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Shipping method code already exists") from None
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "shipping.method.create",
        "target_type": "shipping_method",
        "target_id": str(result.inserted_id),
        "metadata": {"code": payload.code, "name": payload.name},
        "created_at": now,
    })
    return {"id": str(result.inserted_id)}


@router.patch("/shipping/methods/{method_id}")
async def admin_update_shipping_method(
    method_id: str,
    payload: ShippingMethodUpdate,
    actor=Depends(require_permission("shipping.manage")),
):
    method_oid = object_id(method_id)
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No shipping method fields supplied")
    if "delivery_fee" in updates:
        updates["delivery_fee"] = float(updates["delivery_fee"])
    updates["updated_at"] = utc_now()
    method = await db.shipping_methods.find_one_and_update(
        {"_id": method_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    if not method:
        raise HTTPException(status_code=404, detail="Shipping method not found")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "shipping.method.update",
        "target_type": "shipping_method",
        "target_id": method_id,
        "metadata": {"updated_fields": [key for key in updates if key != "updated_at"]},
        "created_at": updates["updated_at"],
    })
    return serialize(method)


@router.delete("/shipping/methods/{method_id}")
async def admin_disable_shipping_method(
    method_id: str,
    actor=Depends(require_permission("shipping.manage")),
):
    updated = await db.shipping_methods.find_one_and_update(
        {"_id": object_id(method_id), "active": True},
        {"$set": {"active": False, "updated_at": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Active shipping method not found")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "shipping.method.deactivate",
        "target_type": "shipping_method",
        "target_id": method_id,
        "metadata": {"code": updated.get("code")},
        "created_at": updated["updated_at"],
    })
    return {"active": False, "id": method_id}


@router.get("/settings", dependencies=[Depends(require_permission("settings.manage"))])
async def get_store_settings():
    settings_doc = await db.store_settings.find_one({"_id": "all_fashion"})
    if not settings_doc:
        return {
            "store_name": "All Fashion",
            "currency": "USD",
            "language": "en",
            "payment_methods": ["ABA_KHQR", "ABA_PAYWAY", "COD"],
            "notifications_enabled": True,
        }
    return serialize(settings_doc)


class StoreSettingsUpdate(BaseModel):
    store_name: str | None = Field(default=None, min_length=1, max_length=100)
    logo_url: str | None = Field(default=None, max_length=2048)
    currency: Literal["USD", "KHR"] | None = None
    language: Literal["en", "km"] | None = None
    payment_methods: list[Literal["ABA_KHQR", "ABA_PAYWAY", "COD"]] | None = None
    notifications_enabled: bool | None = None


@router.patch("/settings")
async def update_store_settings(
    payload: StoreSettingsUpdate,
    actor=Depends(require_permission("settings.manage")),
):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No store settings supplied")
    now = utc_now()
    before = await db.store_settings.find_one({"_id": "all_fashion"})
    await db.store_settings.update_one(
        {"_id": "all_fashion"},
        {
            "$set": {**updates, "updated_at": now},
            "$setOnInsert": {"created_at": now},
        },
        upsert=True,
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "settings.update",
        "target_type": "store_settings",
        "target_id": "all_fashion",
        "metadata": {
            "old": {key: before.get(key) for key in updates} if before else {},
            "new": updates,
        },
        "created_at": now,
    })
    return await get_store_settings()


class CategoryCreate(BaseModel):
    name_km: str = Field(min_length=1, max_length=100)
    name_en: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=120)
    parent_id: str | None = None
    image: str | None = Field(default=None, max_length=2048)
    status: Literal["active", "inactive", "archived"] = "active"
    sort_order: int = Field(default=0, ge=0)

    @field_validator("slug")
    @classmethod
    def normalize_slug(cls, value: str) -> str:
        value = value.strip().lower().replace(" ", "-")
        if not value:
            raise ValueError("Category slug must not be blank")
        return value


class CategoryUpdate(BaseModel):
    name_km: str | None = Field(default=None, min_length=1, max_length=100)
    name_en: str | None = Field(default=None, min_length=1, max_length=100)
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    parent_id: str | None = None
    image: str | None = Field(default=None, max_length=2048)
    status: Literal["active", "inactive", "archived"] | None = None
    sort_order: int | None = Field(default=None, ge=0)

    @field_validator("slug")
    @classmethod
    def normalize_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower().replace(" ", "-")
        if not value:
            raise ValueError("Category slug must not be blank")
        return value


ADMIN_PERMISSIONS = {
    "products.read", "products.create", "products.update", "products.delete", "products.publish",
    "categories.read", "categories.create", "categories.update", "categories.delete",
    "inventory.read", "inventory.adjust", "inventory.stock_in", "inventory.stock_out",
    "orders.read", "orders.confirm", "orders.reject", "orders.pack", "orders.ship", "orders.complete",
    "payments.read", "payments.verify", "payments.reject", "payments.refund",
    "customers.read", "coupons.read", "coupons.manage", "shipping.read", "shipping.manage",
    "reports.read", "staff.read", "staff.manage", "settings.manage", "audit_logs.read",
}


class AdminCreate(BaseModel):
    telegram_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=100)
    role: Literal["owner", "manager", "staff"] = "staff"
    permissions: list[str] = Field(default_factory=list, max_length=30)
    status: Literal["active", "inactive"] = "active"

    @field_validator("permissions")
    @classmethod
    def validate_permissions(cls, values: list[str]) -> list[str]:
        if "*" in values or any(permission not in ADMIN_PERMISSIONS for permission in values):
            raise ValueError("Unknown or reserved admin permission")
        return sorted(set(values))


class AdminUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    role: Literal["owner", "manager", "staff"] | None = None
    permissions: list[str] | None = Field(default=None, max_length=30)
    status: Literal["active", "inactive"] | None = None

    @field_validator("permissions")
    @classmethod
    def validate_permissions(cls, values: list[str] | None) -> list[str] | None:
        if values is not None and (
            "*" in values or any(permission not in ADMIN_PERMISSIONS for permission in values)
        ):
            raise ValueError("Unknown or reserved admin permission")
        return sorted(set(values)) if values is not None else None


def _require_owner(actor: dict) -> None:
    if actor["admin"].get("role") != "owner":
        raise HTTPException(status_code=403, detail="Owner role required")


@router.get("/admins", dependencies=[Depends(require_permission("staff.read"))])
async def list_admins(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    query = {}
    total = await db.admins.count_documents(query)
    rows = await db.admins.find(
        query,
        {"telegram_id": 1, "name": 1, "role": 1, "permissions": 1, "status": 1, "created_at": 1, "updated_at": 1},
    ).sort([("created_at", -1)]).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {
        "items": [serialize(row) for row in rows],
        "page": page,
        "limit": limit,
        "total": total,
    }


@router.post("/admins", status_code=201)
async def create_admin(
    payload: AdminCreate,
    actor=Depends(require_permission("staff.manage")),
):
    _require_owner(actor)
    if payload.role == "owner" and actor["admin"].get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only an Owner can grant Owner privileges")
    if await db.admins.find_one({"telegram_id": payload.telegram_id}):
        raise HTTPException(status_code=409, detail="Admin already exists")

    now = utc_now()
    document = {
        "telegram_id": payload.telegram_id,
        "name": payload.name,
        "role": payload.role,
        "permissions": ["*"] if payload.role == "owner" else payload.permissions,
        "status": payload.status,
        "created_at": now,
        "updated_at": now,
    }
    result = await db.admins.insert_one(document)
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "admin.create",
        "target_type": "admin",
        "target_id": str(result.inserted_id),
        "metadata": {
            "telegram_id": payload.telegram_id,
            "role": payload.role,
            "permissions": document["permissions"],
        },
        "created_at": now,
    })
    return {"id": str(result.inserted_id), "telegram_id": payload.telegram_id}


@router.patch("/admins/{admin_id}")
async def update_admin(
    admin_id: str,
    payload: AdminUpdate,
    actor=Depends(require_permission("staff.manage")),
):
    _require_owner(actor)
    admin_oid = object_id(admin_id)
    target = await db.admins.find_one({"_id": admin_oid})
    if not target:
        raise HTTPException(status_code=404, detail="Admin not found")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No admin fields supplied")
    if "role" in updates:
        updates["permissions"] = (
            ["*"] if updates["role"] == "owner"
            else updates.get("permissions", [])
        )
    elif updates.get("permissions") is not None and target.get("role") == "owner":
        raise HTTPException(status_code=400, detail="Owner permissions are not configurable")
    if (
        target.get("telegram_id") == actor["telegram_id"]
        and updates.get("status") == "inactive"
    ):
        raise HTTPException(status_code=400, detail="An Owner cannot deactivate their own account")

    now = utc_now()
    updates["updated_at"] = now
    updated = await db.admins.find_one_and_update(
        {"_id": admin_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "admin.update",
        "target_type": "admin",
        "target_id": admin_id,
        "metadata": {
            "old": {key: target.get(key) for key in updates if key != "updated_at"},
            "new": {key: updated.get(key) for key in updates if key != "updated_at"},
        },
        "created_at": now,
    })
    return serialize(updated)


@router.get("/audit-logs", dependencies=[Depends(require_permission("audit_logs.read"))])
async def list_audit_logs(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
):
    total = await db.audit_logs.count_documents({})
    rows = await db.audit_logs.find(
        {},
        {"actor_id": 1, "action": 1, "target_type": 1, "target_id": 1, "metadata": 1, "created_at": 1},
    ).sort("created_at", -1).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {
        "items": [serialize(row) for row in rows],
        "page": page,
        "limit": limit,
        "total": total,
    }


@router.get("/categories", dependencies=[Depends(require_permission("categories.read"))])
async def admin_list_categories(
    status: str | None = None,
    parent_id: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=100, ge=1, le=500),
):
    query = {}
    if status:
        query["status"] = status
    if parent_id:
        query["parent_id"] = parent_id
    total = await db.categories.count_documents(query)
    rows = await db.categories.find(query).sort(
        [("sort_order", 1), ("name_en", 1)]
    ).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": [serialize(row) for row in rows], "page": page, "limit": limit, "total": total}


@router.post("/categories")
async def admin_create_category(
    payload: CategoryCreate,
    actor=Depends(require_permission("categories.create")),
):
    existing = await db.categories.find_one({"slug": payload.slug})
    if existing:
        raise HTTPException(status_code=409, detail="Category slug already exists")
    parent_id = None
    if payload.parent_id:
        parent = await db.categories.find_one({"_id": object_id(payload.parent_id)})
        if not parent:
            raise HTTPException(status_code=400, detail="Parent category not found")
        parent_id = payload.parent_id
    now = utc_now()
    document = {
        **payload.model_dump(exclude={"parent_id"}),
        "parent_id": parent_id,
        "created_at": now,
        "updated_at": now,
    }
    result = await db.categories.insert_one(document)
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "category.create",
        "target_type": "category",
        "target_id": str(result.inserted_id),
        "metadata": {
            "name_en": payload.name_en,
            "name_km": payload.name_km,
            "slug": payload.slug,
        },
        "created_at": now,
    })
    return {"id": str(result.inserted_id), "slug": payload.slug}


@router.get("/categories/{category_id}", dependencies=[Depends(require_permission("categories.read"))])
async def admin_get_category(category_id: str):
    category = await db.categories.find_one({"_id": object_id(category_id)})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    return serialize(category)


@router.patch("/categories/{category_id}")
async def admin_update_category(
    category_id: str,
    payload: CategoryUpdate,
    actor=Depends(require_permission("categories.update")),
):
    category_oid = object_id(category_id)
    category = await db.categories.find_one({"_id": category_oid})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    updates = payload.model_dump(exclude_unset=True)
    if "slug" in updates:
        duplicate = await db.categories.find_one({"slug": updates["slug"], "_id": {"$ne": category_oid}})
        if duplicate:
            raise HTTPException(status_code=409, detail="Category slug already exists")
    if "parent_id" in updates:
        parent_id = updates["parent_id"]
        if parent_id:
            if parent_id == category_id:
                raise HTTPException(status_code=400, detail="Category cannot be its own parent")
            parent = await db.categories.find_one({"_id": object_id(parent_id)})
            if not parent:
                raise HTTPException(status_code=400, detail="Parent category not found")
        updates["parent_id"] = parent_id
    updates["updated_at"] = utc_now()
    updated = await db.categories.find_one_and_update(
        {"_id": category_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "category.update",
        "target_type": "category",
        "target_id": category_id,
        "metadata": {
            "old": {key: category.get(key) for key in updates if key != "updated_at"},
            "new": {key: updated.get(key) for key in updates if key != "updated_at"},
        },
        "created_at": updates["updated_at"],
    })
    return serialize(updated)


@router.delete("/categories/{category_id}")
async def admin_delete_category(
    category_id: str,
    actor=Depends(require_permission("categories.delete")),
):
    category_oid = object_id(category_id)
    used_by_products = await db.products.count_documents({"category_id": category_id})
    used_by_subcategories = await db.categories.count_documents({"parent_id": category_id})
    if used_by_products or used_by_subcategories:
        raise HTTPException(
            status_code=409,
            detail="Category is in use by products or subcategories; reassign them before deletion",
        )
    deleted = await db.categories.find_one_and_delete({"_id": category_oid})
    if not deleted:
        raise HTTPException(status_code=404, detail="Category not found")
    await db.audit_logs.insert_one({
        "actor_id": actor["telegram_id"],
        "action": "category.delete",
        "target_type": "category",
        "target_id": category_id,
        "metadata": {"slug": deleted.get("slug"), "name_en": deleted.get("name_en")},
        "created_at": utc_now(),
    })
    return {"deleted": True, "id": category_id}
