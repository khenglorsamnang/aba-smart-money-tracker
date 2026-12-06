"""Seed initial category data only. Safe to rerun."""

import asyncio
from datetime import datetime, timezone
from pymongo import ReturnDocument

from app.database import db


SEED_CATEGORIES = [
    ("Men", "Men", "men", ["T-Shirt", "Shirt", "Pants", "Hoodie"]),
    ("Women", "ស្រ្តី", "women", ["Dress", "Top", "Skirt", "Pants"]),
    ("Unisex", "Unisex", "unisex", ["T-Shirt", "Hoodie", "Jacket"]),
    ("Streetwear", "Streetwear", "streetwear", ["Oversized", "Cargo", "Joggers"]),
    ("Shoes", "ស្បែកជើង", "shoes", ["Sneakers", "Sandals"]),
    ("Accessories", "គ្រឿងបន្លាស់", "accessories", ["Bags", "Caps", "Belts"]),
]


async def seed():
    now = datetime.now(timezone.utc)
    for name_en, name_km, slug, subcategories in SEED_CATEGORIES:
        parent = await db.categories.find_one_and_update(
            {"slug": slug},
            {
                "$set": {"name_en": name_en, "name_km": name_km, "status": "active", "updated_at": now},
                "$setOnInsert": {"slug": slug, "parent_id": None, "sort_order": 0, "created_at": now},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        parent_id = str(parent["_id"])
        for index, sub_name in enumerate(subcategories):
            sub_slug = f"{slug}-{sub_name.lower().replace(' ', '-')}"
            await db.categories.update_one(
                {"slug": sub_slug},
                {
                    "$set": {
                        "name_en": sub_name,
                        "name_km": sub_name,
                        "status": "active",
                        "parent_id": parent_id,
                        "sort_order": index,
                        "updated_at": now,
                    },
                    "$setOnInsert": {"slug": sub_slug, "created_at": now},
                },
                upsert=True,
            )


if __name__ == "__main__":
    asyncio.run(seed())
