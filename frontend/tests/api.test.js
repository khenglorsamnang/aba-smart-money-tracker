import assert from "node:assert/strict";
import test from "node:test";
import { api, parsePageResponse } from "../src/api.js";

test("paginated Fashion API response preserves real items and metadata", () => {
  const response = {
    items: [{ _id: "product-1", name_en: "Jacket" }],
    page: 2,
    limit: 25,
    total: 26,
  };
  assert.equal(parsePageResponse(response, "Products"), response);
  assert.equal(parsePageResponse(response, "Products").items[0].name_en, "Jacket");
  assert.equal(parsePageResponse(response, "Products").total, 26);
});

test("an empty products list remains an empty real API result", () => {
  const response = { items: [], page: 1, limit: 25, total: 0 };
  assert.deepEqual(parsePageResponse(response, "Products").items, []);
});

test("invalid list response is an API error instead of a false empty state", () => {
  assert.throws(
    () => parsePageResponse({ data: [{ _id: "product-1" }] }, "Products"),
    /Products API response is invalid/,
  );
});

test("authenticated 401 responses notify the app to expire its session", async () => {
  const previousFetch = globalThis.fetch;
  const previousWindow = globalThis.window;
  const events = [];
  globalThis.fetch = async () => ({
    ok: false,
    status: 401,
    json: async () => ({ detail: "Session expired" }),
  });
  globalThis.window = { dispatchEvent: (event) => events.push(event.type) };

  try {
    await assert.rejects(api("/api/admin/me", {}, "expired-token"), /Session expired/);
    assert.deepEqual(events, ["store-session-expired"]);
  } finally {
    globalThis.fetch = previousFetch;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});
