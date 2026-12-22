"""Deterministic + AI-assisted Roofing sheet classification across the 11 Roofing categories.

Deterministic rules run first on extracted title block metadata and page text.
AI is used only when text rules cannot settle the page with high confidence,
and uncertain pages are never marked verified automatically.
"""

import logging
import re
from pathlib import Path

from PIL import Image

from app.core.config import settings
from app.roofing_schemas import ROOF_PAGE_CATEGORIES
from app.services.ai import llm, vision_providers as vp

log = logging.getLogger(__name__)

# Confidence threshold below which pages are flagged for estimator review.
VERIFIED_THRESHOLD = 0.85
NEEDS_REVIEW_THRESHOLD = 0.75

_CATEGORY_SET = set(ROOF_PAGE_CATEGORIES)

# Deterministic classification rules ordered by specificity.
_RULES: list[tuple[str, float, re.Pattern[str], re.Pattern[str] | None, str]] = [
    (
        "Roof Demolition Plan",
        0.92,
        re.compile(r"\b(?:ROOF\s+DEMOLITION|DEMO(?:LITION)?\s+ROOF|TEAR[\s-]*OFF\s+PLAN|REROOF\s+DEMO)\b", re.I),
        re.compile(r"\b(?:REMOVE\s+EXISTING\s+ROOF|EXISTING\s+MEMBRANE\s+TO\s+BE\s+REMOVED|ROOF\s+DEMO)\b", re.I),
        "Matched Roof Demolition Plan title or notes.",
    ),
    (
        "Roof Framing Plan",
        0.92,
        re.compile(r"\b(?:ROOF\s+FRAMING|ROOF\s+STRUCTURAL\s+PLAN|FRAMING\s+PLAN\s*[-–]?\s*ROOF|RAFTER|TRUSS\s+PLAN)\b", re.I),
        re.compile(r"\b(?:ROOF\s+JOIST|STEEL\s+DECK|METAL\s+DECK|BAR\s+JOIST|ROOF\s+BEAM|TRUSS)\b", re.I),
        "Matched Roof Framing Plan title or structural roof framing indicators.",
    ),
    (
        "Roof Drainage Plan",
        0.92,
        re.compile(r"\b(?:ROOF\s+DRAINAGE|DRAINAGE\s+PLAN|TAPERED\s+INSULATION\s+PLAN|CRICKET\s+PLAN)\b", re.I),
        re.compile(r"\b(?:PRIMARY\s+DRAIN|OVERFLOW\s+DRAIN|SCUPPER|SLOPE\s+TO\s+DRAIN|SADDLE|CRICKET)\b", re.I),
        "Matched Roof Drainage Plan title or drainage/tapered layout indicators.",
    ),
    (
        "Roof Assembly Schedule",
        0.91,
        re.compile(
            r"\b(?:ROOF\s+(?:ASSEMBLY|TYPE|SYSTEM)\s+(?:SCHEDULE|LEGEND|KEY)|ROOFING\s+(?:MATERIAL\s+)?SCHEDULE|ROOF\s+ASSEMBLY\s+SCHEDULE)\b",
            re.I,
        ),
        re.compile(r"\b(?:ROOF\s+TYPE|ASSEMBLY\s+NO|TPO|EPDM|PVC|POLYISO|COVER\s+BOARD|R-VALUE)\b", re.I),
        "Matched Roof Assembly Schedule heading.",
    ),
    (
        "Roof Detail",
        0.90,
        re.compile(
            r"\b(?:ROOF(?:ING)?\s+DETAILS?|PARAPET\s+DETAIL|FLASHING\s+DETAIL|CURB\s+DETAIL|SCUPPER\s+DETAIL|"
            r"(?:FIRESTONE|CARLISLE|GAF|ELEVATE|JOHNS\s+MANVILLE|SIKA|SARNAFIL|SOPREMA|VERSICO)\s+ROOFING)\b",
            re.I,
        ),
        re.compile(r"\b(?:COUNTERFLASHING|BASE\s+FLASHING|TERMINATION\s+BAR|CANT\s+STRIP|DRIP\s+EDGE|ROOF\s+DRAIN|COPING|MEMBRANE)\b", re.I),
        "Matched Roof Detail or manufacturer roofing detail sheet.",
    ),
    (
        "Roof Plan",
        0.91,
        re.compile(r"\b(?:ROOF\s+PLAN|OVERALL\s+ROOF|UPPER\s+ROOF|LOWER\s+ROOF|MAIN\s+ROOF\s+PLAN|PENTHOUSE\s+ROOF)\b", re.I),
        re.compile(r"\b(?:PARAPET|SLOPE|RIDGE|VALLEY|ROOF\s+DRAIN|SKYLIGHT|ROOF\s+HATCH)\b", re.I),
        "Matched Roof Plan title.",
    ),
    (
        "Building Section",
        0.89,
        re.compile(r"\b(?:BUILDING\s+SECTIONS?|WALL\s+SECTION|LONGITUDINAL\s+SECTION|TRANSVERSE\s+SECTION|CROSS\s+SECTION)\b", re.I),
        None,
        "Matched Building Section title.",
    ),
    (
        "Building Elevation",
        0.89,
        re.compile(r"\b(?:BUILDING\s+ELEVATIONS?|EXTERIOR\s+ELEVATIONS?|NORTH\s+ELEVATION|SOUTH\s+ELEVATION|EAST\s+ELEVATION|WEST\s+ELEVATION|ELEVATIONS)\b", re.I),
        None,
        "Matched Building Elevation title.",
    ),
    (
        "Roofing Specification",
        0.91,
        re.compile(r"\b(?:ROOFING\s+SPECIFICATIONS?|MEMBRANE\s+ROOFING\s+SPEC|DIVISION\s+07\b|SECTION\s+07\s*\d{2}\s*\d{2}\s*[-–:])", re.I),
        re.compile(r"\b(?:PART\s+1\s*[-–]?\s*GENERAL|PART\s+2\s*[-–]?\s*PRODUCTS|PART\s+3\s*[-–]?\s*EXECUTION|WARRANTY|SUBMITTALS)\b", re.I),
        "Matched Division 07 / Roofing Specification indicators.",
    ),
    (
        "General Architectural Plan",
        0.80,
        re.compile(r"\b(?:FLOOR\s+PLAN|SITE\s+PLAN|KEY\s+PLAN|COVER\s+SHEET|INDEX\s+OF\s+DRAWINGS|GENERAL\s+NOTES|LIFE\s+SAFETY)\b", re.I),
        None,
        "Matched general architectural sheet title.",
    ),
]

# Drawing number hints when title block text is sparse.
_NUMBER_HINTS: list[tuple[re.Pattern[str], str, float]] = [
    (re.compile(r"^RD[-.]?\d+", re.I), "Roof Demolition Plan", 0.78),
    (re.compile(r"^RP[-.]?\d+", re.I), "Roof Plan", 0.78),
    (re.compile(r"^S[-.]?1\d{2}", re.I), "Roof Framing Plan", 0.60),
    (re.compile(r"^A[-.]?3\d{2}", re.I), "Building Section", 0.62),
    (re.compile(r"^A[-.]?2\d{2}", re.I), "Building Elevation", 0.62),
    (re.compile(r"^A[-.]?5\d{2}", re.I), "Roof Detail", 0.60),
]

_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "detected_page_type": {"type": "string", "enum": list(ROOF_PAGE_CATEGORIES)},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
        "extracted_title": {"type": "string"},
        "drawing_number": {"type": "string"},
    },
    "required": ["detected_page_type", "confidence", "reason"],
    "additionalProperties": False,
}


_NON_ROOF_SCHEDULE_RE = re.compile(
    r"\b(?:WINDOW|DOOR|FINISH|HARDWARE|PLUMBING|ELECTRICAL|LIGHTING|FIXTURE|LOUVER|PARTITION)\s+SCHEDULES?\b",
    re.I,
)


def classify_roof_page_deterministic(
    *,
    drawing_number: str,
    extracted_title: str,
    lines: list[dict],
    is_ocr: bool = False,
) -> dict:
    """Classify a roofing PDF page deterministically from title block and page text."""
    title_clean = " ".join((extracted_title or "").split())
    text_sample = "\n".join(" ".join(str(line.get("text") or "").split()) for line in lines[:250] if line.get("text"))
    header_sample = "\n".join(
        " ".join(str(line.get("text") or "").split())
        for line in lines[:80]
        if line.get("text") and len(str(line.get("text") or "").strip()) <= 120
    )

    is_non_roof_schedule = bool(_NON_ROOF_SCHEDULE_RE.search(title_clean))

    # 1. Strong title match first.
    if title_clean:
        for category, conf, title_re, body_re, reason in _RULES:
            if is_non_roof_schedule and category == "Roof Assembly Schedule":
                continue
            if title_re.search(title_clean):
                boost = 0.03 if (body_re and body_re.search(text_sample)) else 0.0
                final_conf = min(0.98, conf + boost)
                return {
                    "detected_page_type": category,
                    "classification_confidence": round(final_conf, 3),
                    "detection_source": "deterministic_rules",
                    "review_status": "needs_review" if is_ocr else ("verified" if final_conf >= VERIFIED_THRESHOLD else "unverified"),
                    "evidence": {"rule": reason, "matched_on": "title", "title": title_clean},
                }

    # 2. Prominent header/text heading match.
    for category, conf, title_re, body_re, reason in _RULES:
        if is_non_roof_schedule and category == "Roof Assembly Schedule":
            continue
        if title_re.search(header_sample):
            score = conf - 0.05
            if body_re and body_re.search(text_sample):
                score += 0.03
            final_conf = round(min(0.95, score), 3)
            return {
                "detected_page_type": category,
                "classification_confidence": final_conf,
                "detection_source": "deterministic_rules",
                "review_status": "needs_review" if is_ocr else ("verified" if final_conf >= VERIFIED_THRESHOLD else "unverified"),
                "evidence": {"rule": reason, "matched_on": "page_headings"},
            }

    # 3. Full-text body keywords (lower confidence -> unverified / needs_review).
    if text_sample and not is_non_roof_schedule:
        for category, conf, title_re, body_re, reason in _RULES:
            if title_re.search(text_sample) or (body_re and len(body_re.findall(text_sample)) >= 2):
                final_conf = round(max(0.58, conf - 0.22), 3)
                return {
                    "detected_page_type": category,
                    "classification_confidence": final_conf,
                    "detection_source": "deterministic_rules",
                    "review_status": "needs_review",
                    "evidence": {"rule": reason, "matched_on": "body_text"},
                }

    # 4. Drawing number prefix hint (never auto-verified).
    num_clean = (drawing_number or "").strip()
    if num_clean:
        for pattern, category, conf in _NUMBER_HINTS:
            if pattern.match(num_clean):
                return {
                    "detected_page_type": category,
                    "classification_confidence": conf,
                    "detection_source": "deterministic_rules",
                    "review_status": "needs_review",
                    "evidence": {"rule": f"Drawing number prefix hint ({num_clean})", "matched_on": "drawing_number"},
                }

    return {
        "detected_page_type": "Other / Unknown",
        "classification_confidence": 0.25 if text_sample else 0.1,
        "detection_source": "deterministic_rules",
        "review_status": "needs_review",
        "evidence": {"rule": "No confident roofing sheet pattern matched."},
    }


def classify_roof_page(
    *,
    drawing_number: str,
    extracted_title: str,
    lines: list[dict],
    image_path: str | None = None,
    page_number: int = 1,
    is_ocr: bool = False,
    allow_ai: bool = True,
    ai_state: dict | None = None,
) -> dict:
    """Classify a roofing page using deterministic rules first, falling back to AI only when uncertain."""
    from app.services.roofing.rules import classify_ai_error

    det = classify_roof_page_deterministic(
        drawing_number=drawing_number,
        extracted_title=extracted_title,
        lines=lines,
        is_ocr=is_ocr,
    )
    if not allow_ai or (det["classification_confidence"] >= NEEDS_REVIEW_THRESHOLD and det["detected_page_type"] != "Other / Unknown"):
        return det

    jev_allowed = ai_state.get("jev", True) if ai_state is not None else True
    gemini_allowed = ai_state.get("gemini", True) if ai_state is not None else True

    # 1. Try Jev (TypeSafe decision model) first when configured and an image is available.
    if jev_allowed and image_path and Path(image_path).is_file() and settings.typesafe_api_key and not settings.ai_mock:
        from app.services.roofing.ai_detector import classify_roof_page_with_jev

        try:
            with Image.open(image_path) as img:
                jev_res = classify_roof_page_with_jev(
                    img,
                    lines,
                    page_number,
                    drawing_number=drawing_number,
                    extracted_title=extracted_title,
                    raise_on_error=True,
                )
            if jev_res and jev_res["detected_page_type"] != "Other / Unknown":
                return jev_res
        except llm.AIError as exc:
            log.warning("Jev roofing page classification skipped on page %s: %s", page_number, exc)
            st, code = classify_ai_error(exc)
            if ai_state is not None:
                ai_state["last_error"] = {"status": st, "code": code, "message": str(exc), "provider": "jev"}
                if st in ("payment_required", "failed") or code in ("provider_rate_limited",):
                    ai_state["jev"] = False
        except Exception as exc:
            log.warning("Could not classify page %s with Jev: %s", page_number, exc)
            if ai_state is not None:
                ai_state["last_error"] = {"status": "failed", "code": "provider_error", "message": str(exc), "provider": "jev"}

    # 2. Fall back to Gemini only when configured and live AI mode is enabled.
    if not gemini_allowed or settings.ai_mock or not settings.gemini_api_key:
        return det

    text_digest = "\n".join(" ".join(str(line.get("text") or "").split()) for line in lines[:180] if line.get("text"))[:6000]
    prompt = (
        f"Classify PDF page {page_number} of a Roofing construction document set.\n"
        f"Title block drawing number: {drawing_number or 'unknown'}\n"
        f"Title block extracted title: {extracted_title or 'unknown'}\n\n"
        f"Allowed categories: {', '.join(ROOF_PAGE_CATEGORIES)}.\n"
        "Never fabricate missing information. If uncertain, return 'Other / Unknown' with low confidence."
    )
    system = (
        "You are a Senior Roofing Estimator classifying construction drawing and specification pages. "
        "Return strict JSON matching the schema."
    )
    model_name = settings.gemini_page_model or settings.assistant_gemini_model or None
    # Hydrogen models reject thinking_level='minimal' forced by max_output_tokens != None
    effective_model = model_name or settings.gemini_model
    max_tokens = None if str(effective_model).startswith("gemini-4-hydrogen") else 600
    try:
        if len(text_digest.strip()) >= 120:
            answer, usage = vp.ask_gemini(
                system,
                f"{prompt}\n\nExtracted page text:\n{text_digest}",
                _AI_SCHEMA,
                [],
                need=None,
                max_output_tokens=max_tokens,
                model=model_name,
            )
            source = "ai_text"
        elif image_path and Path(image_path).is_file():
            with Image.open(image_path) as img:
                thumb = img.convert("RGB")
                thumb.thumbnail((1568, 1568), Image.LANCZOS)
                import io
                buf = io.BytesIO()
                thumb.save(buf, format="PNG")
                answer, usage = vp.ask_gemini(
                    system,
                    prompt,
                    _AI_SCHEMA,
                    [buf.getvalue()],
                    need=None,
                    max_output_tokens=max_tokens,
                    model=model_name,
                )
            source = "ai_vision"
        else:
            return det
    except llm.AIError as exc:
        log.warning("Roofing AI page classification skipped on page %s: %s", page_number, exc)
        st, code = classify_ai_error(exc)
        if ai_state is not None:
            ai_state["gemini_error"] = {"status": st, "code": code, "message": str(exc), "provider": "gemini"}
            if any(k in str(exc).lower() for k in ("credit", "402", "400", "401", "403", "invalid_request", "key")):
                ai_state["gemini"] = False
        return det

    category = answer.get("detected_page_type")
    if category not in _CATEGORY_SET:
        return det
    conf = answer.get("confidence")
    conf_val = round(max(0.0, min(1.0, float(conf))), 3) if isinstance(conf, (int, float)) else 0.5
    # Uncertain AI pages or AI classifications never get silently marked verified.
    review_status = "needs_review" if conf_val < VERIFIED_THRESHOLD else "unverified"
    return {
        "detected_page_type": category,
        "classification_confidence": conf_val,
        "detection_source": source,
        "review_status": review_status,
        "extracted_title": str(answer.get("extracted_title") or extracted_title or "")[:255],
        "drawing_number": str(answer.get("drawing_number") or drawing_number or "")[:64],
        "evidence": {
            "reason": str(answer.get("reason") or "")[:300],
            "model": usage.get("model"),
            "fallback_from": det["detected_page_type"],
        },
    }
