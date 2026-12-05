import assert from "node:assert/strict";
import test from "node:test";
import { createConfirmationPayload, formatApiError } from "../src/statementApi.js";

test("confirmation payload preserves zero balances and reviewed fields", () => {
  const payload = createConfirmationPayload([
    {
      transaction_id: "stmt-example",
      reference_number: "ref-example",
      direction: "expense",
      amount: "12.50",
      currency: "USD",
      occurred_at: "2026-12-04T10:00:00+07:00",
      description: "Reviewed transaction",
      category: "Food",
      balance_after: "0.00",
    },
  ], "ABA checking");

  assert.equal(payload.account_id, "ABA checking");
  assert.deepEqual(payload.transactions[0], {
    transaction_id: "stmt-example",
    reference_number: "ref-example",
    direction: "expense",
    amount: "12.50",
    currency: "USD",
    occurred_at: "2026-12-04T10:00:00+07:00",
    description: "Reviewed transaction",
    category: "Food",
    balance_after: "0.00",
    source: "aba_statement",
  });
  assert.equal(createConfirmationPayload([{ balance_after: 0 }]).transactions[0].balance_after, 0);
});

test("FastAPI validation details are displayed as readable field errors", () => {
  assert.equal(
    formatApiError(
      [{ loc: ["body", "transactions", 54, "description"], msg: "String is too long" }],
      422,
    ),
    "transactions[55].description: String is too long",
  );
});
