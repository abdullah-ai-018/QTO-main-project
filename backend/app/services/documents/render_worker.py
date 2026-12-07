"""Render some pages of a PDF to images and read them. Run as `python -m app.services.documents.render_worker PDF JOBS_JSON`.

Several of these run at once for a big plan set (see pdf_processing.PageRenderer): the upload worker is a daemon process,
so it cannot start child processes of its own with multiprocessing, but it can start independent ones. Each page is
reported on its own line of stdout as soon as it is done: {"index": n, "w": width, "h": height, "dpi": dpi,
"read": {...PageRead...}, "tables": [...] or null, "table_note": ""}.

The page is read here, once, with the image: its text, pictures, links and label (PageRead). Its ruled tables are found
here too, within settings.table_time_budget_s; a page whose tables take longer keeps its text and reports
"tables skipped: time limit". A page that fails is not reported; the caller renders (or reads) it.
"""

import json
import sys

import fitz

from app.core.config import settings
from app.services.context.extract import page_tables
from app.services.documents.pdf_processing import PageRead, _render


def main(path: str, jobs: list[dict]) -> None:
    with fitz.open(path) as doc:
        for job in jobs:
            try:
                page = doc[job["index"]]
                width, height, dpi = _render(page, job["image"], job["max_px"], job["dpi"], job["thumb"])
                read = PageRead.from_page(page)
                report = {"index": job["index"], "w": width, "h": height, "dpi": dpi, "read": read.to_json()}
            except Exception:  # noqa: BLE001 - the caller renders (or reads) the pages left out
                continue
            if job.get("tables"):  # searched inside this document, before it closes: the page is never used after that
                transform = page.rotation_matrix * fitz.Matrix(dpi / 72, dpi / 72)
                tables, note = page_tables(page, transform, settings.table_time_budget_s)
                report["tables"], report["table_note"] = tables, note
            try:
                line = json.dumps(report)
            except (TypeError, ValueError):  # a value JSON cannot hold: the caller reads this page itself
                continue
            print(line, flush=True)


if __name__ == "__main__":
    main(sys.argv[1], json.load(sys.stdin) if sys.argv[2] == "-" else json.loads(sys.argv[2]))
