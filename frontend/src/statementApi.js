export function createConfirmationPayload(rows, accountId = "") {
  const payload = {
    transactions: rows.map((row) => ({
      transaction_id: row.transaction_id,
      reference_number: row.reference_number,
      direction: row.direction,
      amount: row.amount,
      currency: row.currency,
      occurred_at: row.occurred_at,
      description: row.description,
      category: row.category?.trim() || null,
      balance_after: row.balance_after ?? null,
      source: "aba_statement",
    })),
  };
  if (accountId.trim()) payload.account_id = accountId.trim();
  return payload;
}

export function formatApiError(detail, status, fallback = "Request failed") {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((issue) => {
      let path = "";
      for (const part of issue.loc || []) {
        if (part === "body") continue;
        path += typeof part === "number"
          ? `[${part + 1}]`
          : `${path ? "." : ""}${part}`;
      }
      return `${path || "Request"}: ${issue.msg || "Invalid value"}`;
    });
    if (messages.length) return messages.join("; ");
  }
  if (detail && typeof detail.message === "string") return detail.message;
  return `${fallback}: ${status}`;
}
