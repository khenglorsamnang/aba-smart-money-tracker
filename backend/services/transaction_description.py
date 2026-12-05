import re
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app.config import settings


_MONTH_DATE = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)\s+\d{1,2},?\s+\d{4}"
)
_DATE_TIME_RE = re.compile(
    rf"(?P<date>{_MONTH_DATE}|\d{{4}}-\d{{1,2}}-\d{{1,2}})"
    r"\s+(?P<time>\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?)",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    rf"(?P<date>{_MONTH_DATE}|\d{{4}}-\d{{1,2}}-\d{{1,2}})",
    re.IGNORECASE,
)
_TIME_RE = re.compile(
    r"\b(?P<time>\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?)\b",
    re.I,
)
_REFERENCE_RE = re.compile(
    r"\bREF(?:ERENCE)?(?:\s+(?:NO|NUMBER))?\s*#?\s*[:=]?\s*"
    r"(?P<reference>(?!TRAN#|HASH#|APV\b)[A-Z0-9][A-Z0-9-]{0,159})",
    re.IGNORECASE,
)
_INCOMING_PARTY_RE = re.compile(
    r"\b(?:PAYMENT|TRANSFER|DEPOSIT)\s+FROM\s+(?P<party>.+?)"
    r"(?=\s+(?:\+?\d[\d\s().-]{6,}\b|BANK\b|ON\b|AT\b|ORIGINAL\s+AMOUNT\b|"
    r"REMARK\b|REF(?:ERENCE)?\b|TRAN#|HASH#|APV\b)|$)",
    re.IGNORECASE,
)
_OUTGOING_PARTY_RE = re.compile(
    r"\b(?:PURCHASE|PAYMENT|TRANSFER|WITHDRAWAL)\s+(?:AT|TO)\s+"
    r"(?P<party>.+?)(?=\s+(?:ON\b|ORIGINAL\s+AMOUNT\b|REMARK\b|"
    r"REF(?:ERENCE)?\b|TRAN#|HASH#|APV\b)|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedTransactionDescription:
    direction: str | None
    counterparty: str | None
    occurred_at: datetime | None
    transaction_date: date | None
    transaction_time: time | None
    time_precision: str | None
    reference_number: str | None
    description: str
    original_description: str


def _parse_datetime(date_text: str, time_text: str) -> datetime | None:
    normalized_date = re.sub(r"\s+", " ", date_text.strip())
    normalized_time = re.sub(r"\s+", " ", time_text.strip().upper())
    for pattern in (
        "%b %d, %Y %I:%M:%S %p",
        "%b %d %Y %I:%M:%S %p",
        "%B %d, %Y %I:%M:%S %p",
        "%B %d %Y %I:%M:%S %p",
        "%b %d, %Y %I:%M %p",
        "%b %d %Y %I:%M %p",
        "%B %d, %Y %I:%M %p",
        "%B %d %Y %I:%M %p",
        "%b %d, %Y %H:%M",
        "%b %d %Y %H:%M",
        "%B %d, %Y %H:%M",
        "%B %d %Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
    ):
        try:
            local = datetime.strptime(
                f"{normalized_date} {normalized_time}", pattern
            )
        except ValueError:
            continue
        return local.replace(tzinfo=ZoneInfo(settings.timezone))
    return None


def _parse_date(date_text: str) -> date | None:
    normalized = re.sub(r"\s+", " ", date_text.strip())
    for pattern in (
        "%b %d, %Y",
        "%b %d %Y",
        "%B %d, %Y",
        "%B %d %Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(normalized, pattern).date()
        except ValueError:
            continue
    return None


def _parse_time(time_text: str) -> time | None:
    normalized = re.sub(r"\s+", " ", time_text.strip().upper())
    for pattern in ("%I:%M:%S %p", "%I:%M %p", "%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(normalized, pattern).time()
        except ValueError:
            continue
    return None


def sanitize_counterparty(value: str | None) -> str | None:
    if not value:
        return None
    party = re.sub(r"\s+", " ", value).strip(" \t:,-")
    if (
        not party
        or re.fullmatch(r"[\d\s()+.-]+", party)
        or re.search(r"\b(?:APV|REF|TRAN|HASH)\b", party, re.IGNORECASE)
        or re.search(r"\d{7,}", party)
    ):
        return None
    return party[:160]


def _direction_from_text(raw: str) -> str | None:
    if re.search(r"\b(?:PAYMENT|TRANSFER|DEPOSIT)\s+FROM\b|\bMONEY\s+IN\b", raw, re.I):
        return "income"
    if re.search(
        r"\b(?:PURCHASE\s+AT|PAYMENT\s+TO|TRANSFER\s+TO|WITHDRAWAL)\b|"
        r"\bMONEY\s+OUT\b",
        raw,
        re.I,
    ):
        return "expense"
    return None


def _short_description(raw: str, direction: str | None) -> str:
    if direction == "income":
        if re.search(r"\bPAYMENT\s+FROM\b", raw, re.I):
            return "Payment received"
        if re.search(r"\bTRANSFER\s+FROM\b", raw, re.I):
            return "Transfer received"
        if re.search(r"\bDEPOSIT\b", raw, re.I):
            return "Deposit received"
    if direction == "expense":
        if re.search(r"\bPURCHASE\s+AT\b", raw, re.I):
            return "Purchase"
        if re.search(r"\bPAYMENT\s+TO\b", raw, re.I):
            return "Payment"
        if re.search(r"\bTRANSFER\s+TO\b", raw, re.I):
            return "Transfer sent"
        if re.search(r"\bWITHDRAWAL\b", raw, re.I):
            return "Withdrawal"
    shortened = re.split(
        r"\s+(?:ORIGINAL\s+AMOUNT|REMARK|APV|TRAN#|HASH#)\b",
        raw,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    shortened = re.sub(r"\s+", " ", shortened).strip()
    return f"{shortened[:157]}..." if len(shortened) > 160 else shortened or "-"


def parse_transaction_description(
    raw_description: str,
    *,
    direction: str | None = None,
    reference_number: str | None = None,
) -> ParsedTransactionDescription:
    raw = str(raw_description or "")
    scan_text = raw[:10000]
    parsed_direction = (
        direction
        if direction in {"income", "expense"}
        else _direction_from_text(scan_text)
    )
    party_pattern = (
        _INCOMING_PARTY_RE if parsed_direction == "income" else _OUTGOING_PARTY_RE
    )
    party_match = party_pattern.search(scan_text) if parsed_direction else None
    counterparty = sanitize_counterparty(
        party_match.group("party") if party_match else None
    )

    reference = (reference_number or "").strip() or None
    if not reference:
        reference_match = _REFERENCE_RE.search(scan_text)
        reference = reference_match.group("reference") if reference_match else None

    datetime_match = _DATE_TIME_RE.search(scan_text)
    occurred_at = (
        _parse_datetime(
            datetime_match.group("date"),
            datetime_match.group("time"),
        )
        if datetime_match
        else None
    )
    date_match = _DATE_RE.search(scan_text)
    transaction_date = (
        _parse_date(date_match.group("date")) if date_match else None
    )
    time_match = _TIME_RE.search(scan_text)
    transaction_time = (
        _parse_time(time_match.group("time")) if time_match else None
    )
    time_precision = (
        "second"
        if time_match and len(time_match.group("time").split(":")) == 3
        else "minute" if time_match else None
    )
    if occurred_at:
        transaction_date = occurred_at.date()
        transaction_time = occurred_at.timetz().replace(tzinfo=None)

    return ParsedTransactionDescription(
        direction=parsed_direction,
        counterparty=counterparty,
        occurred_at=occurred_at,
        transaction_date=transaction_date,
        transaction_time=transaction_time,
        time_precision=time_precision,
        reference_number=reference,
        description=_short_description(scan_text, parsed_direction),
        original_description=raw,
    )
