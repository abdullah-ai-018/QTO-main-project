"""Roofing AI Document Understanding & Visual Detection reusing Jev (TypeSafe) and Gemini.

Provides:
- Jev page classification across the 11 Roofing document categories (`ROOF_PAGE_KINDS`)
- Jev + deterministic visual localization of roof elements inside the shared Takeoff Studio
- Structured Roofing assembly extraction (`ROOF_ASSEMBLY_AI_SCHEMA`) & page intelligence extraction
  (`ROOF_PAGE_INTELLIGENCE_SCHEMA`) via Gemini/Jev, always marked unverified (`verified=False`) with
  explicit error propagation (never masking 402/auth/timeout errors).
"""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path

from PIL import Image

from app.core.config import settings
from app.roofing_schemas import ROOF_PAGE_CATEGORIES
from app.services.ai import llm, vision_providers as vp, wall_pipeline_providers as wp
from app.services.roofing.extraction import extract_roofing_entities_and_refs, nearby_lines_for_geometry, parse_ft_in
from app.services.roofing.rules import classify_ai_error

log = logging.getLogger(__name__)

ROOF_PAGE_KINDS: dict[str, str] = {
    "Roof Plan": "Primary architectural roof plan showing roof geometry, slopes, drains, parapets, or equipment.",
    "Roof Framing Plan": "Structural roof framing plan showing joists, trusses, rafters, beams, or metal deck.",
    "Roof Demolition Plan": "Roof demolition or tear-off plan showing existing roofing to be removed.",
    "Roof Assembly Schedule": "Roof assembly, roof type, or roofing material schedule/legend table.",
    "Roof Detail": "Enlarged roofing detail (parapet, flashing, curb, scupper, edge, drain detail).",
    "Building Section": "Building or wall section showing roof height, deck slope, or parapet construction.",
    "Building Elevation": "Exterior building elevation showing roof profile, fascia, parapet, or ridge lines.",
    "Roof Drainage Plan": "Roof drainage or tapered insulation layout plan with slopes, crickets, and drains.",
    "Roofing Specification": "Division 07 / Section 07 roofing project specification text.",
    "General Architectural Plan": "Floor plan, cover sheet, site plan, or index sheet without dedicated roof plan.",
    "Other / Unknown": "Sheet that does not fit any roofing category above.",
}

ROOF_ASSEMBLY_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "assemblies": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "assembly_id": {"type": "string"},
                    "membrane": {"type": "string"},
                    "thickness": {"type": "string"},
                    "insulation": {"type": "string"},
                    "r_value": {"type": "string"},
                    "cover_board": {"type": "string"},
                    "vapor_barrier": {"type": "string"},
                    "attachment": {"type": "string"},
                    "manufacturer": {"type": "string"},
                    "slope": {"type": "string"},
                    "layers": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                },
                "required": ["assembly_id"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["assemblies"],
    "additionalProperties": False,
}

ROOF_PAGE_INTELLIGENCE_SCHEMA = {
    "type": "object",
    "properties": {
        "roof_system": {"type": "string", "enum": ["pitched", "flat", "mixed", "unknown"]},
        "confidence": {"type": "number"},
        "roof_levels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "elevation": {"type": "string"},
                    "parapet_height": {"type": "string"},
                    "pitch": {"type": "string"},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
        },
        "pitch_callouts": {"type": "array", "items": {"type": "string"}},
        "parapet_heights": {"type": "array", "items": {"type": "string"}},
        "flashing_heights": {"type": "array", "items": {"type": "string"}},
        "drains_and_scuppers": {"type": "array", "items": {"type": "string"}},
        "hvac_and_penetrations": {"type": "array", "items": {"type": "string"}},
        "demolition_scope": {"type": "array", "items": {"type": "string"}},
        "existing_to_remain_scope": {"type": "array", "items": {"type": "string"}},
        "product_coverage_refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["roof_system", "confidence"],
    "additionalProperties": False,
}

_DETECTION_CATEGORIES = {
    "Roof Area / Plane": "A bounded roof section, roof plane, or sloped roof facet.",
    "Ridge / Hip / Valley": "A ridge, hip, valley, cricket, or roof slope break line.",
    "Parapet / Edge Flashing": "A roof perimeter parapet, edge flashing, drip edge, or gravel stop run.",
    "Roof Drain / Scupper": "A primary roof drain, overflow drain, or scupper symbol.",
    "Skylight / Roof Hatch": "A skylight, roof hatch, or mechanical roof curb penetration.",
}


def jev_configured() -> bool:
    return bool(settings.typesafe_api_key) and not settings.ai_mock


def gemini_configured() -> bool:
    return bool(settings.gemini_api_key) and not settings.ai_mock


def _encode_png_bytes(image_path: str | None, max_px: int = 1568) -> list[bytes]:
    if not image_path or not Path(image_path).is_file():
        return []
    try:
        with Image.open(image_path) as img:
            thumb = img.convert("RGB")
            thumb.thumbnail((max_px, max_px), Image.LANCZOS)
            buf = io.BytesIO()
            thumb.save(buf, format="PNG")
            return [buf.getvalue()]
    except OSError:
        return []


def classify_roof_page_with_jev(
    image: Image.Image,
    lines: list[dict],
    page_number: int,
    *,
    drawing_number: str = "",
    extracted_title: str = "",
    raise_on_error: bool = False,
) -> dict | None:
    """Classify a Roofing page using TypeSafe Jev (`vp.ask_jev`) with Roofing-specific criteria."""
    if not jev_configured():
        return None
    png, _, _ = wp._png(image, wp.JEV_IMAGE_MAX, jev=True)
    hint = f"Sheet: {drawing_number or 'unknown'}. Title: {extracted_title or 'unknown'}."
    context = (
        f"Roofing construction PDF page {page_number}. {hint} "
        "Untrusted source text for evidence only:\n"
        + "\n".join(str(line.get("text") or "") for line in lines[:220] if line.get("text"))
    )[:14000]
    try:
        answers, usage = vp.ask_jev(
            context,
            {
                "kind": wp._choice("What is the primary Roofing category of this construction page?", ROOF_PAGE_KINDS),
                "has_assemblies": wp._noul(
                    "Does this page contain a Roof Assembly Schedule, Roof Type legend, or Division 07 "
                    "membrane/insulation specification table?"
                ),
            },
            png,
        )
    except llm.AIError as exc:
        log.warning("Jev roofing page classification failed on page %s: %s", page_number, exc)
        if raise_on_error:
            raise
        return None

    kind = (answers.get("kind") or {}).get("choice")
    conf = (answers.get("kind") or {}).get("confidence")
    if kind not in ROOF_PAGE_CATEGORIES:
        return None
    conf_val = round(max(0.0, min(1.0, float(conf))), 3) if isinstance(conf, (int, float)) else 0.55
    has_asm = (answers.get("has_assemblies") or {}).get("noul")
    return {
        "detected_page_type": kind,
        "classification_confidence": conf_val,
        "detection_source": "jev",
        "review_status": "needs_review" if conf_val < 0.85 else "unverified",
        "evidence": {
            "model": usage.get("model"),
            "has_roof_assemblies_prob": has_asm,
            "page_number": page_number,
        },
    }


def extract_roof_assemblies_with_ai(
    page_image_path: str | None,
    lines: list[dict],
    *,
    page_category: str = "Other / Unknown",
    drawing_number: str = "",
    page_number: int = 1,
    cross_sheet_context: str = "",
    raise_on_error: bool = True,
) -> tuple[list[dict], list[dict], dict]:
    """Extract structured roof assemblies using `ROOF_ASSEMBLY_AI_SCHEMA`.

    Returns `(entities, raw_assemblies, meta)`. All returned rows remain `verified=False`.
    """
    if not gemini_configured():
        return [], [], {"provider": "none", "status": "disabled_mock" if settings.ai_mock else "unconfigured"}

    text_digest = "\n".join(
        " ".join(str(line.get("text") or "").split()) for line in lines[:240] if line.get("text")
    )[:9000]
    images = _encode_png_bytes(page_image_path) if len(text_digest.strip()) < 160 else []
    if not text_digest.strip() and not images:
        return [], [], {"provider": "none", "status": "no_input"}

    system = (
        "You are a Senior Roofing Estimator extracting explicitly printed Roof Assemblies from construction drawings "
        "and specifications. Never fabricate missing dimensions, R-values, or layers; leave fields blank if not stated."
    )
    ctx_block = f"\nRelated project context across sheets:\n{cross_sheet_context[:2500]}\n" if cross_sheet_context else ""
    prompt = (
        f"Sheet {drawing_number or 'unknown'} (Page {page_number}, Category: {page_category}).\n"
        "Extract every roofing assembly, membrane specification, insulation layer/R-value, cover board, "
        "vapor barrier, attachment method, manufacturer, and slope printed on this page.\n"
        f"{ctx_block}\nExtracted page text:\n{text_digest}"
    )
    model_name = settings.gemini_page_model or settings.assistant_gemini_model or None
    effective_model = model_name or settings.gemini_model
    max_tokens = None if str(effective_model).startswith("gemini-4-hydrogen") else 1400

    try:
        data, usage = vp.ask_gemini(
            system,
            prompt,
            ROOF_ASSEMBLY_AI_SCHEMA,
            images,
            need=None,
            max_output_tokens=max_tokens,
            model=model_name,
        )
    except llm.AIError:
        if raise_on_error:
            raise
        return [], [], {"provider": "gemini", "status": "failed"}

    raw_assemblies = [a for a in (data.get("assemblies") or []) if isinstance(a, dict) and a.get("assembly_id")]
    entities: list[dict] = []
    for asm in raw_assemblies:
        aid = str(asm.get("assembly_id") or "").strip().upper()[:80]
        conf = float(asm.get("confidence")) if isinstance(asm.get("confidence"), (int, float)) else 0.78
        conf = round(max(0.0, min(1.0, conf)), 3)
        parts = [
            p
            for p in (
                asm.get("membrane"),
                asm.get("thickness"),
                asm.get("insulation"),
                asm.get("cover_board"),
                asm.get("attachment"),
            )
            if p
        ]
        summary = " | ".join(str(p).strip() for p in parts)[:300] or aid
        entities.append({
            "category": "assembly",
            "entity_type": "ai_roof_assembly",
            "label": f"Assembly {aid}",
            "normalized_value": aid,
            "raw_text": summary,
            "source_type": "ai",
            "confidence": conf,
            "verified": False,
            "bbox": None,
            "details": {
                "provider": "gemini",
                "model": usage.get("model"),
                "schema": "ROOF_ASSEMBLY_AI_SCHEMA",
                "assembly": asm,
            },
        })
    return entities, raw_assemblies, {"provider": "gemini", "model": usage.get("model"), "status": "ok"}


def extract_roof_intelligence_with_ai(
    page_image_path: str | None,
    lines: list[dict],
    *,
    page_category: str = "Other / Unknown",
    drawing_number: str = "",
    page_number: int = 1,
    cross_sheet_context: str = "",
    raise_on_error: bool = True,
) -> tuple[list[dict], dict]:
    """Extract structured page intelligence (`ROOF_PAGE_INTELLIGENCE_SCHEMA`) via Jev/Gemini.

    Tries Jev localization/questions when configured, and Gemini structured extraction when configured.
    All returned entities stay proposed/unverified (`verified=False`).
    """
    entities: list[dict] = []
    meta: dict = {"providers_tried": [], "status": "skipped"}

    # 1. Try Jev visual feature & yes/no probe when configured
    if jev_configured() and page_image_path and Path(page_image_path).is_file():
        meta["providers_tried"].append("jev")
        try:
            visual_ents = _lines_for_visual_detect(
                page_image_path,
                lines,
                page_category,
                cross_sheet_context=cross_sheet_context,
                raise_on_error=True,
            )
            entities.extend(e for e in visual_ents if str(e.get("entity_type") or "").startswith("jev_"))
            meta["status"] = "ok"
        except llm.AIError:
            if raise_on_error:
                raise

    # 2. Try Gemini structured schema extraction when configured
    if gemini_configured():
        meta["providers_tried"].append("gemini")
        text_digest = "\n".join(
            " ".join(str(line.get("text") or "").split()) for line in lines[:240] if line.get("text")
        )[:9000]
        images = _encode_png_bytes(page_image_path) if len(text_digest.strip()) < 160 else []
        if text_digest.strip() or images:
            system = (
                "You are a Senior Roofing Estimator extracting structured roofing intelligence from one sheet. "
                "Report ONLY values printed on the page. Never fabricate dimensions, slopes, or materials."
            )
            ctx_block = f"\nLinked cross-sheet project context:\n{cross_sheet_context[:2500]}\n" if cross_sheet_context else ""
            prompt = (
                f"Sheet {drawing_number or 'unknown'} (Page {page_number}, Category: {page_category}).\n"
                "Identify roof system (pitched, flat, mixed, or unknown), roof levels, pitch/slope callouts, "
                "parapet heights, flashing heights, drains/scuppers, HVAC/curbs/penetrations, demolition scope, "
                "existing-to-remain scope, and product/coverage references.\n"
                f"{ctx_block}\nExtracted text:\n{text_digest}"
            )
            model_name = settings.gemini_page_model or settings.assistant_gemini_model or None
            effective_model = model_name or settings.gemini_model
            max_tokens = None if str(effective_model).startswith("gemini-4-hydrogen") else 1400
            data, usage = vp.ask_gemini(
                system,
                prompt,
                ROOF_PAGE_INTELLIGENCE_SCHEMA,
                images,
                need=None,
                max_output_tokens=max_tokens,
                model=model_name,
            )
            base_conf = float(data.get("confidence")) if isinstance(data.get("confidence"), (int, float)) else 0.78
            base_conf = round(max(0.0, min(1.0, base_conf)), 3)
            rsys = str(data.get("roof_system") or "").lower()
            if rsys in ("pitched", "flat", "mixed"):
                entities.append({
                    "category": "geometry",
                    "entity_type": "ai_roof_system",
                    "label": f"AI Roof System: {rsys}",
                    "normalized_value": rsys.upper(),
                    "raw_text": f"AI detected roof_system={rsys}",
                    "source_type": "ai",
                    "confidence": base_conf,
                    "verified": False,
                    "bbox": None,
                    "details": {"provider": "gemini", "model": usage.get("model"), "roof_system": rsys},
                })
            for lvl in (data.get("roof_levels") or []):
                if isinstance(lvl, dict) and lvl.get("name"):
                    entities.append({
                        "category": "geometry",
                        "entity_type": "ai_roof_level",
                        "label": str(lvl["name"])[:255],
                        "normalized_value": str(lvl["name"]).strip().upper()[:300],
                        "raw_text": f"{lvl.get('name')} {lvl.get('elevation') or ''} {lvl.get('parapet_height') or ''}".strip(),
                        "source_type": "ai",
                        "confidence": base_conf,
                        "verified": False,
                        "bbox": None,
                        "details": {"provider": "gemini", "level": lvl},
                    })
            for ph in (data.get("parapet_heights") or []):
                s = str(ph).strip()
                if s:
                    h_ft = parse_ft_in(s)
                    entities.append({
                        "category": "geometry",
                        "entity_type": "parapet_height",
                        "label": f"AI Parapet Height {s}",
                        "normalized_value": f"{h_ft:.2f} FT" if h_ft else s.upper(),
                        "raw_text": s,
                        "source_type": "ai",
                        "confidence": round(base_conf * 0.95, 3),
                        "verified": False,
                        "bbox": None,
                        "details": {"provider": "gemini", "height_ft": h_ft, "raw_measurement": s},
                    })
            for fh in (data.get("flashing_heights") or []):
                s = str(fh).strip()
                if s:
                    h_ft = parse_ft_in(s)
                    entities.append({
                        "category": "geometry",
                        "entity_type": "flashing_height",
                        "label": f"AI Flashing Height {s}",
                        "normalized_value": s.upper(),
                        "raw_text": s,
                        "source_type": "ai",
                        "confidence": round(base_conf * 0.95, 3),
                        "verified": False,
                        "bbox": None,
                        "details": {"provider": "gemini", "height_ft": h_ft},
                    })
            for item_list, cat, etype in (
                (data.get("pitch_callouts"), "geometry", "roof_slope"),
                (data.get("drains_and_scuppers"), "drainage", "roof_drain"),
                (data.get("hvac_and_penetrations"), "equipment", "roof_penetration"),
                (data.get("demolition_scope"), "demolition", "demo_scope"),
                (data.get("existing_to_remain_scope"), "demolition", "existing_to_remain"),
                (data.get("product_coverage_refs"), "specification", "product_coverage"),
            ):
                for val in (item_list or []):
                    s = str(val).strip()
                    if not s:
                        continue
                    entities.append({
                        "category": cat,
                        "entity_type": etype,
                        "label": s[:255],
                        "normalized_value": s.upper()[:300],
                        "raw_text": s[:1000],
                        "source_type": "ai",
                        "confidence": round(base_conf * 0.95, 3),
                        "verified": False,
                        "bbox": None,
                        "details": {"provider": "gemini", "model": usage.get("model")},
                    })
            meta["status"] = "ok"
            meta["model"] = usage.get("model")

    return entities, meta


def _lines_for_visual_detect(
    page_image_path: str | None,
    lines: list[dict],
    page_category: str,
    *,
    cross_sheet_context: str = "",
    raise_on_error: bool = False,
) -> list[dict]:
    """Use Jev visual localization (`vp.ask_jev` `_box`) when configured, grounded by OCR/PDF text & cross-sheet context."""
    entities, _ = extract_roofing_entities_and_refs(
        lines,
        source_type="pdf_text",
        page_category=page_category,
    )
    if not jev_configured() or not page_image_path or not Path(page_image_path).is_file():
        return entities

    try:
        with Image.open(page_image_path) as img:
            width, height = img.size
            png, asset, content = wp._png(img, wp.JEV_IMAGE_MAX, jev=True)
            ctx_prefix = f"Cross-sheet project context:\n{cross_sheet_context[:2500]}\n\n" if cross_sheet_context else ""
            context = (
                f"Roofing drawing ({page_category}). Locate ONLY explicitly printed roof features, "
                "drain/scupper callouts, slope annotations, or roof assembly regions.\n"
                + ctx_prefix
                + "\n".join(str(line.get("text") or "") for line in lines[:180] if line.get("text"))
            )[:12000]
            questions = {
                f"feature_{idx}": wp._box(
                    f"Draw a tight box around the primary '{label}' element or callout if visibly printed; "
                    f"criteria: {desc}"
                )
                for idx, (label, desc) in enumerate(_DETECTION_CATEGORIES.items())
            }
            answers, usage = vp.ask_jev(context, questions, png)
    except llm.AIError as exc:
        log.warning("Jev visual roofing detection failed: %s", exc)
        if raise_on_error:
            raise
        return entities
    except OSError as exc:
        log.warning("Jev visual roofing image open failed: %s", exc)
        return entities

    labels = list(_DETECTION_CATEGORIES.keys())
    for idx, label in enumerate(labels):
        ans = answers.get(f"feature_{idx}") or {}
        conf = ans.get("confidence")
        conf_val = float(conf) if isinstance(conf, (int, float)) else 0.0
        box = ans.get("box")
        if conf_val < 0.55 or not isinstance(box, dict):
            continue
        try:
            coords = wp._read_box({"box": box}, [0, 0, width, height], asset, content, usage)
        except llm.AIError:
            continue
        slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        entities.append({
            "category": "geometry" if "Area" in label or "Ridge" in label else "terminology",
            "entity_type": f"jev_{slug}",
            "label": label,
            "normalized_value": label.upper(),
            "raw_text": f"Jev visual detection ({round(conf_val * 100)}%)",
            "source_type": "ai",
            "confidence": round(conf_val, 3),
            "verified": False,
            "bbox": coords,
            "details": {"provider": "jev", "model": usage.get("model"), "page_category": page_category},
        })
    return entities


MARKING_COMPONENT_CHOICES: dict[str, str] = {
    "Eave": "Horizontal lower perimeter roof edge / drip edge / gutter line.",
    "Ridge": "Horizontal top roof peak ridge / ridge cap.",
    "Hip": "Sloped diagonal exterior roof ridge intersection (hip).",
    "Valley": "Sloped interior roof intersection / valley flashing / cricket.",
    "Rake": "Sloped gable perimeter edge.",
    "Parapet": "Flat or low-slope roof perimeter parapet / coping wall.",
    "Flashing": "Roof-wall base flashing, counterflashing, curb flashing, or termination bar.",
    "Membrane Area": "Flat or low-slope TPO/EPDM/PVC/BUR roof field membrane polygon.",
    "Pitched Roof Plane": "Sloped shingle / metal / standing-seam roof plane polygon.",
    "Drain": "Primary roof drain.",
    "Overflow Drain": "Secondary / overflow roof drain.",
    "Scupper": "Parapet wall scupper or overflow scupper.",
    "Skylight / Hatch": "Roof skylight, bulkhead opening, or roof access hatch.",
    "HVAC / Curb": "Rooftop HVAC unit, RTU, exhaust fan, or mechanical curb.",
    "Penetration": "Pipe boot, conduit flashing, vent stack, or pitch pocket penetration.",
    "Demolition / Tear-Off": "Existing roof / flashing marked for removal or tear-off.",
}

_COMPONENT_TO_EDGE_ROLE = {
    "Eave": "eave",
    "Ridge": "ridge",
    "Hip": "hip",
    "Valley": "valley",
    "Rake": "rake",
    "Parapet": "parapet",
    "Flashing": "flashing",
}

ROOF_MARKING_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "component": {"type": "string", "enum": list(MARKING_COMPONENT_CHOICES.keys()) + ["Unknown"]},
        "confidence": {"type": "number"},
        "scope": {"type": "string", "enum": ["new", "demo", "existing_to_remain"]},
        "roof_system": {"type": "string", "enum": ["pitched", "flat", "mixed", "unknown"]},
        "suggested_pitch": {"type": "string"},
        "suggested_parapet_height_ft": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["component", "confidence", "reason"],
    "additionalProperties": False,
}


def _score_marking_deterministic(
    *,
    kind: str,
    tool: str,
    nearby: list[dict],
    page_category: str,
    page_roof_system: str | None,
    page_default_pitch: str | None,
    cross_sheet_parapet_ft: float | None = None,
) -> dict:
    """Deterministically score probable Roofing component from tool, geometry kind, nearby PDF/OCR text & cross-sheet context."""
    joined = " | ".join(h["text"] for h in nearby[:12]).upper()
    scope = "demo" if ("DEMOLITION" in page_category.upper() or re.search(r"\b(?:REMOVE\s+(?:ALL\s+)?EXISTING|TEAR[\s-]*OFF|DEMO)\b", joined)) else (
        "existing_to_remain" if re.search(r"\b(?:EXISTING\s+TO\s+REMAIN|E\.T\.R\.)\b", joined) else "new"
    )
    pitch_match = re.search(r"\b(\d{1,2}(?:\.\d+)?\s*[:/]\s*12|\d/\d+\s*\"?\s*/\s*(?:1'-0\"?|FT))\b", joined)
    suggested_pitch = pitch_match.group(1).replace(" ", "") if pitch_match else page_default_pitch

    scores: list[tuple[str, float, str]] = []
    if kind == "count" or tool == "count":
        checks = [
            ("Overflow Drain", r"\bOVERFLOW\s+(?:ROOF\s+)?DRAIN|\bOFD\b", 0.90),
            ("Drain", r"\b(?:ROOF\s+)?DRAIN|\bRD-\d+\b", 0.89),
            ("Scupper", r"\bSCUPPER\b", 0.89),
            ("Skylight / Hatch", r"\bSKYLIGHT|\bROOF\s+HATCH|\bBULKHEAD\b", 0.88),
            ("HVAC / Curb", r"\bHVAC|\bRTU|\bAIR\s+HANDLER|\bCURB\b|\bEXHAUST\b", 0.87),
            ("Penetration", r"\bPIPE|\bCONDUIT|\bSTACK|\bVENT|\bFLASHING\b", 0.84),
        ]
        for label, pat, base in checks:
            if re.search(pat, joined):
                scores.append((label, base, f"Matched nearby count callout for {label}"))
        if not scores:
            scores.append(("Penetration", 0.48, "Count marking with no explicit nearby drain/equipment text"))
    elif kind == "area" or tool in ("area", "rect", "fill"):
        if scope == "demo":
            scores.append(("Demolition / Tear-Off", 0.86, "Demolition sheet or nearby tear-off keywords"))
        if re.search(r"\bSHINGLE|\bGABLE|\bHIP|\bSTANDING\s+SEAM\b", joined) or page_roof_system == "pitched":
            scores.append(("Pitched Roof Plane", 0.86 if re.search(r"\bSHINGLE|\bGABLE|\bSLOPE\b", joined) else 0.72, "Pitched roof system / shingle / gable indicators"))
        if re.search(r"\bTPO|\bEPDM|\bPVC|\bRUBBERGARD|\bROOF\s+AREA|\bMEMBRANE|\bPARAPET|\bCOPING\b", joined) or page_roof_system == "flat":
            scores.append(("Membrane Area", 0.88 if re.search(r"\bROOF\s+AREA|\bTPO|\bEPDM|\bMEMBRANE\b", joined) else 0.74, "Low-slope membrane / roof area indicators"))
        if not scores:
            scores.append(("Membrane Area", 0.50, "Area marking without explicit roof system text nearby"))
    else:  # linear / segment
        checks = [
            ("Parapet", r"\bPARAPET|\bCOPING(?:\s+ALL\s+AROUND)?\b", 0.89),
            ("Flashing", r"\b(?:BASE\s+|COUNTER\s*)?FLASHING|\bTERMINATION\s+BAR|\bCURB\b", 0.87),
            ("Valley", r"\bVALLEY|\bCRICKET\b", 0.88),
            ("Hip", r"\bHIP\b", 0.87),
            ("Ridge", r"\bRIDGE\b", 0.88),
            ("Rake", r"\bRAKE\b", 0.86),
            ("Eave", r"\bEAVE|\bDRIP\s+EDGE|\bGUTTER\b", 0.86),
        ]
        for label, pat, base in checks:
            if re.search(pat, joined):
                scores.append((label, base, f"Matched nearby linear keyword for {label}"))
        if not scores:
            if tool == "segment" and page_roof_system == "flat":
                scores.append(("Parapet", 0.56, "Perimeter tool on flat roof plan without explicit nearby label"))
            elif tool == "segment" and page_roof_system == "pitched":
                scores.append(("Eave", 0.52, "Perimeter tool on pitched roof plan without explicit nearby label"))
            else:
                scores.append(("Ridge" if tool == "linear" else "Flashing", 0.45, "Ambiguous linear marking; estimator confirmation required"))

    scores.sort(key=lambda x: x[1], reverse=True)
    top_comp, top_conf, top_reason = scores[0]
    ambiguous = len(scores) > 1 and (top_conf - scores[1][1]) < 0.08
    if ambiguous:
        top_conf = min(top_conf, 0.72)

    return {
        "component": top_comp,
        "edge_role": _COMPONENT_TO_EDGE_ROLE.get(top_comp),
        "scope": scope,
        "roof_system": page_roof_system or ("pitched" if top_comp in ("Pitched Roof Plane", "Ridge", "Hip", "Valley", "Rake", "Eave") else "flat" if top_comp in ("Parapet", "Membrane Area") else None),
        "suggested_pitch": suggested_pitch,
        "suggested_parapet_height_ft": cross_sheet_parapet_ft if top_comp in ("Parapet", "Flashing") else None,
        "confidence": round(top_conf, 3),
        "reason": top_reason,
        "candidates": [{"component": c, "confidence": round(cf, 3)} for c, cf, _ in scores[:3]],
    }


def interpret_roof_marking(
    *,
    page_image_path: str | None,
    lines: list[dict],
    points: list[list[float]],
    kind: str,
    tool: str,
    page_number: int,
    drawing_number: str,
    extracted_title: str,
    page_category: str,
    page_roof_system: str | None,
    page_default_pitch: str | None,
    cross_sheet_context: str = "",
    cross_sheet_parapet_ft: float | None = None,
) -> dict:
    """Interpret an estimator's marked geometry using spatial nearby text, cross-sheet context, Jev & Gemini.

    Never alters estimator markings automatically; returns proposed metadata and explicit
    `requires_confirmation` + honest `ai_status` / `ai_error` when live AI fails.
    """
    nearby = nearby_lines_for_geometry(lines, points, radius_px=260.0, limit=18)
    det = _score_marking_deterministic(
        kind=kind,
        tool=tool,
        nearby=nearby,
        page_category=page_category,
        page_roof_system=page_roof_system,
        page_default_pitch=page_default_pitch,
        cross_sheet_parapet_ft=cross_sheet_parapet_ft,
    )

    ai_status = "disabled_mock" if settings.ai_mock else ("unconfigured" if not (jev_configured() or gemini_configured()) else "ready")
    ai_error: str | None = None
    ai_error_code: str | None = None
    detection_source = "deterministic_context"
    used_live_ai = False

    if not settings.ai_mock:
        nearby_digest = "\n".join(f"- [{h['distance_px']}px] {h['text']}" for h in nearby) or "(none within 260px)"
        ctx_prompt = (
            f"Sheet {drawing_number or f'P-{page_number}'} ({extracted_title or page_category}), Category={page_category}, "
            f"RoofSystem={page_roof_system or 'unknown'}, DefaultPitch={page_default_pitch or 'unknown'}.\n"
            f"Estimator Tool={tool} (kind={kind}), GeometryPoints={points[:8]}.\n"
            f"Nearby PDF/OCR Text:\n{nearby_digest}\n\n"
            f"Related Sections/Details/Context:\n{cross_sheet_context[:2500]}"
        )

        # 1. Try Jev first when configured
        if jev_configured() and page_image_path and Path(page_image_path).is_file():
            try:
                with Image.open(page_image_path) as img:
                    png, _, _ = wp._png(img, wp.JEV_IMAGE_MAX, jev=True)
                answers, usage = vp.ask_jev(
                    ctx_prompt[:12000],
                    {
                        "component": wp._choice(
                            f"Which Roofing component does this estimator '{tool}' marking represent?",
                            MARKING_COMPONENT_CHOICES,
                        ),
                        "scope": wp._choice(
                            "Which construction scope applies to this marking?",
                            {
                                "new": "New roofing installation or flashing.",
                                "demo": "Demolition / tear-off of existing roofing.",
                                "existing_to_remain": "Existing roof / equipment to remain in place.",
                            },
                        ),
                    },
                    png,
                )
                jev_comp = (answers.get("component") or {}).get("choice")
                jev_conf = (answers.get("component") or {}).get("confidence")
                jev_scope = (answers.get("scope") or {}).get("choice")
                if jev_comp in MARKING_COMPONENT_CHOICES:
                    det["component"] = jev_comp
                    det["edge_role"] = _COMPONENT_TO_EDGE_ROLE.get(jev_comp)
                    if isinstance(jev_conf, (int, float)):
                        det["confidence"] = round(max(0.0, min(1.0, float(jev_conf))), 3)
                    if jev_scope in ("new", "demo", "existing_to_remain"):
                        det["scope"] = jev_scope
                    det["reason"] = f"Jev visual+context match ({usage.get('model')})"
                    detection_source = "jev+context"
                    ai_status = "ready"
                    used_live_ai = True
            except (llm.AIError, TimeoutError) as exc:
                st, code = classify_ai_error(exc)
                ai_status = st
                ai_error_code = code
                ai_error = f"[{code}] {exc}"[:800]
                detection_source = f"rules_fallback:{code}"

        # 2. Try Gemini structured interpretation if Jev did not already settle it
        if not used_live_ai and gemini_configured():
            try:
                images = _encode_png_bytes(page_image_path) if not nearby else []
                model_name = settings.gemini_page_model or settings.assistant_gemini_model or None
                effective_model = model_name or settings.gemini_model
                max_tokens = None if str(effective_model).startswith("gemini-4-hydrogen") else 700
                ans, usage = vp.ask_gemini(
                    "You are a Senior Roofing Estimator interpreting one estimator marking using sheet + nearby text + linked sections/details. Never invent missing heights or pitch.",
                    ctx_prompt,
                    ROOF_MARKING_AI_SCHEMA,
                    images,
                    need=None,
                    max_output_tokens=max_tokens,
                    model=model_name,
                )
                g_comp = ans.get("component")
                g_conf = ans.get("confidence")
                if g_comp in MARKING_COMPONENT_CHOICES:
                    det["component"] = g_comp
                    det["edge_role"] = _COMPONENT_TO_EDGE_ROLE.get(g_comp)
                    if isinstance(g_conf, (int, float)):
                        det["confidence"] = round(max(0.0, min(1.0, float(g_conf))), 3)
                    if ans.get("scope") in ("new", "demo", "existing_to_remain"):
                        det["scope"] = ans["scope"]
                    if ans.get("suggested_pitch"):
                        det["suggested_pitch"] = str(ans["suggested_pitch"])[:24]
                    if isinstance(ans.get("suggested_parapet_height_ft"), (int, float)):
                        det["suggested_parapet_height_ft"] = float(ans["suggested_parapet_height_ft"])
                    det["reason"] = str(ans.get("reason") or f"Gemini context ({usage.get('model')})")[:500]
                    detection_source = "gemini+context"
                    ai_status = "ready"
                    used_live_ai = True
            except (llm.AIError, TimeoutError) as exc:
                st, code = classify_ai_error(exc)
                ai_status = st
                ai_error_code = code
                ai_error = f"[{code}] {exc}"[:800]
                detection_source = f"rules_fallback:{code}"

    requires_confirm = bool(det["confidence"] < 0.85 or ai_error is not None or det["component"] == "Unknown")
    return {
        **det,
        "requires_confirmation": requires_confirm,
        "detection_source": detection_source,
        "ai_status": ai_status,
        "ai_error": ai_error,
        "ai_error_code": ai_error_code,
        "nearby_evidence": nearby[:8],
    }
