"""Faster versions of the two PyMuPDF steps that take most of a table search on a CAD page, with the same results.

page.find_tables() is pure Python in these places:
  - "is there text in this rectangle?" (TextPage.extractTextbox) walks every character of the page through the C
    bindings again for every rectangle it asks about;
  - Table.extract() tests every character of the page against every row, one function call each.
Here the characters are read once per text page, and each row looks only at the characters at its own height.

Both are copies of PyMuPDF 1.25 logic, so they are used only with that release and only inside `fast_tables()` on the
thread that opened it. Everything else runs PyMuPDF's own code.
"""

from __future__ import annotations

import threading
from bisect import bisect_left
from contextlib import contextmanager

import pymupdf
from pymupdf import table as pymupdf_table

SUPPORTED = pymupdf.VersionBind.startswith("1.25.")
_local = threading.local()


def _text_lines(textpage) -> list:
    """[(line bbox union, [(x0, y0, x1, y1, escaped character)])] for every text line of a MuPDF text page."""
    mupdf = pymupdf.mupdf
    lines = []
    for block in textpage:
        if block.m_internal.type != mupdf.FZ_STEXT_BLOCK_TEXT:
            continue
        for line in block:
            chars = []
            for ch in line:
                r = pymupdf.JM_char_bbox(line, ch)
                chars.append((r.x0, r.y0, r.x1, r.y1, pymupdf.make_escape(ch.m_internal.c)))
            if chars:
                bound = (min(c[0] for c in chars), min(c[1] for c in chars),
                         max(c[2] for c in chars), max(c[3] for c in chars))
                lines.append((bound, chars))
    return lines


def _copy_rectangle(textpage, area) -> str:
    """pymupdf.JM_copy_rectangle: the characters overlapping `area`, a newline between lines that have any."""
    cache = getattr(_local, "textpages", None)
    if cache is None:
        return _original_copy_rectangle(textpage, area)
    entry = cache.get(id(textpage))
    if entry is None:  # the text page is kept with its lines, so its id cannot be reused while the entry lives
        entry = cache[id(textpage)] = (textpage, _text_lines(textpage))
    x0, y0, x1, y1 = area.x0, area.y0, area.x1, area.y1
    parts: list[str] = []
    need_new_line = False
    for (lx0, ly0, lx1, ly1), chars in entry[1]:
        if lx0 >= x1 or ly0 >= y1 or lx1 <= x0 or ly1 <= y0:
            continue  # no character of this line can overlap
        found = [c[4] for c in chars if not (c[0] >= x1 or c[1] >= y1 or c[2] <= x0 or c[3] <= y0)]
        if found:
            if need_new_line:
                parts.append("\n")
            parts.extend(found)
            need_new_line = True
    return "".join(parts)


def _get_textbox(page, rect, textpage=None) -> str:
    """Page.get_textbox without a text page builds (and here would read) a new one at every call: the table header search
    calls it once per cell, so the page's default text page is made once and used again."""
    pages = getattr(_local, "default_pages", None)
    if textpage is None and pages is not None:
        entry = pages.get(id(page))
        if entry is None:
            entry = pages[id(page)] = (page, page.get_textpage())
        textpage = entry[1]
    return _original_get_textbox(page, rect, textpage=textpage)


def _extract(self, **kwargs) -> list:
    """pymupdf.table.Table.extract with the page's characters sorted by height once."""
    if getattr(_local, "textpages", None) is None:
        return _original_extract(self, **kwargs)
    chars = pymupdf_table.CHARS
    held = getattr(_local, "chars", None)
    if held is None or held[0] is not chars or held[1] != len(chars):
        mids = [((c["top"] + c["bottom"]) / 2, (c["x0"] + c["x1"]) / 2) for c in chars]
        order = sorted(range(len(chars)), key=lambda i: mids[i][0])
        held = _local.chars = (chars, len(chars), mids, order, [mids[i][0] for i in order])
    _, _, mids, order, heights = held
    table_arr = []
    for row in self.rows:
        x0, top, x1, bottom = row.bbox
        band = order[bisect_left(heights, top):bisect_left(heights, bottom)]
        row_chars = sorted(i for i in band if x0 <= mids[i][1] < x1)  # back in the page's character order
        arr = []
        for cell in row.cells:
            if cell is None:
                cell_text = None
            else:
                left, upper, right, lower = cell
                cell_chars = [chars[i] for i in row_chars if left <= mids[i][1] < right and upper <= mids[i][0] < lower]
                if cell_chars:
                    kwargs["x_shift"] = cell[0]
                    kwargs["y_shift"] = cell[1]
                    if "layout" in kwargs:
                        kwargs["layout_width"] = cell[2] - cell[0]
                        kwargs["layout_height"] = cell[3] - cell[1]
                    cell_text = pymupdf_table.extract_text(cell_chars, **kwargs)
                else:
                    cell_text = ""
            arr.append(cell_text)
        table_arr.append(arr)
    return table_arr


if SUPPORTED:
    _original_copy_rectangle = pymupdf.JM_copy_rectangle
    _original_extract = pymupdf_table.Table.extract
    pymupdf.JM_copy_rectangle = _copy_rectangle
    pymupdf_table.Table.extract = _extract
    _original_get_textbox = pymupdf.Page.get_textbox
    pymupdf.Page.get_textbox = _get_textbox


@contextmanager
def fast_tables():
    """Use the faster steps for the table search of one page made inside this block, on this thread. The page must not
    be changed inside the block."""
    previous = getattr(_local, "textpages", None), getattr(_local, "default_pages", None)
    _local.textpages, _local.default_pages = ({}, {}) if SUPPORTED else (None, None)
    _local.chars = None
    try:
        yield
    finally:
        _local.textpages, _local.default_pages = previous
        _local.chars = None
