import assert from "node:assert/strict";
import test from "node:test";
import { consumeSseChunk, rememberEvent } from "../src/liveEvents.js";

test("SSE parser carries partial frames and reads multiline-safe event data", () => {
  const first = consumeSseChunk(
    "",
    'id: tx-1\r\nevent: transaction\r\ndata: {"transaction_id":',
  );
  assert.deepEqual(first.messages, []);

  const second = consumeSseChunk(
    first.buffer,
    '"tx-1"}\r\n\r\n',
  );
  assert.deepEqual(second.messages, [
    {
      id: "tx-1",
      event: "transaction",
      data: '{"transaction_id":"tx-1"}',
    },
  ]);
});

test("event ID deduplication is bounded", () => {
  const state = { ids: new Set(), order: [] };
  assert.equal(rememberEvent(state, "tx-1", 1), true);
  assert.equal(rememberEvent(state, "tx-1", 1), false);
  assert.equal(rememberEvent(state, "tx-2", 1), true);
  assert.equal(rememberEvent(state, "tx-1", 1), true);
});
