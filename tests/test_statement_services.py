from decimal import Decimal

import pymupdf

from app.services.classifier import classify_transaction
from app.services.pdf_extractor import extract_pdf
from app.services.statement_parser import parse_statement
from app.services.statement_validator import reconcile_statement


def test_aba_adapter_parses_explicit_debit_and_credit_columns():
    table = [
        ["Date", "Description", "Debit", "Credit", "Balance", "Reference", "Currency"],
        ["04 Dec 2026", "Lunch", "12.50", "", "87.50", "ref-1", "USD"],
        ["04 Dec 2026", "Salary", "", "100.00", "187.50", "ref-2", "USD"],
    ]

    parsed = parse_statement([table], "Statement USD", confidence=1.0)

    assert len(parsed["transactions"]) == 2
    assert parsed["transactions"][0]["direction"] == "expense"
    assert parsed["transactions"][1]["direction"] == "income"
    assert parsed["transactions"][0]["reference_number"] == "ref-1"
    assert parsed["transactions"][0]["occurred_at"].endswith("+07:00")
    assert parsed["transactions"][0]["needs_manual_review"] is False


def test_aba_adapter_uses_description_time_and_preserves_original_details():
    income_description = (
        "PAYMENT FROM Srun Nay 0884812617 BANK ACLBKHPPXXX ORIGINAL AMOUNT "
        "10.00 USD AT LORSAMNANG KHENG ON Nov 19, 2026 10:52 AM REMARK: "
        "63231935412 KHQR|APV:|Purchase #: REF# 100FT40438856517"
    )
    expense_description = (
        "PURCHASE AT OUL THEAVINNY ON Nov 19, 2026 12:12 PM ORIGINAL AMOUNT "
        "1.24 USD REMARK: REF# 100FT40439899278"
    )
    table = [
        ["Date", "Description", "Debit", "Credit", "Currency", "Reference"],
        ["Nov 19, 2026", income_description, "", "10.00", "USD", ""],
        ["Nov 19, 2026", expense_description, "1.24", "", "USD", ""],
    ]

    parsed = parse_statement([table], "")
    income, expense = parsed["transactions"]

    assert income["occurred_at"].startswith("2026-11-19T10:52:00")
    assert income["occurred_at_precision"] == "minute"
    assert income["direction"] == "income"
    assert income["counterparty"] == "Srun Nay"
    assert income["reference_number"] == "100FT40438856517"
    assert income["description"] == income_description
    assert expense["occurred_at"].startswith("2026-11-19T12:12:00")
    assert expense["direction"] == "expense"
    assert expense["counterparty"] == "OUL THEAVINNY"
    assert expense["reference_number"] == "100FT40439899278"


def test_aba_adapter_prefers_explicit_date_column_timestamp():
    description = (
        "PAYMENT FROM Srun Nay 0884812617 BANK ACLBKHPPXXX ON "
        "Nov 19, 2026 10:52 AM REF# 100FT40438856517"
    )
    table = [
        ["Date", "Description", "Debit", "Credit", "Currency"],
        ["Nov 19, 2026 10:50 AM", description, "", "10.00", "USD"],
    ]

    transaction = parse_statement([table], "")["transactions"][0]

    assert transaction["occurred_at"].startswith("2026-11-19T10:50:00")
    assert transaction["occurred_at_precision"] == "minute"


def test_ocr_low_confidence_stays_unverified_for_manual_review():
    parsed = parse_statement(
        [
            [
                ["Date", "Description", "Debit", "Credit", "Currency"],
                ["04 Dec 2026", "Cafe", "5.00", "", "USD"],
            ]
        ],
        "",
        confidence=0.55,
    )

    assert parsed["transactions"][0]["needs_manual_review"] is True
    assert parsed["transactions"][0]["verification_status"] == "unverified"
    assert any("low" in warning.casefold() for warning in parsed["warnings"])


def test_statement_transaction_ids_are_stable_when_rows_are_reordered():
    rows = [
        ["Date", "Description", "Debit", "Credit", "Reference", "Currency"],
        ["04 Dec 2026", "Cafe", "5.00", "", "ref-1", "USD"],
        ["04 Dec 2026", "Taxi", "8.00", "", "ref-2", "USD"],
    ]

    original = parse_statement([rows], "")
    reordered = parse_statement([[rows[0], rows[2], rows[1]]], "")

    assert {
        row["reference_number"]: row["transaction_id"]
        for row in original["transactions"]
    } == {
        row["reference_number"]: row["transaction_id"]
        for row in reordered["transactions"]
    }


def test_category_rules_follow_explicit_direction_and_allow_override():
    assert classify_transaction("Salary payment", "expense").category == "Other Expense"
    assert classify_transaction("Unclear", "expense", user_category="Food").category == "Food"


def test_statement_reconciliation_reports_mismatch_and_match():
    rows = [
        {"direction": "income", "amount": Decimal("100.00")},
        {"direction": "expense", "amount": Decimal("20.00")},
    ]

    matched = reconcile_statement(Decimal("50.00"), Decimal("130.00"), rows)
    mismatch = reconcile_statement(Decimal("50.00"), Decimal("125.00"), rows)

    assert matched["status"] == "matched"
    assert matched["expected_closing_balance"] == "130.00"
    assert mismatch["status"] == "mismatch"
    assert mismatch["difference"] == "-5.00"


def test_text_pdf_extraction_and_ocr_fallback(monkeypatch):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "A text-based statement with transaction information")
    pdf_content = document.tobytes()
    document.close()

    extracted = extract_pdf(pdf_content, max_pages=10)

    assert "transaction information" in extracted.text
    assert extracted.ocr_used is False

    image_only = pymupdf.open()
    image_only.new_page()
    image_pdf_content = image_only.tobytes()
    image_only.close()
    monkeypatch.setattr(
        "app.services.pdf_extractor.extract_page_ocr",
        lambda page: ("04 Dec 2026  Cafe  5.00 USD", 0.62),
    )

    ocr_extracted = extract_pdf(image_pdf_content, max_pages=10)

    assert ocr_extracted.ocr_used is True
    assert ocr_extracted.confidence == 0.62


def test_text_pdf_extracts_unruled_aba_statement_columns():
    document = pymupdf.open()
    page = document.new_page()
    for x, label in (
        (50, "Date"),
        (120, "Transaction Details"),
        (333, "Money In"),
        (401, "Money Out"),
        (512, "Balance"),
    ):
        page.insert_text((x, 400), label)
    page.insert_text((50, 430), "Sep 01 2026")
    page.insert_text((120, 430), "Salary payment")
    page.insert_text((333, 430), "100.00 USD")
    page.insert_text((512, 430), "100.00 USD")
    page.insert_text((120, 442), "Original amount")
    page.insert_text((333, 442), "650.00 KHR")
    page.insert_text((50, 460), "Sep 02 2026")
    page.insert_text((120, 460), "Cafe purchase")
    page.insert_text((401, 460), "12.50 USD")
    page.insert_text((512, 460), "87.50 USD")
    pdf_content = document.tobytes()
    document.close()

    extracted = extract_pdf(pdf_content, max_pages=10)
    parsed = parse_statement(extracted.tables, extracted.text)

    assert len(parsed["transactions"]) == 2
    assert parsed["transactions"][0]["direction"] == "income"
    assert parsed["transactions"][0]["amount"] == "100.00"
    assert parsed["transactions"][0]["balance_after"] == "100.00"
    assert parsed["transactions"][1]["direction"] == "expense"
    assert parsed["transactions"][1]["amount"] == "12.50"
    assert parsed["transactions"][1]["balance_after"] == "87.50"
    assert {row["currency"] for row in parsed["transactions"]} == {"USD"}
