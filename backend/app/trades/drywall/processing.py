"""Drywall's own steps in a PDF's processing gate.

The shared processing (render, page text, title blocks, OCR) is the same for every trade and lives in
services/documents/pdf_processing.py. What follows is drywall's alone: every page is classified, and every floor plan
is searched for its wall tags. A project that is not bid on drywall never waits for either of them.

A trade adds steps like this: write `steps(db, plan, shared)` here and point `processing_steps` at it in the trade's
__init__.py. Flooring and roofing have none yet, so for them a PDF is ready as soon as the shared steps are done."""

from sqlalchemy.orm import Session

from app.models import PlanFile, WallPage
from app.trades.base import SharedProcessing

LABELS = {"classify": "Classifying pages", "wall_tags": "Finding wall tags"}


def _step(key: str, state: str, message: str) -> dict:
    return {"key": key, "label": LABELS[key], "state": state, "message": message}


def steps(db: Session, plan: PlanFile, shared: SharedProcessing) -> list[dict]:
    """Drywall's steps for this PDF, in the order the progress popup shows them."""
    # Imported here, not at the top: pdf_processing asks the trades for their steps, so a top-level import would loop.
    from app.trades.drywall.ai.wall_workflow import classification_stopped, tag_search_state

    out: list[dict] = []
    count = shared.count

    # Every page has its page classification (the wall analysis of the PDF).
    if not shared.rendered:
        out.append(shared.waiting("classify", LABELS["classify"]))
    else:
        done = sum(
            classification is not None
            for (classification,) in db.query(WallPage.classification).filter(WallPage.sheet_id.in_(shared.pages))
        )
        reason = classification_stopped(db, plan) if done < count else None
        if done >= count:
            out.append(_step("classify", "done", f"{count} pages classified"))
        elif reason:
            out.append(_step("classify", "failed", f"{count - done} of {count} pages were not classified: {reason[:300]} "
                                                   "They are treated as other pages and can be opened. Retry the analysis "
                                                   "on the project page."))
        else:
            out.append(_step("classify", "running", f"Classifying pages: {done} of {count}"))

    # Every floor plan was searched for the wall tags (or there is nothing to search).
    if not shared.rendered:
        out.append(shared.waiting("wall_tags", LABELS["wall_tags"]))
    else:
        out.append(_step("wall_tags", *tag_search_state(db, plan)))

    return out
