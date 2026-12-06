from typing import Iterable

from fastapi import Depends, HTTPException

from app.config import settings
from app.database import db
from app.security import require_store_session


OWNER_PERMISSIONS = {"*"}
ROLE_PERMISSIONS = {
    "owner": OWNER_PERMISSIONS,
    "manager": {
        "products.read", "products.create", "products.update", "products.delete",
        "products.publish",
        "categories.read", "categories.create", "categories.update", "categories.delete",
        "inventory.read", "inventory.adjust", "inventory.stock_in", "inventory.stock_out",
        "orders.read", "orders.confirm", "orders.reject", "orders.pack", "orders.ship", "orders.complete",
        "customers.read", "coupons.read", "coupons.manage",
        "shipping.read", "shipping.manage", "reports.read",
    },
    "staff": {
        "orders.read", "customers.read",
    },
}


async def get_active_admin(telegram_id: int) -> dict | None:
    admin = await db.admins.find_one({"telegram_id": telegram_id, "status": "active"})
    if admin:
        return admin
    bootstrap_ids = {
        int(value.strip())
        for value in settings.telegram_admin_ids.split(",")
        if value.strip().isdigit()
    }
    if telegram_id in bootstrap_ids:
        return {
            "telegram_id": telegram_id,
            "role": "owner",
            "permissions": ["*"],
            "status": "active",
            "bootstrap": True,
        }
    return None


def permission_allowed(admin: dict, permission: str) -> bool:
    configured = set(admin.get("permissions") or [])
    role = admin.get("role")
    configured.update(ROLE_PERMISSIONS.get(role, set()))
    return "*" in configured or permission in configured


def require_permission(permission: str):
    async def dependency(session=Depends(require_store_session)):
        admin = await get_active_admin(session["telegram_id"])
        if not admin:
            raise HTTPException(status_code=403, detail="Active admin account required")
        if not permission_allowed(admin, permission):
            raise HTTPException(status_code=403, detail=f"Permission required: {permission}")
        return {"telegram_id": session["telegram_id"], "admin": admin}
    return dependency
