from decimal import Decimal


def reconcile_statement(
    opening_balance: Decimal | None,
    closing_balance: Decimal | None,
    transactions: list[dict],
) -> dict:
    if opening_balance is None or closing_balance is None:
        return {
            "status": "not_verifiable",
            "expected_closing_balance": None,
            "difference": None,
        }

    net = sum(
        (
            transaction["amount"]
            if transaction["direction"] == "income"
            else -transaction["amount"]
        )
        for transaction in transactions
    )
    expected = opening_balance + net
    difference = closing_balance - expected
    return {
        "status": "matched" if difference == 0 else "mismatch",
        "expected_closing_balance": str(expected),
        "difference": str(difference),
    }
