import re
from dataclasses import dataclass
from datetime import datetime

import pymupdf
import pytesseract

from app.services.ocr_service import extract_page_ocr


@dataclass
class PDFExtraction:
    text: str
    tables: list[list[list[str]]]
    ocr_used: bool
    confidence: float
    page_count: int


def _positioned_table(page) -> list[list[str]] | None:
    words = page.get_text("words", sort=True)
    if not words:
        return None

    lines: list[list[tuple[float, tuple[float, str]]]] = []
    for word in sorted(words, key=lambda item: (item[1], item[0])):
        x0, y0, _, _, text, *_ = word
        line = next(
            (
                candidate
                for candidate in reversed(lines[-3:])
                if abs(candidate[0][0] - y0) < 2.5
            ),
            None,
        )
        if line is None:
            lines.append([(y0, (x0, text))])
        else:
            line.append((y0, (x0, text)))

    header: tuple[float, float, float, float, float, float] | None = None
    for line in lines:
        cells = sorted((item for _, item in line), key=lambda item: item[0])
        labels = [text.casefold() for _, text in cells]
        if "date" not in labels or "balance" not in labels or "money" not in labels:
            continue
        date_x = next(x for x, text in cells if text.casefold() == "date")
        balance_x = next(x for x, text in cells if text.casefold() == "balance")
        details_x = next(
            (
                x
                for x, text in cells
                if text.casefold() in {"description", "transaction", "details"}
            ),
            None,
        )
        money_in_x = next(
            (
                cells[index][0]
                for index, label in enumerate(labels[:-1])
                if label == "money" and labels[index + 1] == "in"
            ),
            None,
        )
        money_out_x = next(
            (
                cells[index][0]
                for index, label in enumerate(labels[:-1])
                if label == "money" and labels[index + 1] == "out"
            ),
            None,
        )
        if details_x is not None and money_in_x is not None and money_out_x is not None:
            header = (line[0][0], date_x, details_x, money_in_x, money_out_x, balance_x)
            break
    if header is None:
        return None

    header_y, date_x, details_x, money_in_x, money_out_x, balance_x = header
    in_out_boundary = money_out_x - 8
    out_balance_boundary = (money_out_x + balance_x) / 2
    date_pattern = re.compile(
        r"^(?:[A-Za-z]{3}\s+\d{1,2},?\s+\d{4}"
        r"|\d{1,2}\s+[A-Za-z]{3}\s+\d{4}"
        r"|\d{1,2}[-/]\d{1,2}[-/]\d{4})$"
    )
    amount_pattern = re.compile(r"^\(?[-+]?\s*[\d,]+(?:\.\d{1,2})?\)?$")
    date_formats = (
        "%b %d %Y",
        "%b %d, %Y",
        "%d %b %Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
    )
    rows = [["Date", "Description", "Credit", "Debit", "Balance", "Reference", "Currency"]]
    current_date: str | None = None
    description: list[str] = []
    credit: list[str] = []
    debit: list[str] = []
    balance: list[str] = []
    currency: list[str] = []

    def finish_row() -> None:
        if current_date is None:
            return
        rows.append(
            [
                current_date,
                " ".join(description).strip(),
                " ".join(credit).strip(),
                " ".join(debit).strip(),
                " ".join(balance).strip(),
                "",
                currency[0] if currency else "",
            ]
        )

    for line in lines:
        cells = sorted((item for _, item in line), key=lambda item: item[0])
        line_y = line[0][0]
        if line_y <= header_y:
            continue
        date_parts = [
            text
            for x, text in cells
            if date_x - 2 <= x < details_x
        ]
        date_text = " ".join(date_parts).strip()
        normalized_date = re.sub(r"\s+", " ", date_text)
        if date_pattern.fullmatch(normalized_date):
            valid_date = False
            for date_format in date_formats:
                try:
                    datetime.strptime(normalized_date, date_format)
                    valid_date = True
                    break
                except ValueError:
                    continue
            if valid_date:
                finish_row()
                current_date = normalized_date
                description = []
                credit = []
                debit = []
                balance = []
                currency = []

        if current_date is None:
            continue
        for x, text in cells:
            if details_x <= x < money_in_x - 15:
                description.append(text)
            elif money_in_x - 15 <= x < in_out_boundary:
                if text.upper() in {"USD", "KHR"}:
                    currency.append(text.upper())
                elif not credit and amount_pattern.fullmatch(text):
                    credit.append(text)
            elif in_out_boundary <= x < out_balance_boundary:
                if text.upper() in {"USD", "KHR"}:
                    currency.append(text.upper())
                elif not debit and amount_pattern.fullmatch(text):
                    debit.append(text)
            elif x >= out_balance_boundary:
                if not balance and amount_pattern.fullmatch(text):
                    balance.append(text)

    finish_row()
    return rows if len(rows) > 1 else None


def extract_pdf(content: bytes, max_pages: int) -> PDFExtraction:
    if not content.startswith(b"%PDF-"):
        raise ValueError("The uploaded file is not a valid PDF.")
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, pymupdf.EmptyFileError) as exc:
        raise ValueError("The PDF could not be opened.") from exc

    with document:
        if document.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported.")
        if document.page_count == 0 or document.page_count > max_pages:
            raise ValueError(f"PDF must contain between 1 and {max_pages} pages.")

        page_texts = []
        tables = []
        ocr_confidences = []
        ocr_used = False
        for page in document:
            page_text = page.get_text("text").strip()
            if page_text:
                page_texts.append(page_text)
            finder = getattr(page, "find_tables", None)
            page_tables = []
            if finder:
                for table in finder().tables:
                    rows = table.extract()
                    if rows:
                        page_tables.append(
                            [
                                [str(cell or "").strip() for cell in row]
                                for row in rows
                            ]
                        )
            if not page_tables:
                positioned = _positioned_table(page)
                if positioned:
                    page_tables.append(positioned)
            tables.extend(page_tables)

            if not page_text:
                ocr_used = True
                try:
                    ocr_text, confidence = extract_page_ocr(page)
                except (
                    OSError,
                    RuntimeError,
                    pytesseract.TesseractError,
                    pytesseract.TesseractNotFoundError,
                ) as exc:
                    raise RuntimeError(
                        "OCR was required, but Tesseract could not process this page. "
                        "Install Tesseract and verify OCR_LANGUAGES."
                    ) from exc
                if ocr_text:
                    page_texts.append(ocr_text)
                ocr_confidences.append(confidence)

        confidence = (
            min(ocr_confidences) if ocr_confidences else 1.0
        )
        return PDFExtraction(
            text="\n".join(page_texts),
            tables=tables,
            ocr_used=ocr_used,
            confidence=confidence,
            page_count=document.page_count,
        )
