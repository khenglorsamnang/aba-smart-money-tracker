import assert from "node:assert/strict";
import test from "node:test";
import { getLocalizedProductField } from "../src/productDisplay.js";

test("legacy Mongo product names remain visible in both storefront languages", () => {
  const product = {
    name: { en: "Premium Oversized T-Shirt", km: "អាវយឺត" },
  };

  assert.equal(getLocalizedProductField(product, "name", "en"), "Premium Oversized T-Shirt");
  assert.equal(getLocalizedProductField(product, "name", "km"), "អាវយឺត");
});

test("current bilingual fields take precedence over legacy product fields", () => {
  const product = {
    name_en: "New name",
    name_km: "ឈ្មោះថ្មី",
    name: { en: "Old name", km: "ឈ្មោះចាស់" },
  };

  assert.equal(getLocalizedProductField(product, "name", "en"), "New name");
  assert.equal(getLocalizedProductField(product, "name", "km"), "ឈ្មោះថ្មី");
});
