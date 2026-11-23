"""Render some pages of a PDF to images. Run as `python -m app.services.documents.render_worker PDF JOBS_JSON`.

Several of these run at once for a big plan set (see pdf_processing._prerender): the upload worker is a daemon process,
so it cannot start child processes of its own with multiprocessing, but it can start independent ones. Prints a JSON
object {page index: [width, height, dpi]}.
"""

import json
import sys

import fitz

from app.services.documents.pdf_processing import _render


def main(path: str, jobs: list[dict]) -> dict:
    out = {}
    with fitz.open(path) as doc:
        for job in jobs:
            page = doc[job["index"]]
            try:
                width, height, dpi = _render(page, job["image"], job["max_px"], job["dpi"], job["thumb"])
            except Exception:  # noqa: BLE001 - the caller renders (or reports) the pages left out
                continue
            out[str(job["index"])] = [width, height, dpi]
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], json.loads(sys.argv[2]))))
