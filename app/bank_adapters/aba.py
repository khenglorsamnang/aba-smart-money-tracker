import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from app.bank_adapters.base import BankStatementAdapter
from app.config import settings
from app.services.transaction_description import parse_transaction_description


_HEADER_ALIASES = {
    "date": {"date", "transaction date", "trans date", "posting date"},
    "description": {
        "description",
        "transaction details",
        "details",
        "particulars",
        "transaction description",
        "narrative",
    },
    "debit": {"debit", "withdrawal", "money out", "dr"},
    "credit": {"credit", "deposit", "money in", "cr"},
    "amount": {"amount", "transaction amount"},
    "direction": {"direction", "type"},
    "balance": {"balance", "running balance", "available balance"},
    "reference": {"reference", "ref no", "reference number", "transaction id"},
    "currency": {"currency", "ccy"},
}
_AMOUNT_PATTERN = re.compile(r"^\(?\s*[-+]?\s*[\d,]+(?:\.\d{1,2})?\s*\)?$")
_BALANCE_PATTERN = re.compile(
    r"(?i)\b(opening|closing|beginning|ending)\s+balance\b[^\d-]*"
    r"([-+]?\s*[\d,]+(?:\.\d{1,2})?)\s*(USD|KHR)?"
)


def _header_key(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9 ]", "", value.casefold()).strip()
    for key, aliases in _HEADER_ALIASES.items():
        if normalized in aliases:
            return key
    return normalized


def _parse_amount(value: str) -> Decimal | None:
    normalized = value.strip().replace(",", "").replace(" ", "")
    if not normalized or normalized in {"-", "—", "–"}:
        return None
    if normalized.startswith("(") and normalized.endswith(")"):
        normalized = "-" + normalized[1:-1]
    normalized = re.sub(r"(?i)(USD|KHR)$", "", normalized)
    if not _AMOUNT_PATTERN.fullmatch(value.strip()):
        return None
    try:
        return abs(Decimal(normalized))
    except InvalidOperation:
        return None


def _parse_date(value: str) -> datetime | None:
    value = value.strip()
    for pattern in (
        "%b %d %Y %I:%M %p",
        "%b %d, %Y %I:%M %p",
        "%B %d %Y %I:%M %p",
        "%B %d, %Y %I:%M %p",
        "%b %d %Y %H:%M",
        "%b %d, %Y %H:%M",
        "%B %d %Y %H:%M",
        "%B %d, %Y %H:%M",
        "%d %b %Y %H:%M",
        "%d-%b-%Y %H:%M",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M",
        "%Y-%m-%d %H:%M",
        "%b %d %Y",
        "%b %d, %Y",
        "%d %b %Y",
        "%d-%b-%Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%Y-%m-%d",
        "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(value, pattern)
        except ValueError:
            continue
    return None


def _currency(value: str, fallback: str | None) -> str | None:
    candidate = value.strip().upper()
    if candidate in {"USD", "KHR"}:
        return candidate
    return fallback


class ABAStatementAdapter(BankStatementAdapter):
    name = "aba"

    def parse(self, tables: list[list[list[str]]], text: str) -> dict:
        warnings: list[str] = []
        parsed: list[dict] = []
        unparsed_rows = 0
        currency_mentions = set(re.findall(r"\b(?:USD|KHR)\b", text.upper()))
        currency_fallback = next(iter(currency_mentions)) if len(currency_mentions) == 1 else None
        table_candidates = list(tables)

        if not table_candidates:
            text_rows = []
            for line in text.splitlines():
                if "\t" in line:
                    cells = line.split("\t")
                elif re.search(r"\s{2,}", line):
                    cells = re.split(r"\s{2,}", line.strip())
                else:
                    continue
                if len(cells) >= 3:
                    text_rows.append(cells)
            if text_rows:
                table_candidates.append(text_rows)

        for table in table_candidates:
            header_row_index = None
            column_map: dict[str, int] = {}
            for row_index, row in enumerate(table[:5]):
                candidate_map = {_header_key(str(cell)): index for index, cell in enumerate(row)}
                found = {
                    key: candidate_map[alias]
                    for key, aliases in _HEADER_ALIASES.items()
                    for alias in aliases
                    if alias in candidate_map
                }
                if "date" in found and "description" in found and (
                    "debit" in found or "credit" in found or "amount" in found
                ):
                    header_row_index = row_index
                    column_map = found
                    break

            if header_row_index is None:
                continue

            for row in table[header_row_index + 1 :]:
                values = [str(cell or "").strip() for cell in row]
                if len(values) <= max(column_map.values()):
                    unparsed_rows += 1
                    continue

                date_text = values[column_map["date"]]
                transaction_date = _parse_date(date_text)
                description = values[column_map["description"]].strip()
                if not transaction_date or not description:
                    if any(values):
                        unparsed_rows += 1
                    continue

                currency_value = (
                    values[column_map["currency"]]
                    if "currency" in column_map
                    else ""
                )
                currency = _currency(currency_value, currency_fallback)
                direction = None
                amount = None

                debit = (
                    _parse_amount(values[column_map["debit"]])
                    if "debit" in column_map
                    else None
                )
                credit = (
                    _parse_amount(values[column_map["credit"]])
                    if "credit" in column_map
                    else None
                )
                if debit and credit:
                    warnings.append("A row has both debit and credit values and needs manual review.")
                    unparsed_rows += 1
                    continue
                if debit:
                    direction, amount = "expense", debit
                elif credit:
                    direction, amount = "income", credit
                elif "amount" in column_map and "direction" in column_map:
                    amount = _parse_amount(values[column_map["amount"]])
                    direction_value = values[column_map["direction"]].casefold()
                    if direction_value in {"debit", "dr", "expense", "out"}:
                        direction = "expense"
                    elif direction_value in {"credit", "cr", "income", "in"}:
                        direction = "income"

                if not currency or not direction or not amount:
                    unparsed_rows += 1
                    continue

                parsed_description = parse_transaction_description(
                    description,
                    direction=direction,
                )
                has_column_time = bool(
                    re.search(
                        r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?\b",
                        date_text,
                        re.IGNORECASE,
                    )
                )
                occurred_at = transaction_date.replace(
                    tzinfo=ZoneInfo(settings.timezone)
                )
                occurred_at_precision = (
                    "second"
                    if has_column_time
                    and re.search(r":\d{2}:\d{2}", date_text)
                    else "minute" if has_column_time else "date"
                )
                needs_manual_review = False
                if not has_column_time and parsed_description.occurred_at:
                    if (
                        parsed_description.transaction_date == transaction_date.date()
                    ):
                        occurred_at = parsed_description.occurred_at
                        occurred_at_precision = (
                            parsed_description.time_precision or "minute"
                        )
                    else:
                        warnings.append(
                            "A transaction date in its description differs from the statement date; review it manually."
                        )
                        needs_manual_review = True
                elif not has_column_time and parsed_description.transaction_time:
                    if (
                        parsed_description.transaction_date is None
                        or parsed_description.transaction_date == transaction_date.date()
                    ):
                        occurred_at = datetime.combine(
                            transaction_date.date(),
                            parsed_description.transaction_time,
                            tzinfo=ZoneInfo(settings.timezone),
                        )
                        occurred_at_precision = (
                            parsed_description.time_precision or "minute"
                        )
                    else:
                        warnings.append(
                            "A transaction date in its description differs from the statement date; review it manually."
                        )
                        needs_manual_review = True

                reference = (
                    values[column_map["reference"]]
                    if "reference" in column_map
                    else None
                )
                balance = (
                    _parse_amount(values[column_map["balance"]])
                    if "balance" in column_map
                    else None
                )
                parsed.append(
                    {
                        "occurred_at": occurred_at.isoformat(),
                        "occurred_at_precision": occurred_at_precision,
                        "description": description,
                        "direction": direction,
                        "counterparty": parsed_description.counterparty,
                        "amount": str(amount),
                        "currency": currency,
                        "reference_number": reference or parsed_description.reference_number,
                        "balance_after": str(balance) if balance is not None else None,
                        "verification_status": "unverified",
                        "needs_manual_review": needs_manual_review,
                    }
                )

        if not parsed:
            warnings.append(
                "No supported transaction table was detected. Review the PDF layout before importing."
            )
        if unparsed_rows:
            warnings.append(f"{unparsed_rows} row(s) could not be parsed and require manual review.")

        balances = {"opening": None, "closing": None}
        for label, amount_text, currency_text in _BALANCE_PATTERN.findall(text):
            amount = _parse_amount(amount_text)
            if amount is None:
                continue
            normalized_label = label.casefold()
            balance_key = "opening" if normalized_label in {"opening", "beginning"} else "closing"
            balances[balance_key] = {
                "amount": str(amount),
                "currency": currency_text or currency_fallback,
            }

        dates = [datetime.fromisoformat(row["occurred_at"]).date() for row in parsed]
        period = (
            {"from": min(dates).isoformat(), "to": max(dates).isoformat()}
            if dates
            else None
        )
        return {
            "transactions": parsed,
            "statement_period": period,
            "opening_balance": balances["opening"],
            "closing_balance": balances["closing"],
            "warnings": list(dict.fromkeys(warnings)),
            "unparsed_row_count": unparsed_rows,
        }
