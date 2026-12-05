import hashlib

from app.bank_adapters.aba import ABAStatementAdapter


ADAPTERS = {"aba": ABAStatementAdapter()}


def parse_statement(
    tables: list[list[list[str]]],
    text: str,
    bank: str = "aba",
    confidence: float = 1.0,
) -> dict:
    adapter = ADAPTERS.get(bank.casefold())
    if adapter is None:
        raise ValueError(f"Unsupported bank adapter: {bank}")

    result = adapter.parse(tables, text)
    for transaction in result["transactions"]:
        stable_fields = "|".join(
            str(transaction.get(field, ""))
            for field in ("occurred_at", "direction", "amount", "currency", "description")
        )
        transaction["transaction_id"] = (
            "stmt-"
            + hashlib.sha256(
                f"{stable_fields}|{transaction.get('reference_number') or ''}".encode()
            ).hexdigest()[:32]
        )
        transaction["source_confidence"] = round(confidence, 4)
        transaction["needs_manual_review"] = (
            confidence < 0.8 or transaction.get("needs_manual_review", False)
        )
    if confidence < 0.8 and result["transactions"]:
        result["warnings"].append(
            "OCR confidence is low. Review every extracted field before confirming import."
        )
    return result
