from io import BytesIO

import pymupdf
from PIL import Image
import pytesseract
from pytesseract import Output

from app.config import settings


def extract_page_ocr(page) -> tuple[str, float]:
    if settings.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
    image = Image.open(BytesIO(pixmap.tobytes("png")))
    result = pytesseract.image_to_data(
        image,
        lang=settings.ocr_languages,
        output_type=Output.DICT,
        timeout=settings.ocr_timeout_seconds,
    )
    lines: dict[tuple[int, int, int], list[tuple[int, int, str]]] = {}
    confidences = []
    for index, (word, confidence) in enumerate(zip(result["text"], result["conf"])):
        word = word.strip()
        try:
            confidence_value = float(confidence)
        except (TypeError, ValueError):
            continue
        if word and confidence_value >= 0:
            key = (
                int(result["page_num"][index]),
                int(result["block_num"][index]),
                int(result["line_num"][index]),
            )
            left = int(result["left"][index])
            width = int(result["width"][index])
            lines.setdefault(key, []).append((left, width, word))
            confidences.append(confidence_value / 100)
    confidence = sum(confidences) / len(confidences) if confidences else 0.0
    output_lines = []
    for words in lines.values():
        cells: list[str] = []
        right_edge = None
        for left, width, word in sorted(words):
            if right_edge is None or left - right_edge > 45:
                cells.append(word)
            else:
                cells[-1] += f" {word}"
            right_edge = left + width
        output_lines.append("\t".join(cells))
    return "\n".join(output_lines), confidence
