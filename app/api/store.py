from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Literal
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from pydantic import BaseModel, Field

from app.database import db
from app.config import settings
from app.rbac import get_active_admin, permission_allowed, require_permission
from app.services.store_notifications import (
    enqueue_inventory_transition,
    enqueue_store_notification,
)
from app.security import (
    create_session_token,
    require_store_session,
    verify_telegram_init_data,
)


router = APIRouter(prefix="/api/v1")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calculate_coupon_discount(subtotal: Decimal, coupon: dict, now: datetime) -> Decimal:
    if coupon.get("starts_at") and now < coupon["starts_at"]:
        raise HTTPException(status_code=400, detail="Coupon is not active")
    if coupon.get("ends_at") and now > coupon["ends_at"]:
        raise HTTPException(status_code=400, detail="Coupon has expired")
    if subtotal < Decimal(str(coupon.get("minimum_subtotal", 0))):
        raise HTTPException(status_code=400, detail="Coupon minimum subtotal is not met")
    usage_limit = coupon.get("usage_limit")
    if usage_limit is not None and coupon.get("usage_count", 0) >= usage_limit:
        raise HTTPException(status_code=400, detail="Coupon usage limit has been reached")
    if coupon["type"] == "percent":
        discount = money(subtotal * Decimal(str(coupon["value"])) / Decimal("100"))
    else:
        discount = money(Decimal(str(coupon["value"])))
    discount = min(discount, subtotal)
    if coupon.get("max_discount") is not None:
        discount = min(discount, Decimal(str(coupon["max_discount"])))
    return discount


def oid(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        raise HTTPException(status_code=400, detail="Invalid resource ID") from None


async def get_or_create_store_user(telegram_id: int, telegram_user: dict) -> dict:
    now = utc_now()
    user = await db.users.find_one_and_update(
        {"telegram_id": telegram_id},
        {
            "$set": {
                "telegram": telegram_user,
                "first_name": telegram_user.get("first_name"),
                "last_name": telegram_user.get("last_name"),
                "username": telegram_user.get("username"),
                "language_code": telegram_user.get("language_code"),
                "updated_at": now,
            },
            "$setOnInsert": {
                "telegram_id": telegram_id,
                "language_preference": telegram_user.get("language_code", "en"),
                "status": "active",
                "created_at": now,
            },
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return user


class TelegramAuthIn(BaseModel):
    init_data: str = Field(min_length=1, max_length=16384)


@router.post("/auth/telegram")
async def telegram_auth(payload: TelegramAuthIn):
    identity = verify_telegram_init_data(payload.init_data)
    user = await get_or_create_store_user(
        identity["telegram_id"], identity["telegram_user"]
    )
    return {
        "access_token": create_session_token(identity["telegram_id"]),
        "token_type": "bearer",
        "user": {
            "id": str(user["_id"]),
            "telegram_id": identity["telegram_id"],
            "first_name": user.get("first_name"),
            "language_preference": user.get("language_preference", "en"),
        },
    }


class CategoryIn(BaseModel):
    name_km: str = Field(min_length=1, max_length=100)
    name_en: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=100)
    status: Literal["active", "archived"] = "active"
    sort_order: int = Field(default=0, ge=0)


@router.get("/categories")
async def list_categories(status: str = "active", parent_id: str | None = None):
    query = {"status": status}
    if parent_id:
        query["parent_id"] = parent_id
    rows = await db.categories.find(query).sort("sort_order", 1).to_list(200)
    return [{**row, "_id": str(row["_id"])} for row in rows]


@router.post("/categories")
async def create_category(
    payload: CategoryIn,
    admin=Depends(require_permission("categories.create")),
):
    now = utc_now()
    result = await db.categories.insert_one({
        **payload.model_dump(),
        "created_at": now,
        "updated_at": now,
    })
    return {"id": str(result.inserted_id)}


class VariantIn(BaseModel):
    sku: str = Field(min_length=1, max_length=80)
    size: str = Field(min_length=1, max_length=40)
    color: str = Field(min_length=1, max_length=40)
    stock: int = Field(default=0, ge=0)
    reserved_stock: int = Field(default=0, ge=0)
    price_adjustment: Decimal = Field(default=Decimal("0"))
    active: bool = True


class ProductIn(BaseModel):
    name_km: str = Field(min_length=1, max_length=200)
    name_en: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=220)
    description_km: str = Field(default="", max_length=5000)
    description_en: str = Field(default="", max_length=5000)
    category_id: str
    collection_id: str | None = None
    images: list[str] = Field(default_factory=list, max_length=20)
    base_price: Decimal = Field(gt=0)
    sale_price: Decimal | None = Field(default=None, gt=0)
    currency: Literal["KHR", "USD"] = "USD"
    low_stock_threshold: int = Field(default=5, ge=0, le=100000)
    variants: list[VariantIn] = Field(default_factory=list, max_length=200)
    status: Literal["active", "draft", "archived"] = "draft"
    featured: bool = False


@router.get("/products")
async def list_products(
    category_id: str | None = None,
    search: str | None = None,
    size: str | None = None,
    color: str | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    sort: Literal["newest", "price_asc", "price_desc", "featured"] = "newest",
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
):
    query: dict = {"status": "active"}
    if category_id:
        query["category_id"] = category_id
    if search:
        query["$text"] = {"$search": search}
    if size or color:
        variant_query: dict = {}
        if size:
            variant_query["size"] = size
        if color:
            variant_query["color"] = color
        variant_ids = await db.product_variants.find(variant_query, {"product_id": 1}).to_list(1000)
        query["_id"] = {"$in": [row["product_id"] for row in variant_ids]}
    if min_price is not None:
        query["base_price"] = {"$gte": float(min_price)}
    if max_price is not None:
        query.setdefault("base_price", {})["$lte"] = float(max_price)

    sort_spec = [("created_at", -1)]
    if sort == "price_asc":
        sort_spec = [("sale_price", 1)]
    elif sort == "price_desc":
        sort_spec = [("sale_price", -1)]
    elif sort == "featured":
        sort_spec = [("featured", -1), ("created_at", -1)]

    total = await db.products.count_documents(query)
    rows = await db.products.find(query).sort(sort_spec).skip((page - 1) * limit).limit(limit).to_list(limit)
    return {"items": [{**row, "_id": str(row["_id"])} for row in rows], "page": page, "limit": limit, "total": total}


@router.get("/products/{product_id}")
async def get_product(product_id: str):
    product = await db.products.find_one({"_id": oid(product_id), "status": "active"})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    variants = await db.product_variants.find({"product_id": oid(product_id), "active": True}).to_list(200)
    return {
        **product,
        "_id": str(product["_id"]),
        "variants": [{**row, "_id": str(row["_id"])} for row in variants],
    }


@router.post("/products")
async def create_product(
    payload: ProductIn,
    admin=Depends(require_permission("products.create")),
):
    now = utc_now()
    product_doc = payload.model_dump(exclude={"variants"})
    product_doc["slug"] = re.sub(
        r"[^a-z0-9]+",
        "-",
        (payload.slug or payload.name_en).casefold(),
    ).strip("-")
    product_doc.update({
        "category_id": payload.category_id,
        "collection_id": payload.collection_id,
        "base_price": float(payload.base_price),
        "sale_price": float(payload.sale_price) if payload.sale_price is not None else None,
        "created_at": now,
        "updated_at": now,
    })
    try:
        result = await db.products.insert_one(product_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Product slug already exists") from None
    for variant in payload.variants:
        await db.product_variants.insert_one({
            **variant.model_dump(),
            "product_id": result.inserted_id,
            "price_adjustment": float(variant.price_adjustment),
            "created_at": now,
            "updated_at": now,
        })
    await db.audit_logs.insert_one({
        "actor_id": admin["telegram_id"],
        "action": "product.create",
        "target_type": "product",
        "target_id": str(result.inserted_id),
        "metadata": {
            "name_en": payload.name_en,
            "name_km": payload.name_km,
            "category_id": payload.category_id,
            "variant_count": len(payload.variants),
        },
        "created_at": now,
    })
    return {"id": str(result.inserted_id)}


class CartItemIn(BaseModel):
    product_id: str
    variant_id: str
    quantity: int = Field(ge=1, le=20)


@router.get("/cart")
async def get_cart(session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    cart = await db.carts.find_one({"user_id": user["_id"]})
    return {"items": cart.get("items", []) if cart else []}


@router.put("/cart/items")
async def add_cart_item(payload: CartItemIn, session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    variant = await db.product_variants.find_one({
        "_id": oid(payload.variant_id),
        "product_id": oid(payload.product_id),
        "active": True,
    })
    if not variant:
        raise HTTPException(status_code=404, detail="Product variant not found")
    available = variant["stock"] - variant.get("reserved_stock", 0)
    if payload.quantity > available:
        raise HTTPException(status_code=409, detail="Requested quantity exceeds available stock")
    key = f"{payload.product_id}:{payload.variant_id}"
    cart = await db.carts.find_one({"user_id": user["_id"]})
    items = cart.get("items", []) if cart else []
    for item in items:
        if f"{item['product_id']}:{item['variant_id']}" == key:
            item["quantity"] = payload.quantity
            break
    else:
        items.append({
            "product_id": payload.product_id,
            "variant_id": payload.variant_id,
            "quantity": payload.quantity,
        })
    await db.carts.update_one(
        {"user_id": user["_id"]},
        {"$set": {"items": items, "updated_at": utc_now()}, "$setOnInsert": {"created_at": utc_now()}},
        upsert=True,
    )
    return {"items": items}


@router.delete("/cart/items/{variant_id}")
async def remove_cart_item(variant_id: str, session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    cart = await db.carts.find_one({"user_id": user["_id"]})
    items = [item for item in (cart.get("items", []) if cart else []) if item["variant_id"] != variant_id]
    await db.carts.update_one(
        {"user_id": user["_id"]},
        {"$set": {"items": items, "updated_at": utc_now()}},
        upsert=True,
    )
    return {"items": items}


class ShippingAddress(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=8, max_length=30)
    address: str = Field(min_length=1, max_length=500)
    province: str = Field(min_length=1, max_length=100)
    district: str = Field(min_length=1, max_length=100)
    instructions: str = Field(default="", max_length=500)


class CheckoutIn(BaseModel):
    shipping_address: ShippingAddress
    payment_method: Literal["ABA_KHQR", "ABA_PAYWAY", "COD"]
    coupon_code: str | None = Field(default=None, max_length=40)
    shipping_method_id: str | None = None


@router.post("/checkout")
async def checkout(
    payload: CheckoutIn,
    session=Depends(require_store_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key header is required")
    user = await get_store_user(session["telegram_id"])
    existing = await db.checkout_idempotency.find_one({"user_id": user["_id"], "key": idempotency_key})
    if existing:
        order = await db.orders.find_one({"_id": existing["order_id"]})
        if not order:
            raise HTTPException(status_code=409, detail="Existing checkout could not be resolved")
        return {"id": str(order["_id"]), "order_number": order["order_number"], "total": order["total"], "replayed": True}

    cart = await db.carts.find_one({"user_id": user["_id"]})
    items = cart.get("items", []) if cart else []
    if not items:
        raise HTTPException(status_code=409, detail="Cart is empty")

    snapshots = []
    reserved_variants = []
    stock_transitions = []
    stock_before = {}
    subtotal = Decimal("0")
    for item in items:
        product = await db.products.find_one({"_id": oid(item["product_id"]), "status": "active"})
        variant = await db.product_variants.find_one({
            "_id": oid(item["variant_id"]),
            "product_id": oid(item["product_id"]),
            "active": True,
        })
        if not product or not variant:
            raise HTTPException(status_code=409, detail="Cart contains an unavailable product")
        quantity = int(item["quantity"])
        if quantity < 1:
            raise HTTPException(status_code=409, detail="Cart contains an invalid quantity")
        stock_before[variant["_id"]] = {
            "available": max(0, variant.get("stock", 0) - variant.get("reserved_stock", 0)),
            "threshold": product.get("low_stock_threshold", 5),
            "name": product.get("name_en") or product.get("name_km") or "Product",
            "sku": variant.get("sku") or "N/A",
        }
        unit_price = Decimal(str(product.get("sale_price") or product["base_price"])) + Decimal(str(variant.get("price_adjustment", 0)))
        line_total = money(unit_price * quantity)
        subtotal += line_total
        snapshots.append({
            "product_id": str(product["_id"]),
            "variant_id": str(variant["_id"]),
            "name_km": product["name_km"],
            "name_en": product["name_en"],
            "sku": variant["sku"],
            "size": variant["size"],
            "color": variant["color"],
            "quantity": quantity,
            "unit_price": float(money(unit_price)),
            "line_total": float(line_total),
            "image": product.get("images", [""])[0] if product.get("images") else None,
        })

    discount = Decimal("0")
    coupon = None
    if payload.coupon_code:
        coupon = await db.coupons.find_one({"code": payload.coupon_code.upper(), "active": True})
        if not coupon:
            raise HTTPException(status_code=400, detail="Invalid coupon")
        discount = calculate_coupon_discount(subtotal, coupon, utc_now())

    delivery_fee = Decimal("5")
    shipping_method = None
    zone = await db.shipping_zones.find_one({
        "province": payload.shipping_address.province,
        "district": payload.shipping_address.district,
        "active": True,
    })
    if zone:
        delivery_fee = Decimal(str(zone["delivery_fee"]))
    if payload.shipping_method_id:
        shipping_method = await db.shipping_methods.find_one({
            "_id": oid(payload.shipping_method_id),
            "active": True,
        })
        if not shipping_method:
            raise HTTPException(status_code=400, detail="Selected shipping method is unavailable")
        delivery_fee = Decimal(str(shipping_method["delivery_fee"]))
    total = money(subtotal - discount + delivery_fee)
    order_number = f"FS-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid4().hex[:8].upper()}"
    now = utc_now()
    for item in snapshots:
        variant_id = oid(item["variant_id"])
        quantity = item["quantity"]
        updated = await db.product_variants.find_one_and_update(
            {
                "_id": variant_id,
                "$expr": {"$gte": [{"$subtract": ["$stock", "$reserved_stock"]}, quantity]},
            },
            {"$inc": {"reserved_stock": quantity}, "$set": {"updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            for reserved_id, reserved_quantity in reserved_variants:
                await db.product_variants.update_one(
                    {"_id": reserved_id, "reserved_stock": {"$gte": reserved_quantity}},
                    {"$inc": {"reserved_stock": -reserved_quantity}, "$set": {"updated_at": now}},
                )
            raise HTTPException(status_code=409, detail="Not enough stock for one or more cart items")
        reserved_variants.append((variant_id, quantity))
        before = stock_before.get(variant_id, {})
        available_after = max(
            0,
            updated.get("stock", 0) - updated.get("reserved_stock", 0),
        )
        if (
            before
            and (
                available_after == 0 < before["available"]
                or before["available"] > before["threshold"] >= available_after
            )
        ):
            stock_transitions.append({
                "variant_id": str(variant_id),
                "name": before["name"],
                "sku": before["sku"],
                "available": available_after,
                "threshold": before["threshold"],
            })

    order_doc = {
        "order_number": order_number,
        "customer_id": user["_id"],
        "items": snapshots,
        "subtotal": float(subtotal),
        "discount": float(discount),
        "delivery_fee": float(delivery_fee),
        "total": float(total),
        "currency": "USD",
        "payment_method": payload.payment_method,
        "shipping_method": (
            {
                "id": str(shipping_method["_id"]),
                "code": shipping_method["code"],
                "name": shipping_method["name"],
            }
            if shipping_method
            else None
        ),
        "payment_status": "PENDING",
        "order_status": "PENDING",
        "coupon_code": coupon["code"] if coupon else None,
        "shipping_address": payload.shipping_address.model_dump(),
        "created_at": now,
        "updated_at": now,
    }
    try:
        result = await db.orders.insert_one(order_doc)
        await db.carts.update_one({"user_id": user["_id"]}, {"$set": {"items": [], "updated_at": now}})
        await db.checkout_idempotency.insert_one({
            "user_id": user["_id"],
            "key": idempotency_key,
            "order_id": result.inserted_id,
            "created_at": now,
        })
    except DuplicateKeyError:
        await db.orders.delete_one({"_id": result.inserted_id})
        for reserved_id, reserved_quantity in reserved_variants:
            await db.product_variants.update_one(
                {"_id": reserved_id, "reserved_stock": {"$gte": reserved_quantity}},
                {"$inc": {"reserved_stock": -reserved_quantity}, "$set": {"updated_at": utc_now()}},
            )
        existing = await db.checkout_idempotency.find_one({"user_id": user["_id"], "key": idempotency_key})
        order = await db.orders.find_one({"_id": existing["order_id"]}) if existing else None
        if not order:
            raise HTTPException(status_code=409, detail="Duplicate checkout could not be resolved")
        return {"id": str(order["_id"]), "order_number": order["order_number"], "total": order["total"], "replayed": True}

    if coupon:
        coupon_filter = {"_id": coupon["_id"], "active": True}
        usage_limit = coupon.get("usage_limit")
        if usage_limit is not None:
            coupon_filter["$expr"] = {
                "$lt": [{"$ifNull": ["$usage_count", 0]}, usage_limit],
            }
        redeemed = await db.coupons.find_one_and_update(
            coupon_filter,
            {"$inc": {"usage_count": 1}, "$set": {"updated_at": now}},
            return_document=ReturnDocument.AFTER,
        )
        if not redeemed:
            await db.orders.delete_one({"_id": result.inserted_id})
            await db.checkout_idempotency.delete_one({
                "user_id": user["_id"],
                "key": idempotency_key,
            })
            await db.carts.update_one(
                {"user_id": user["_id"]},
                {"$set": {"items": items, "updated_at": utc_now()}},
            )
            for reserved_id, reserved_quantity in reserved_variants:
                await db.product_variants.update_one(
                    {"_id": reserved_id, "reserved_stock": {"$gte": reserved_quantity}},
                    {"$inc": {"reserved_stock": -reserved_quantity}, "$set": {"updated_at": utc_now()}},
                )
            raise HTTPException(status_code=400, detail="Coupon usage limit has been reached")

    try:
        await db.payments.insert_one({
            "order_id": result.inserted_id,
            "provider": "ABA" if payload.payment_method in ("ABA_KHQR", "ABA_PAYWAY") else "COD",
            "amount": float(total),
            "currency": "USD",
            "status": "PENDING",
            "callback_verified": False,
            "created_at": now,
            "updated_at": now,
        })
    except PyMongoError:
        await db.orders.delete_one({"_id": result.inserted_id})
        await db.checkout_idempotency.delete_one({
            "user_id": user["_id"],
            "key": idempotency_key,
        })
        await db.carts.update_one(
            {"user_id": user["_id"]},
            {"$set": {"items": items, "updated_at": utc_now()}},
        )
        if coupon:
            await db.coupons.update_one(
                {"_id": coupon["_id"], "usage_count": {"$gt": 0}},
                {"$inc": {"usage_count": -1}, "$set": {"updated_at": utc_now()}},
            )
        for reserved_id, reserved_quantity in reserved_variants:
            await db.product_variants.update_one(
                {"_id": reserved_id, "reserved_stock": {"$gte": reserved_quantity}},
                {"$inc": {"reserved_stock": -reserved_quantity}, "$set": {"updated_at": utc_now()}},
            )
        raise
    order_notification = {
        "order_id": str(result.inserted_id),
        "order_number": order_number,
        "customer_name": payload.shipping_address.name,
        "phone": payload.shipping_address.phone,
        "item_count": sum(item["quantity"] for item in snapshots),
        "total": float(total),
        "currency": "USD",
        "payment_method": payload.payment_method,
        "payment_status": "PENDING",
        "order_status": "PENDING",
    }
    await enqueue_store_notification(
        f"{result.inserted_id}:order.new",
        "order.new",
        order_notification,
    )
    await enqueue_store_notification(
        f"{result.inserted_id}:payment.pending",
        "payment.pending",
        order_notification,
    )
    for transition in stock_transitions:
        event_state = "out" if transition["available"] == 0 else "low"
        await enqueue_inventory_transition(
            (
                f"inventory:{transition['variant_id']}:"
                f"{now.date().isoformat()}:{event_state}"
            ),
            product_name=transition["name"],
            sku=transition["sku"],
            old_available=stock_before[oid(transition["variant_id"])]["available"],
            new_available=transition["available"],
            threshold=transition["threshold"],
        )
    return {"id": str(result.inserted_id), "order_number": order_number, "total": float(total), "replayed": False}


@router.get("/orders")
async def list_orders(session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    rows = await db.orders.find({"customer_id": user["_id"]}).sort("created_at", -1).to_list(100)
    return [{"id": str(row["_id"]), **{k: v for k, v in row.items() if k not in ("_id", "customer_id")}} for row in rows]


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: str, session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    order = await db.orders.find_one({"_id": oid(order_id), "customer_id": user["_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order["order_status"] not in ("PENDING", "CONFIRMED"):
        raise HTTPException(status_code=409, detail="Order can no longer be cancelled")
    now = utc_now()
    await db.orders.update_one({"_id": oid(order_id)}, {"$set": {"order_status": "CANCELLED", "updated_at": now}})
    for item in order["items"]:
        await db.product_variants.update_one(
            {"_id": oid(item["variant_id"])},
            {"$inc": {"reserved_stock": -item["quantity"]}, "$set": {"updated_at": now}},
        )
    return {"status": "CANCELLED"}


class WishlistIn(BaseModel):
    product_id: str


@router.post("/wishlist")
async def add_wishlist(payload: WishlistIn, session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    await db.wishlists.update_one(
        {"user_id": user["_id"], "product_id": payload.product_id},
        {"$setOnInsert": {"created_at": utc_now()}},
        upsert=True,
    )
    return {"status": "saved"}


@router.get("/wishlist")
async def list_wishlist(session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    rows = await db.wishlists.find({"user_id": user["_id"]}).to_list(200)
    product_ids = [oid(row["product_id"]) for row in rows]
    products = await db.products.find({"_id": {"$in": product_ids}, "status": "active"}).to_list(200)
    return [{**row, "_id": str(row["_id"])} for row in products]


@router.delete("/wishlist/{product_id}")
async def remove_wishlist(product_id: str, session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    await db.wishlists.delete_one({"user_id": user["_id"], "product_id": product_id})
    return {"status": "removed"}


async def get_store_user(telegram_id: int) -> dict:
    user = await db.users.find_one({"telegram_id": telegram_id})
    if not user:
        raise HTTPException(status_code=401, detail="Store user not found")
    return user


class OrderStatusIn(BaseModel):
    order_status: Literal[
        "PENDING", "CONFIRMED", "PROCESSING", "PACKED", "SHIPPED",
        "COMPLETED", "DELIVERED", "CANCELLED", "REJECTED",
    ]


@router.get("/admin/orders")
async def admin_orders(
    status: Literal[
        "PENDING", "CONFIRMED", "PROCESSING", "PACKED", "SHIPPED",
        "COMPLETED", "DELIVERED", "CANCELLED", "REJECTED",
    ] | None = None,
    search: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=200, ge=1, le=200),
    session=Depends(require_store_session),
):
    admin = await get_active_admin(session["telegram_id"])
    if not admin or not permission_allowed(admin, "orders.read"):
        raise HTTPException(status_code=403, detail="Permission required: orders.read")
    query = {}
    if status:
        query["order_status"] = status
    if search and search.strip():
        pattern = re.escape(search.strip())
        query["$or"] = [
            {"order_number": {"$regex": pattern, "$options": "i"}},
            {"shipping_address.name": {"$regex": pattern, "$options": "i"}},
            {"shipping_address.phone": {"$regex": pattern, "$options": "i"}},
        ]
    if admin.get("role") == "staff":
        query["assigned_admin_id"] = session["telegram_id"]
    rows = await db.orders.find(query).sort("created_at", -1).skip(
        (page - 1) * limit
    ).limit(limit).to_list(limit)
    return [
        {
            "id": str(row["_id"]),
            **{
                key: value
                for key, value in row.items()
                if key not in {"_id", "customer_id"}
            },
        }
        for row in rows
    ]


@router.get("/admin/orders/{order_id}")
async def admin_order_detail(
    order_id: str,
    session=Depends(require_store_session),
):
    admin = await get_active_admin(session["telegram_id"])
    if not admin or not permission_allowed(admin, "orders.read"):
        raise HTTPException(status_code=403, detail="Permission required: orders.read")
    order = await db.orders.find_one({"_id": oid(order_id)})
    if not order or (
        admin.get("role") == "staff"
        and order.get("assigned_admin_id") != session["telegram_id"]
    ):
        raise HTTPException(status_code=404, detail="Order not found")
    return {
        "id": str(order["_id"]),
        **{
            key: value
            for key, value in order.items()
            if key not in {"_id", "customer_id"}
        },
    }


@router.patch("/admin/orders/{order_id}/status")
async def admin_update_order_status(order_id: str, payload: OrderStatusIn, session=Depends(require_store_session)):
    admin = await get_active_admin(session["telegram_id"])
    if not admin:
        raise HTTPException(status_code=403, detail="Active admin account required")
    permission_by_status = {
        "CONFIRMED": "orders.confirm",
        "CANCELLED": "orders.reject",
        "REJECTED": "orders.reject",
        "PROCESSING": "orders.confirm",
        "PACKED": "orders.pack",
        "SHIPPED": "orders.ship",
        "DELIVERED": "orders.complete",
        "COMPLETED": "orders.complete",
    }
    required_permission = permission_by_status.get(payload.order_status)
    if not required_permission or not permission_allowed(admin, required_permission):
        raise HTTPException(
            status_code=403,
            detail=f"Permission required: {required_permission or 'orders.update'}",
        )
    transitions = {
        "CONFIRMED": {"PENDING"},
        "CANCELLED": {"PENDING", "CONFIRMED"},
        "REJECTED": {"PENDING", "CONFIRMED"},
        "PROCESSING": {"CONFIRMED"},
        "PACKED": {"PROCESSING"},
        "SHIPPED": {"PROCESSING", "PACKED"},
        "COMPLETED": {"SHIPPED"},
        "DELIVERED": {"SHIPPED"},
    }
    order_id_value = oid(order_id)
    existing_order = await db.orders.find_one({"_id": order_id_value})
    if not existing_order:
        raise HTTPException(status_code=404, detail="Order not found")
    if (
        admin.get("role") == "staff"
        and existing_order.get("assigned_admin_id") != session["telegram_id"]
    ):
        raise HTTPException(status_code=404, detail="Order not found")
    previous_status = existing_order.get("order_status")
    if previous_status not in transitions[payload.order_status]:
        raise HTTPException(status_code=409, detail="Order status transition is not allowed")
    now = utc_now()
    order = await db.orders.find_one_and_update(
        {
            "_id": order_id_value,
            "order_status": previous_status,
        },
        {
            "$set": {"order_status": payload.order_status, "updated_at": now},
            "$push": {
                "timeline": {
                    "status": payload.order_status,
                    "actor_id": session["telegram_id"],
                    "created_at": now,
                }
            },
        },
        return_document=ReturnDocument.AFTER,
    )
    if not order:
        raise HTTPException(status_code=409, detail="Order status transition is not allowed")
    await db.audit_logs.insert_one({
        "actor_id": session["telegram_id"],
        "action": "order.status.update",
        "target_type": "order",
        "target_id": order_id,
        "metadata": {
            "old_status": previous_status,
            "order_status": payload.order_status,
        },
        "created_at": now,
    })
    notification_type = {
        "CONFIRMED": "order.confirmed",
        "SHIPPED": "order.shipped",
        "COMPLETED": "order.completed",
        "DELIVERED": "order.completed",
        "REJECTED": "order.rejected",
        "CANCELLED": "order.rejected",
    }.get(payload.order_status)
    if notification_type:
        shipping_address = order.get("shipping_address") or {}
        await enqueue_store_notification(
            f"{order_id}:status:{payload.order_status}",
            notification_type,
            {
                "order_id": order_id,
                "order_number": order.get("order_number"),
                "customer_name": shipping_address.get("name"),
                "phone": shipping_address.get("phone"),
                "total": order.get("total"),
                "currency": order.get("currency", "USD"),
                "payment_status": order.get("payment_status"),
                "order_status": payload.order_status,
            },
        )
    if payload.order_status in {"CANCELLED", "REJECTED"}:
        for item in order["items"]:
            await db.product_variants.update_one(
                {
                    "_id": oid(item["variant_id"]),
                    "reserved_stock": {"$gte": item["quantity"]},
                },
                {"$inc": {"reserved_stock": -item["quantity"]}, "$set": {"updated_at": now}},
            )
    return {"order_status": payload.order_status}


class InventoryAdjustmentIn(BaseModel):
    quantity_change: int = Field(ge=-100000, le=100000)
    reason: str = Field(min_length=1, max_length=300)


@router.post("/inventory/variants/{variant_id}/adjust")
async def adjust_inventory(variant_id: str, payload: InventoryAdjustmentIn, session=Depends(require_store_session)):
    admin = await get_active_admin(session["telegram_id"])
    if not admin or not permission_allowed(admin, "inventory.adjust"):
        raise HTTPException(status_code=403, detail="Permission required: inventory.adjust")
    now = utc_now()
    variant_id_value = oid(variant_id)
    variant_before = await db.product_variants.find_one({"_id": variant_id_value})
    variant = await db.product_variants.find_one_and_update(
        {
            "_id": variant_id_value,
            "$expr": {
                "$gte": [
                    {"$add": ["$stock", payload.quantity_change]},
                    {"$ifNull": ["$reserved_stock", 0]},
                ]
            },
        },
        {
            "$inc": {"stock": payload.quantity_change},
            "$set": {"updated_at": now},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not variant:
        exists = await db.product_variants.find_one(
            {"_id": variant_id_value}, {"_id": 1}
        )
        if not exists:
            raise HTTPException(status_code=404, detail="Variant not found")
        raise HTTPException(
            status_code=409,
            detail="Stock adjustment cannot reduce stock below reserved quantity",
        )
    stock = variant["stock"]
    await db.inventory_logs.insert_one({
        "variant_id": variant_id_value,
        "quantity_change": payload.quantity_change,
        "reason": payload.reason,
        "actor_id": session["telegram_id"],
        "created_at": now,
    })
    await db.audit_logs.insert_one({
        "actor_id": session["telegram_id"],
        "action": "inventory.adjust",
        "target_type": "variant",
        "target_id": variant_id,
        "metadata": {
            "quantity_change": payload.quantity_change,
            "reason": payload.reason,
            "stock": stock,
        },
        "created_at": now,
    })
    if variant_before:
        product = await db.products.find_one(
            {"_id": variant_before["product_id"]},
            {"name_en": 1, "name_km": 1, "low_stock_threshold": 1},
        )
        if product:
            threshold = product.get("low_stock_threshold", 5)
            old_available = max(
                0,
                variant_before.get("stock", 0) - variant_before.get("reserved_stock", 0),
            )
            new_available = max(
                0,
                variant.get("stock", 0) - variant.get("reserved_stock", 0),
            )
            event_state = "out" if new_available == 0 else "low"
            await enqueue_inventory_transition(
                (
                    f"inventory:{variant_id_value}:adjustment:{now.date().isoformat()}:"
                    f"{event_state}"
                ),
                product_name=product.get("name_en") or product.get("name_km") or "Product",
                sku=variant.get("sku") or "N/A",
                old_available=old_available,
                new_available=new_available,
                threshold=threshold,
            )
    return {"stock": stock}


@router.get("/admin/reports/overview")
async def reports_overview(session=Depends(require_store_session)):
    admin = await get_active_admin(session["telegram_id"])
    if not admin or not permission_allowed(admin, "reports.read"):
        raise HTTPException(status_code=403, detail="Permission required: reports.read")
    revenue = await db.orders.aggregate([
        {"$match": {"payment_status": "PAID"}},
        {"$group": {"_id": None, "revenue": {"$sum": "$total"}, "orders": {"$sum": 1}}},
    ]).to_list(1)
    pending = await db.orders.count_documents({"order_status": "PENDING"})
    customers = await db.users.count_documents({"status": {"$ne": "blocked"}})
    low_stock = await db.product_variants.count_documents({
        "$expr": {"$lte": [{"$subtract": ["$stock", "$reserved_stock"]}, 5]}
    })
    summary = revenue[0] if revenue else {"revenue": 0, "orders": 0}
    return {
        "revenue": summary["revenue"],
        "paid_orders": summary["orders"],
        "pending_orders": pending,
        "customers": customers,
        "low_stock_variants": low_stock,
    }


@router.get("/payments/{order_id}/status")
async def payment_status(order_id: str, session=Depends(require_store_session)):
    user = await get_store_user(session["telegram_id"])
    order = await db.orders.find_one({"_id": oid(order_id), "customer_id": user["_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    payment = await db.payments.find_one({"order_id": oid(order_id)})
    return payment or {"status": "PENDING", "provider": "ABA"}
