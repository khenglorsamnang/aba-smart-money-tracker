from datetime import datetime

from app.services.transaction_description import parse_transaction_description


INCOME_DESCRIPTION = (
    "PAYMENT FROM Srun Nay 0884812617 BANK ACLBKHPPXXX ORIGINAL AMOUNT "
    "10.00 USD AT LORSAMNANG KHENG ON Nov 19, 2026 10:52 AM REMARK: "
    "63231935412 KHQR|APV:|Purchase #: REF# 100FT40438856517 "
    "TRAN# HASH# c8a23fbb"
)
EXPENSE_DESCRIPTION = (
    "PURCHASE AT OUL THEAVINNY ON Nov 19, 2026 12:12 PM ORIGINAL AMOUNT "
    "1.24 USD REMARK: REF# 100FT40439899278 PURCHASE# 179506513665142 "
    "APV 334063"
)


def test_extracts_income_party_reference_original_time_and_raw_description():
    parsed = parse_transaction_description(INCOME_DESCRIPTION)

    assert parsed.direction == "income"
    assert parsed.counterparty == "Srun Nay"
    assert parsed.reference_number == "100FT40438856517"
    assert parsed.occurred_at == datetime.fromisoformat(
        "2026-11-19T10:52:00+07:00"
    )
    assert parsed.time_precision == "minute"
    assert parsed.description == "Payment received"
    assert parsed.original_description == INCOME_DESCRIPTION


def test_extracts_expense_merchant_reference_and_am_pm_time():
    parsed = parse_transaction_description(EXPENSE_DESCRIPTION)

    assert parsed.direction == "expense"
    assert parsed.counterparty == "OUL THEAVINNY"
    assert parsed.reference_number == "100FT40439899278"
    assert parsed.occurred_at == datetime.fromisoformat(
        "2026-11-19T12:12:00+07:00"
    )
    assert parsed.description == "Purchase"
    assert parsed.original_description == EXPENSE_DESCRIPTION


def test_does_not_misidentify_phone_apv_hash_or_reference_as_party():
    parsed = parse_transaction_description(
        "PAYMENT FROM 0884812617 BANK X ON Nov 19, 2026 10:52 AM "
        "APV 334063 REF# 100FT40439899278"
    )

    assert parsed.counterparty is None
    assert parsed.reference_number == "100FT40439899278"


def test_missing_or_malformed_details_are_safe():
    missing = parse_transaction_description("Unrecognized transaction details")
    malformed = parse_transaction_description(
        "PURCHASE AT Merchant ON Feb 31, 2026 10:52 AM"
    )

    assert missing.direction is None
    assert missing.counterparty is None
    assert missing.transaction_date is None
    assert missing.transaction_time is None
    assert missing.description == "Unrecognized transaction details"
    assert malformed.counterparty == "Merchant"
    assert malformed.occurred_at is None
    assert malformed.transaction_date is None
    assert malformed.transaction_time is not None


def test_long_raw_description_is_preserved_while_notification_summary_is_short():
    raw = f"PAYMENT FROM Srun Nay 0884812617 BANK ABC REMARK: {'details ' * 500}"
    parsed = parse_transaction_description(raw)

    assert parsed.description == "Payment received"
    assert parsed.original_description == raw
