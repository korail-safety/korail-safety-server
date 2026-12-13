"""Fill missing citation boxes in an existing analysis without regenerating its content."""

import argparse
from uuid import UUID

import pypdfium2 as pdfium
from sqlalchemy import select

from app.ai.analysis_service import locate_source_rects
from app.ai.source_ocr import ScanLocator
from app.core.database import SessionLocal
from app.core.storage import read_bytes
from app.models.extracted_item import ExtractedItem
from app.models.report import Report


def backfill(video_id: UUID) -> int:
    with SessionLocal() as db:
        report = db.scalars(select(Report).where(Report.video_id == video_id)).one()
        items = db.scalars(select(ExtractedItem).where(ExtractedItem.video_id == video_id)).all()
        pending = []
        for item in items:
            raw = item.source_rects or []
            if raw and "page" in raw[0]:
                sources = [dict(source) for source in raw]
            elif not raw and item.source_page and item.source_text:
                sources = [{"page": item.source_page, "text": item.source_text, "rects": None}]
            else:
                continue
            if any(not source.get("rects") and source.get("text") for source in sources):
                original = (item.source_rects, item.source_page, item.source_text)
                pending.append((item.id, original, sources))
        if not pending:
            return 0

        count = 0
        with pdfium.PdfDocument(read_bytes(report.file_key)) as pdf:
            scans = ScanLocator()
            for item_id, original, sources in pending:
                added = 0
                for source in sources:
                    page = source.get("page")
                    if not source.get("rects") and source.get("text") and page and 1 <= page <= len(pdf):
                        rects = locate_source_rects(pdf, page, source["text"], scans)
                        if rects:
                            source["rects"] = rects
                            added += 1
                if added:
                    # A concurrent analysis may have replaced these citations during OCR.
                    current = db.get(ExtractedItem, item_id, with_for_update=True, populate_existing=True)
                    if current and (current.source_rects, current.source_page, current.source_text) == original:
                        current.source_rects = sources
                        count += added
        db.commit()
        return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video_ids", type=UUID, nargs="+")
    for video_id in parser.parse_args().video_ids:
        print(f"{video_id}: {backfill(video_id)} citations updated")
