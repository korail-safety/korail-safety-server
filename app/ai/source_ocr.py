"""Locate source quotations in scanned Korean report pages using local Tesseract."""

import csv
import logging
import re
import subprocess
import unicodedata
from array import array
from dataclasses import dataclass
from io import BytesIO, StringIO

from PIL import Image
from rapidfuzz import fuzz

from app.core.config import settings

logger = logging.getLogger(__name__)


def _normalized(text: str) -> str:
    return "".join(c.lower() for c in unicodedata.normalize("NFKC", text) if c.isalnum())


@dataclass
class OcrText:
    text: str
    word_indices: array
    boxes: list[dict]

    def locate(self, quote: str) -> list[dict] | None:
        needle = _normalized(quote)
        if not needle or not self.text:
            return None
        start = self.text.find(needle)
        if start >= 0:
            end = start + len(needle)
        else:
            # Short captions and identifiers must match exactly.
            if len(needle) < 8:
                return None
            rough = fuzz.partial_ratio_alignment(needle, self.text, score_cutoff=68)
            if rough is None:
                return None
            # OCR may drop or add characters. Refine both ends independently so a
            # shorter match doesn't spill into a neighbouring row or table cell.
            margin = min(12, max(2, len(needle) // 4))
            best = 0
            for left in range(max(0, rough.dest_start - margin), rough.dest_start + margin + 1):
                lo = max(left + 1, rough.dest_end - margin)
                hi = min(len(self.text), rough.dest_end + margin)
                for right in range(lo, hi + 1):
                    score = fuzz.ratio(needle, self.text[left:right], score_cutoff=best)
                    if score > best:
                        best, start, end = score, left, right
            if best < (92 if len(needle) < 12 else 80):
                return None
        first, last = self.word_indices[start], self.word_indices[end - 1]
        return self.boxes[first : last + 1]


def _read_words(image: Image.Image) -> OcrText:
    data = BytesIO()
    image.save(data, format="PNG")
    proc = subprocess.run(
        [settings.tesseract_cmd, "stdin", "stdout", "-l", "kor", "--psm", "11",
         "-c", "tessedit_create_tsv=1"],
        input=data.getvalue(), capture_output=True, check=True, timeout=45,
    )
    rows = csv.DictReader(StringIO(proc.stdout.decode("utf-8")), delimiter="\t", quoting=csv.QUOTE_NONE)
    text, boxes = [], []
    indices = array("I")
    w, h = image.size
    for row in rows:
        word = _normalized(row["text"])
        if row["level"] != "5" or not word:
            continue
        x, y, width, height = (int(row[k]) for k in ("left", "top", "width", "height"))
        if not (0 <= x < x + width <= w and 0 <= y < y + height <= h):
            continue
        indices.extend([len(boxes)] * len(word))
        boxes.append({"x": x / w, "y": y / h, "width": width / w, "height": height / h})
        text.append(word)
    return OcrText("".join(text), indices, boxes)


def _erase_rules(image: Image.Image, minimum: int) -> Image.Image:
    """Erase long, contiguous dark runs from grayscale scanlines."""
    pixels = bytearray(image.tobytes())
    width, height = image.size
    pattern = re.compile(rb"[\x00-\x95]{%d,}" % max(1, minimum))
    for start in range(0, width * height, width):
        for match in pattern.finditer(pixels[start : start + width]):
            pixels[start + match.start() : start + match.end()] = b"\xff" * len(match[0])
    return Image.frombytes("L", image.size, bytes(pixels))


class ScanLocator:
    """Cache OCR once per referenced page and pass for the duration of one report."""

    def __init__(self):
        self.pages: dict[tuple[int, bool], OcrText | None] = {}

    def locate(self, page, page_no: int, quote: str) -> list[dict] | None:
        for remove_rules in (False, True):
            key = (page_no, remove_rules)
            if key not in self.pages:
                # Match the page viewer's top-left coordinate space, bounded to ~12 MP.
                scale = min(4, 3500 / max(page.get_size()))
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil()
                    if remove_rules:
                        horizontal = _erase_rules(image.convert("L"), int(image.width * 0.13))
                        vertical = _erase_rules(
                            horizontal.transpose(Image.Transpose.TRANSPOSE), int(image.height * 0.025)
                        )
                        image = vertical.transpose(Image.Transpose.TRANSPOSE)
                    self.pages[key] = _read_words(image)
                except (OSError, subprocess.SubprocessError) as exc:
                    logger.warning("Page %s OCR failed (%s)", page_no, type(exc).__name__)
                    self.pages[key] = None
                finally:
                    bitmap.close()
            ocr = self.pages[key]
            if ocr is None:
                return None
            if rects := ocr.locate(quote):
                return rects
        return None
