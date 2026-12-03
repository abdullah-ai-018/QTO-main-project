"""Render some pages of a PDF to images. Run as `python -m app.services.documents.render_worker PDF JOBS_JSON`.

Several of these run at once for a big plan set (see pdf_processing.PageRenderer): the upload worker is a daemon process,
so it cannot start child processes of its own with multiprocessing, but it can start independent ones. Each rendered
page is reported on its own line of stdout as soon as it is on disk: {"index": n, "w": width, "h": height, "dpi": dpi,
"tables": [...]}. "tables" is there when the job asks for it: finding the ruled tables of a vector page is the slowest
part of saving its text, so it is done here, in parallel, with the same transform the page context uses. A page that
fails is not reported; the caller renders (or reports) it.
"""

import json
import sys

import fitz

from app.services.context.extract import _tables
from app.services.documents.pdf_processing import _render


def page_tables(page: fitz.Page, dpi: float) -> list:
    """The page's tables in rendered-image pixels, exactly as extract_page_context would find them."""
    return _tables(page, page.rotation_matrix * fitz.Matrix(dpi / 72, dpi / 72))


def main(path: str, jobs: list[dict]) -> None:
    with fitz.open(path) as doc:
        for job in jobs:
            try:
                page = doc[job["index"]]
                width, height, dpi = _render(page, job["image"], job["max_px"], job["dpi"], job["thumb"])
            except Exception:  # noqa: BLE001 - the caller renders (or reports) the pages left out
                continue
            report = {"index": job["index"], "w": width, "h": height, "dpi": dpi}
            if job.get("tables"):
                try:
                    report["tables"] = page_tables(page, dpi)
                except Exception:  # noqa: BLE001 - the caller finds the tables itself
                    pass
            print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], json.loads(sys.argv[2]))
