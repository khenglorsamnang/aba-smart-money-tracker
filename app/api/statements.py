import hashlib
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from secrets import token_urlsafe
from zoneinfo import ZoneInfo

from bson.decimal128 import Decimal128
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.config import settings
from app.database import db, ensure_indexes
from app.realtime import publish_transaction_event
from app.schemas import ConfirmImportIn, TransactionIn
from app.security import require_api_key
from app.services.classifier import classify_transaction
from app.services.notifications import notify_import_once, notify_transaction_once
from app.services.pdf_extractor import extract_pdf
from app.services.statement_parser import parse_statement
from app.services.statement_validator import reconcile_statement


logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/v1/statements",
    tags=["statements"],
    dependencies=[Depends(require_api_key)],
)


def _public_statement(document: dict) -> dict:
    return {
        key: value
        for key, value in document.items()
        if key not in {"_id", "sha256", "extracted_text"}
    }


def _reconciliation_result(parsed: dict) -> dict:
    opening = parsed.get("opening_balance")
    closing = parsed.get("closing_balance")
    if not opening or not closing or not opening.get("currency"):
        return {
            "status": "not_verifiable",
            "expected_closing_balance": None,
            "difference": None,
        }
    currency = opening["currency"]
    if closing.get("currency") != currency:
        return {
            "status": "not_verifiable",
            "expected_closing_balance": None,
            "difference": None,
        }
    transactions = parsed["transactions"]
    if any(row["currency"] != currency for row in transactions):
        return {
            "status": "not_verifiable",
            "expected_closing_balance": None,
            "difference": None,
        }
    result = reconcile_statement(
        Decimal(opening["amount"]),
        Decimal(closing["amount"]),
        [
            {"amount": Decimal(row["amount"]), "direction": row["direction"]}
            for row in transactions
        ],
    )
    if result["status"] == "mismatch":
        parsed["warnings"].append("Extracted transactions do not reconcile with statement balances.")
    return result


async def _save_verified_statement_balance(
    statement: dict, statement_id: str, account_id: str
) -> str:
    if statement.get("reconciliation", {}).get("status") != "matched":
        return "not_verified_statement_not_reconciled"
    opening = statement.get("opening_balance") or {}
    closing = statement.get("closing_balance") or {}
    period = statement.get("statement_period") or {}
    currency = opening.get("currency")
    if (
        not currency
        or closing.get("currency") != currency
        or not opening.get("amount")
        or not closing.get("amount")
        or not period.get("from")
        or not period.get("to")
    ):
        return "not_verified_balance_data_incomplete"

    opening_amount = Decimal(str(opening["amount"]))
    closing_amount = Decimal(str(closing["amount"]))
    start_date = date.fromisoformat(period["from"])
    end_date = date.fromisoformat(period["to"])
    current = await db.verified_balances.find_one(
        {"account_id": account_id, "currency": currency}
    )
    if current:
        previous_date = current.get("balance_date")
        if isinstance(previous_date, datetime):
            previous_date = previous_date.date()
        elif isinstance(previous_date, str):
            previous_date = date.fromisoformat(previous_date)
        if previous_date is not None:
            previous_amount = current.get("closing_balance") or current.get("amount")
            if isinstance(previous_amount, Decimal128):
                previous_amount = previous_amount.to_decimal()
            elif previous_amount is not None:
                previous_amount = Decimal(str(previous_amount))
            if end_date < previous_date:
                return "not_updated_older_statement"
            if end_date == previous_date and previous_amount != closing_amount:
                return "not_updated_conflicting_balance_date"
            if (
                previous_date + timedelta(days=1) == start_date
                and previous_amount != opening_amount
            ):
                return "not_updated_continuity_mismatch"

    now = datetime.now(timezone.utc)
    await db.verified_balances.update_one(
        {"account_id": account_id, "currency": currency},
        {
            "$set": {
                "account_id": account_id,
                "currency": currency,
                "amount": Decimal128(closing_amount),
                "opening_balance": Decimal128(opening_amount),
                "closing_balance": Decimal128(closing_amount),
                "balance_date": end_date.isoformat(),
                "source_statement_id": statement_id,
                "verified": True,
                "updated_at": now,
            }
        },
        upsert=True,
    )
    return "verified"


def _transaction_reconciliation_key(transaction: dict) -> tuple:
    occurred_at = transaction["occurred_at"]
    if not isinstance(occurred_at, datetime):
        occurred_at = datetime.fromisoformat(str(occurred_at))
    if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
        occurred_at = occurred_at.replace(tzinfo=timezone.utc)
    amount = transaction["amount"]
    if isinstance(amount, Decimal128):
        amount = amount.to_decimal()
    return (
        transaction.get("external_reference") or transaction.get("reference_number"),
        transaction["currency"],
        Decimal(str(amount)),
        occurred_at.astimezone(ZoneInfo(settings.timezone)).date(),
    )


async def _reconcile_realtime_transactions(
    statement: dict,
    statement_id: str,
    account_id: str | None,
    statement_transactions: list[dict],
) -> dict:
    if not account_id:
        return {
            "matched_realtime_count": 0,
            "unmatched_statement_count": len(statement_transactions),
            "missing_from_statement_count": None,
            "matched_statement_transaction_ids": [],
        }

    matched_count = 0
    matched_statement_transaction_ids = []
    for transaction in statement_transactions:
        reference = transaction.get("reference_number")
        if not reference:
            continue
        occurred_at = transaction["occurred_at"]
        local_date = occurred_at.astimezone(ZoneInfo(settings.timezone)).date()
        local_zone = ZoneInfo(settings.timezone)
        day_start = datetime.combine(local_date, datetime.min.time(), tzinfo=local_zone)
        start_utc = day_start.astimezone(timezone.utc)
        end_utc = (day_start + timedelta(days=1)).astimezone(timezone.utc)
        try:
            existing = await db.transactions.find_one(
                {
                    "source_provider": "aba",
                    "account_id": account_id,
                    "external_reference": reference,
                    "currency": transaction["currency"],
                    "amount": Decimal128(transaction["amount"]),
                    "occurred_at": {"$gte": start_utc, "$lt": end_utc},
                }
            )
            if not existing:
                continue
            await db.transactions.update_one(
                {"transaction_id": existing["transaction_id"]},
                {"$addToSet": {"reconciled_statement_ids": statement_id}},
            )
            matched_count += 1
            matched_statement_transaction_ids.append(
                transaction["transaction_id"]
            )
        except PyMongoError as exc:
            logger.error(
                "MongoDB failed while reconciling a statement row (%s)",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail="Transaction reconciliation unavailable",
            ) from exc

    period = statement.get("statement_period") or {}
    if not period.get("from") or not period.get("to"):
        missing_count = None
    else:
        zone = ZoneInfo(settings.timezone)
        start_date = date.fromisoformat(period["from"])
        end_date = date.fromisoformat(period["to"]) + timedelta(days=1)
        start = datetime.combine(start_date, datetime.min.time(), tzinfo=zone).astimezone(
            timezone.utc
        )
        end = datetime.combine(end_date, datetime.min.time(), tzinfo=zone).astimezone(
            timezone.utc
        )
        try:
            realtime_rows = await db.transactions.find(
                {
                    "source_provider": "aba",
                    "account_id": account_id,
                    "occurred_at": {"$gte": start, "$lt": end},
                },
                {
                    "_id": 0,
                    "external_reference": 1,
                    "reference_number": 1,
                    "currency": 1,
                    "amount": 1,
                    "occurred_at": 1,
                },
            ).to_list(length=None)
        except PyMongoError as exc:
            logger.error(
                "MongoDB failed while checking statement coverage (%s)",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail="Statement coverage check unavailable",
            ) from exc
        statement_keys = {
            _transaction_reconciliation_key(row) for row in statement_transactions
        }
        missing_count = sum(
            1
            for row in realtime_rows
            if _transaction_reconciliation_key(row) not in statement_keys
        )
    return {
        "matched_realtime_count": matched_count,
        "unmatched_statement_count": len(statement_transactions) - matched_count,
        "missing_from_statement_count": missing_count,
        "matched_statement_transaction_ids": matched_statement_transaction_ids,
    }


@router.post("/upload")
async def upload_statement(file: UploadFile = File(...)):
    filename = Path(file.filename or "").name
    if Path(filename).suffix.casefold() != ".pdf":
        raise HTTPException(status_code=415, detail="Only PDF statement files are accepted")
    if file.content_type not in {"application/pdf", "application/octet-stream"}:
        raise HTTPException(status_code=415, detail="Upload must use the PDF content type")
    content = await file.read(settings.max_statement_size_bytes + 1)
    if len(content) > settings.max_statement_size_bytes:
        raise HTTPException(status_code=413, detail="Statement PDF exceeds the upload size limit")

    checksum = hashlib.sha256(content).hexdigest()
    try:
        await ensure_indexes()
        existing = await db.statement_imports.find_one({"sha256": checksum})
        if existing:
            return {
                "status": "duplicate_upload",
                "statement_id": existing["statement_id"],
            }
    except PyMongoError as exc:
        logger.error("MongoDB failed while checking statement duplicates (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Statement storage unavailable") from exc

    try:
        extracted = extract_pdf(content, settings.max_statement_pages)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    parsed = parse_statement(
        extracted.tables,
        extracted.text,
        bank="aba",
        confidence=extracted.confidence,
    )
    statement_id = token_urlsafe(18)
    now = datetime.now(timezone.utc)
    document = {
        "statement_id": statement_id,
        "sha256": checksum,
        "original_filename": filename[:180],
        "bank": "aba",
        "status": "preview_ready" if parsed["transactions"] else "needs_review",
        "created_at": now,
        "page_count": extracted.page_count,
        "ocr_used": extracted.ocr_used,
        "ocr_confidence": extracted.confidence,
        "statement_period": parsed["statement_period"],
        "opening_balance": parsed["opening_balance"],
        "closing_balance": parsed["closing_balance"],
        "reconciliation": _reconciliation_result(parsed),
        "transactions": parsed["transactions"],
        "warnings": parsed["warnings"],
        "unparsed_row_count": parsed["unparsed_row_count"],
        "imported_count": 0,
        "duplicate_count": 0,
    }
    try:
        await db.statement_imports.insert_one(document)
    except DuplicateKeyError:
        existing = await db.statement_imports.find_one({"sha256": checksum})
        if existing:
            return {
                "status": "duplicate_upload",
                "statement_id": existing["statement_id"],
            }
        raise HTTPException(status_code=409, detail="Duplicate statement upload")
    except PyMongoError as exc:
        logger.error("MongoDB failed while saving statement preview (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Statement storage unavailable") from exc
    return _public_statement(document)


@router.get("")
async def list_statements(limit: int = 50, skip: int = 0):
    if not 1 <= limit <= 200 or skip < 0:
        raise HTTPException(status_code=422, detail="Invalid pagination values")
    try:
        rows = await db.statement_imports.find(
            {}, {"_id": 0, "sha256": 0, "transactions": 0}
        ).sort("created_at", -1).skip(skip).limit(limit).to_list(length=limit)
    except PyMongoError as exc:
        logger.error("MongoDB failed while listing statements (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Statement storage unavailable") from exc
    return rows


@router.get("/{statement_id}")
async def get_statement(statement_id: str):
    try:
        document = await db.statement_imports.find_one({"statement_id": statement_id})
    except PyMongoError as exc:
        logger.error("MongoDB failed while reading a statement (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Statement storage unavailable") from exc
    if not document:
        raise HTTPException(status_code=404, detail="Statement import not found")
    return _public_statement(document)


@router.post("/{statement_id}/preview")
async def preview_statement(statement_id: str):
    return await get_statement(statement_id)


@router.post("/{statement_id}/confirm")
async def confirm_statement(statement_id: str, payload: ConfirmImportIn):
    try:
        statement = await db.statement_imports.find_one({"statement_id": statement_id})
    except PyMongoError as exc:
        logger.error("MongoDB failed while reading statement for confirmation (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Statement storage unavailable") from exc
    if not statement:
        raise HTTPException(status_code=404, detail="Statement import not found")
    if statement["status"] == "confirmed":
        balance_status = "not_requested"
        if payload.account_id:
            try:
                balance_status = await _save_verified_statement_balance(
                    statement, statement_id, payload.account_id
                )
                await db.transactions.update_many(
                    {"statement_id": statement_id},
                    {"$set": {"account_id": payload.account_id}},
                )
                await db.statement_imports.update_one(
                    {"statement_id": statement_id},
                    {
                        "$set": {
                            "account_id": payload.account_id,
                            "balance_verification_status": balance_status,
                        }
                    },
                )
            except PyMongoError as exc:
                logger.error("MongoDB failed while saving verified balance (%s)", type(exc).__name__)
                raise HTTPException(status_code=503, detail="Verified balance storage unavailable") from exc
        return {
            "status": "already_confirmed",
            "statement_id": statement_id,
            "imported_count": statement.get("imported_count", 0),
            "balance_verification_status": balance_status,
        }
    candidates = {
        row["transaction_id"]: row for row in statement.get("transactions", [])
    }
    submitted_ids = [row.transaction_id for row in payload.transactions]
    if (
        len(submitted_ids) != len(set(submitted_ids))
        or set(submitted_ids) != set(candidates)
    ):
        raise HTTPException(
            status_code=422,
            detail="Confirmation must include every unique row from this statement preview",
        )

    transactions = []
    for submitted in payload.transactions:
        candidate = candidates[submitted.transaction_id]
        candidate_data = {
            **candidate,
            "description": submitted.description,
            "original_description": (
                candidate.get("original_description") or candidate["description"]
            ),
            "category": submitted.category,
            "account_id": payload.account_id or candidate.get("account_id"),
            "source": "aba_statement",
        }
        try:
            transactions.append(TransactionIn.model_validate(candidate_data).model_dump())
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "A transaction in the saved statement preview is invalid",
                    "transaction_id": submitted.transaction_id,
                    "errors": exc.errors(include_input=False),
                },
            ) from exc

    reconciliation_report = await _reconcile_realtime_transactions(
        statement,
        statement_id,
        payload.account_id,
        transactions,
    )
    matched_statement_transaction_ids = set(
        reconciliation_report.pop("matched_statement_transaction_ids")
    )

    try:
        await ensure_indexes()
    except PyMongoError as exc:
        logger.error("MongoDB failed while preparing transaction storage (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Transaction storage unavailable") from exc

    for transaction in transactions:
        if transaction["transaction_id"] in matched_statement_transaction_ids:
            continue
        classification = classify_transaction(
            transaction["description"],
            transaction["direction"],
            user_category=transaction["category"],
        )
        occurred_at = transaction["occurred_at"].astimezone(timezone.utc)
        transaction.update(
            {
                "occurred_at": occurred_at,
                "transaction_date": occurred_at,
                "amount": Decimal128(transaction["amount"]),
                "balance_after": (
                    Decimal128(transaction["balance_after"])
                    if transaction["balance_after"] is not None
                    else None
                ),
                "created_at": datetime.now(timezone.utc),
                "source": "aba_statement",
                "statement_id": statement_id,
                "verification_status": "statement_confirmed",
                "category": classification.category,
                "classification_confidence": Decimal128(
                    Decimal(str(classification.confidence))
                ),
                "source_confidence": Decimal128(
                    Decimal(str(transaction["source_confidence"]))
                ),
                "needs_manual_review": False,
                "classification_reason": classification.reason,
                "is_deleted": False,
            }
        )
        try:
            await db.transactions.insert_one(transaction)
        except DuplicateKeyError:
            existing = await db.transactions.find_one(
                {"transaction_id": transaction["transaction_id"]}
            )
            if existing:
                await notify_transaction_once(existing)
            continue
        except PyMongoError as exc:
            logger.error("MongoDB failed while importing a transaction (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Transaction import interrupted") from exc

        publish_transaction_event(transaction)
        await notify_transaction_once(transaction)

    balance_status = "not_requested"
    if payload.account_id:
        try:
            balance_status = await _save_verified_statement_balance(
                statement, statement_id, payload.account_id
            )
        except PyMongoError as exc:
            logger.error("MongoDB failed while saving verified balance (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Verified balance storage unavailable") from exc

    try:
        actual_imported_count = await db.transactions.count_documents(
            {"statement_id": statement_id}
        )
        final_duplicate_count = max(
            len(payload.transactions) - actual_imported_count, 0
        )
        result = await db.statement_imports.update_one(
            {"statement_id": statement_id},
            {
                "$set": {
                    "status": "confirmed",
                    "confirmed_at": datetime.now(timezone.utc),
                    "imported_count": actual_imported_count,
                    "duplicate_count": final_duplicate_count,
                    "reconciliation_report": reconciliation_report,
                    **(
                        {
                            "account_id": payload.account_id,
                            "balance_verification_status": balance_status,
                        }
                        if payload.account_id
                        else {}
                    ),
                }
            },
        )
        if result.matched_count != 1:
            raise HTTPException(
                status_code=409,
                detail="Statement changed or was removed before confirmation completed",
            )
    except HTTPException:
        raise
    except PyMongoError as exc:
        logger.error("MongoDB failed while finalizing statement confirmation (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Statement confirmation status unavailable") from exc

    await notify_import_once(statement_id, actual_imported_count, final_duplicate_count)
    return {
        "status": "confirmed",
        "statement_id": statement_id,
        "imported_count": actual_imported_count,
        "duplicate_count": final_duplicate_count,
        "reconciliation_report": reconciliation_report,
        "balance_verification_status": balance_status,
    }
