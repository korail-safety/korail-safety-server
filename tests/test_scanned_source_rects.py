import unittest
from array import array
from io import BytesIO
from unittest.mock import patch

import pypdfium2 as pdfium
from PIL import Image

from app.ai.analysis_service import locate_source_rects
from app.ai.source_ocr import OcrText, ScanLocator


class ScannedSourceRectsTest(unittest.TestCase):
    def test_scanned_page_reuses_ocr_and_only_marks_the_quoted_words(self):
        pdf_bytes = BytesIO()
        Image.new("RGB", (120, 80), "white").save(pdf_bytes, format="PDF")
        words = ["개요", "신호", "확인", "표안쪽"]
        boxes = [
            {"x": i / 4, "y": 0.5, "width": 0.1, "height": 0.1}
            for i in range(len(words))
        ]
        indices = array("I", [i for i, word in enumerate(words) for _ in word])
        body = OcrText("".join(words), indices, boxes)
        caption = OcrText("선로전환기정비", array("I", [0] * 7), [boxes[-1]])
        with (
            pdfium.PdfDocument(pdf_bytes.getvalue()) as pdf,
            patch("app.ai.source_ocr._read_words", side_effect=[body, caption]) as read,
        ):
            scans = ScanLocator()
            for quote, expected in [
                ("신호 확인", boxes[1:3]),
                ("선로전환기 정비", [boxes[-1]]),
                ("개요", [boxes[0]]),
                ("전혀 다른 근거 문장", None),
            ]:
                self.assertEqual(locate_source_rects(pdf, 1, quote, scans), expected)
            self.assertEqual(read.call_count, 2)
