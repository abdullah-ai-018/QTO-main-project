"""Decides how a wall type is built when its legend leaves something out: which faces take board and what board.

A legend often prints "(1) LAYER 5/8" GWB" and nothing about the sides, or a board with no thickness. An estimator does
not stop there: he applies the usual conventions and states his assumption. This module asks Gemini to do the same,
once per wall type, from the legend line and the project's own general notes, and keeps the answer (with how sure it is
and why) on the wall type. Nothing here knows any particular PDF.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from app.services.ai import vision_providers as vp

log = logging.getLogger(__name__)

TIMEOUT_S = 25
SURE = 0.7  # below this the estimator is asked instead of the app deciding

SYSTEM = (
    "You are a senior commercial drywall estimator reading one partition-type legend line from a set of plans. "
    "Decide how the wall is built so it can be taken off, using the usual estimating conventions, and answer only JSON.\n"
    "Rules, in this order:\n"
    "1. Text that names the sides controls ('one side', 'each side', 'side A/side B', 'furring', 'liner').\n"
    "2. '(N) LAYER(S) of board' with no side named means N layers on EACH side (two faces), unless a signal below says otherwise.\n"
    "3. Furring, liner or chase walls built against masonry/concrete, and a wall that has board on one face only, have ONE face.\n"
    "4. Tile / wet-wall backer (cement board, tile backer panel): the board is on the wet (tile) face only unless the text says each side; "
    "the other face is gypsum only if the text or general notes say so, otherwise nothing, and lower your confidence.\n"
    "5. Shaft walls: shaftliner on the shaft face, gypsum on the room face (two different boards).\n"
    "6. Rated walls (hour ratings, UL, Type X): both faces, same layers, unless the text says otherwise.\n"
    "7. When a board's thickness or type is missing, take it from the project's general notes (for example 'U.O.N.'); "
    "otherwise 5/8\" for a rated wall (Type X) or 5/8\" regular for a commercial wall, and list it in 'assumed'.\n"
    "Never invent a board the text does not support. Use board names like 5/8\" Type X GWB, 5/8\" GWB, 1/2\" cement board, 1\" shaftliner. "
    "Set 'confidence' from 0 to 1: 1 only when the text states it; about 0.8 for a standard convention; below 0.6 when you are guessing."
)

SCHEMA_HINT = ('{"faces":[{"material":"string","layers":1}],"confidence":0.0,"assumed":["string"],"reason":"short"}; '
               'one entry in faces for a one-sided wall, two for a wall with board on both faces (side A first); '
               'a face with no board is left out.')


def _clean(answer: dict) -> dict | None:
    faces = []
    for face in (answer.get("faces") or [])[:2]:
        material, layers = str((face or {}).get("material") or "").strip(), (face or {}).get("layers")
        if not material or not isinstance(layers, (int, float)) or not 1 <= int(layers) <= 4:
            return None
        faces.append({"material": material[:80], "layers": int(layers)})
    try:
        confidence = max(0.0, min(1.0, float(answer.get("confidence"))))
    except (TypeError, ValueError):
        return None
    if not faces:
        return None
    return {"faces": faces, "confidence": round(confidence, 2),
            "assumed": [str(a)[:160] for a in (answer.get("assumed") or [])[:5]],
            "reason": str(answer.get("reason") or "")[:300]}


def decide(legend: str, notes: str = "") -> tuple[dict | None, dict]:
    """The faces and boards of a wall type: {"faces", "confidence", "assumed", "reason"} or None, and the usage."""
    user = (f"Legend line of the wall type:\n{legend[:1500]}\n\nGeneral notes of the project (may set defaults):\n"
            f"{(notes or '(none)')[:2000]}\n\nAnswer as JSON like {SCHEMA_HINT}")
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wall-decision")
    future = pool.submit(vp.ask_gemini_text, SYSTEM, user)
    try:
        answer, usage = future.result(timeout=TIMEOUT_S)
    except FutureTimeout:
        log.warning("wall decision timed out")
        return None, {}
    except Exception as exc:  # no key, network, bad JSON: the wall keeps the safe reading and the estimator is asked
        log.warning("wall decision failed: %s", exc)
        return None, {}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return _clean(answer if isinstance(answer, dict) else {}), usage or {}


def sure(decision: dict | None) -> bool:
    return bool(decision and decision.get("faces") and decision.get("confidence", 0) >= SURE)
