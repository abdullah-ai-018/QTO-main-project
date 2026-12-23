"""Roofing document extraction, cross-sheet linking, revision precedence, and AI intelligence.

Combines deterministic PDF/OCR extraction (preserving source page, bounding boxes, and confidence),
TypeSafe Jev visual classification/localization, Gemini structured schema extraction
(`ROOF_ASSEMBLY_AI_SCHEMA`, `ROOF_PAGE_INTELLIGENCE_SCHEMA`, `ROOF_MARKING_AI_SCHEMA`), and
revision precedence over shared `sheets` / `plan_files` without duplicating PDF rendering or importing
other trades' internal modules.
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unicodedata import normalize

from PIL import Image
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import PlanFile, Project, Sheet
from app.services.ai import llm, vision_providers as vp
from app.services.documents.search import sheet_lines
from app.trades.roofing.models import (
    RoofingExtractedEntity,
    RoofingReviewIssue,
    RoofingSheetMeta,
    RoofingSheetReference,
)
from app.trades.roofing.prompts import (
    COMPONENT_TO_CONDITION_TYPE,
    COMPONENT_TO_EDGE_ROLE,
    DETECTION_CATEGORIES,
    MARKING_COMPONENT_CHOICES,
    ROOF_ASSEMBLY_AI_SCHEMA,
    ROOF_MARKING_AI_SCHEMA,
    ROOF_PAGE_CATEGORIES,
    ROOF_PAGE_INTELLIGENCE_SCHEMA,
    ROOF_PAGE_KINDS,
    jev_box,
    jev_choice,
    jev_noul,
)
from app.trades.roofing.questions import sync_open_questions
from app.trades.roofing.rules import classify_ai_error, record_audit_event

log = logging.getLogger(__name__)
JEV_IMAGE_MAX = 1568

TERMINOLOGY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("TPO", re.compile(r"\bTPO\b|thermoplastic\s+polyolefin", re.I)),
    ("EPDM", re.compile(r"\bEPDM\b|ethylene\s+propylene\s+diene|RUBBERGARD", re.I)),
    ("PVC", re.compile(r"\bPVC\b|polyvinyl\s+chloride", re.I)),
    ("Asphalt shingles", re.compile(r"\basphalt\s+shingles?\b|\barchitectural\s+shingles?\b|\b3-tab\s+shingles?\b", re.I)),
    ("Modified bitumen", re.compile(r"\bmod(?:ified)?\s+bit(?:umen)?\b|\bSBS\b|\bAPP\s+membrane\b", re.I)),
    ("Built-up roofing", re.compile(r"\bbuilt[\s-]+up\s+roof(?:ing)?\b|\bBUR\b", re.I)),
    ("Metal standing seam", re.compile(r"\bstanding\s+seam\b|\bmetal\s+roof(?:ing)?\s+panel\b", re.I)),
    ("Insulation", re.compile(r"\binsulation\b|\bpolyiso(?:cyanurate)?\b|\btapered\s+iso\b|\bXPS\b|\bEPS\b", re.I)),
    ("Cover board", re.compile(r"\bcover\s+board\b|\bcoverboard\b|\bdensdeck\b|\bsecurock\b", re.I)),
    ("Vapor barrier", re.compile(r"\bvapor\s+(?:barrier|retarder)\b", re.I)),
    ("Underlayment", re.compile(r"\bunderlayment\b|\bice\s*(?:&|and)\s*water\s+shield\b", re.I)),
    ("Flashing", re.compile(r"\b(?:counter[\s-]?)?flashings?\b|\bbase\s+flashing\b|\bmetal\s+flashing\b|\bformflash\b", re.I)),
    ("Parapet", re.compile(r"\bparapet(?:\s+wall|\s+cap)?\b", re.I)),
    ("Coping", re.compile(r"\b(?:metal\s+)?coping\b", re.I)),
    ("Ridge", re.compile(r"\bridge(?:\s+vent|\s+cap|\s+line)?\b", re.I)),
    ("Hip", re.compile(r"\bhip(?:\s+ridge|\s+line|\s+rafter)?\b", re.I)),
    ("Valley", re.compile(r"\bvalley(?:\s+flashing|\s+line)?\b", re.I)),
    ("Eave", re.compile(r"\beaves?\b|\beave\s+edge\b", re.I)),
    ("Rake", re.compile(r"\brake(?:\s+edge|\s+trim)?\b", re.I)),
    ("Scupper", re.compile(r"\bscuppers?\b|\boverflow\s+scupper\b", re.I)),
    ("Roof drain", re.compile(r"\broof\s+drains?\b|\bprimary\s+drain\b|\boverflow\s+(?:roof\s+)?drain\b|\bRD-\d+\b", re.I)),
    ("Skylight", re.compile(r"\bskylights?\b|\broof\s+hatch\b", re.I)),
    ("Wood nailer", re.compile(r"\bwood\s+(?:nailer|blocking)\b", re.I)),
    ("Roof deck", re.compile(r"\b(?:type[\s-]?[a-z]\s+)?(?:steel\s+|metal\s+|wood\s+)?roof\s+deck\b", re.I)),
    ("Pipe boot", re.compile(r"\bpipe\s+boots?\b|\bpitch\s+pocket\b|\broofing\s+cement\b", re.I)),
]

_SLOPE_RE = re.compile(
    r"\bSLOPE\s*[:=]?\s*(?:\d+(?:-\d+)?/\d+\s*[\"”]?\s*(?:/|PER)\s*(?:FT|FOOT|1'-0\"?)|\d+(?:\.\d+)?%|\d+\s*[:/]\s*12)",
    re.I,
)
_BARE_SLOPE_RE = re.compile(r"^\s*(?:SLOPE(?:\s+TO\s+DRAIN)?|CRICKET\s+SLOPE)\s*$", re.I)
_RISE_RUN_RE = re.compile(
    r"(?<!\d/)\b(\d{1,2}(?:\.\d+)?)\s*(?:[:/])\s*12\b(?!\s*/\s*\d{2,4})|\b(\d/\d{1,2})\s*[\"”]?\s*(?:/|PER)\s*(?:1'-0\"?|FT|FOOT)\b",
    re.I,
)
_DIM_RE = re.compile(r"\b(\d{1,3})'\s*-?\s*(\d{1,2})(?:\s+(\d/\d))?\"|\b(\d{1,3}(?:\.\d+)?)\s*(?:FT|FEET)\b", re.I)
_ROOF_LEVEL_RE = re.compile(
    r"\b(?:HIGH\s*ROOF|LOW\s*ROOF|MAIN\s*ROOF|UPPER\s*ROOF|LOWER\s*ROOF|PENTHOUSE\s*ROOF|BULKHEAD(?:\s*ROOF)?|ROOF\s+OF\s+\d+(?:ST|ND|RD|TH)?|ROOF\s+DECK|T\.?O\.?\s*(?:ROOF|PARAPET))\b",
    re.I,
)
_DATUM_LABEL_RE = re.compile(r"^(?:ROOF|PARAPET|BULKHEAD|HIGH\s+ROOF|LOW\s+ROOF|MAIN\s+ROOF|T\.?O\.?\s*PARAPET)$", re.I)
_ELEVATION_RE = re.compile(r"\b(?:EL\.?|ELEV\.?)\s*[=:]?\s*([+-]?\s*\d{1,4}(?:\.\d+)?)'?(?:-\d{1,2}\")?", re.I)
_PARAPET_INLINE_RE = re.compile(
    r"\bPARAPE[TI](?:\s+WALL)?\s*(?:HT\.?|HEIGHT|HEYGHT|HEIGTH|=|:)?\s*(\d{1,2}'\s*-?\s*\d{1,2}\"?|\d{1,2}(?:\.\d+)?\s*(?:'|FT|\"|IN\.?))\b|"
    r"\b(\d{1,2}'\s*-?\s*\d{1,2}\"?|\d{1,2}\s*\")\s*(?:HIGH\s+|HEIGHT\s+|HEYGHT\s+|HEIGTH\s+)?PARAPE[TI]\b|"
    r"\b(\d{1,2})\s*(?:HIGH|HEIGHT|HEYGHT|HEIGTH)\s*PARAPE[TI]\b",
    re.I,
)
_FLASHING_HT_RE = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?)\s*(?:\"|IN\.?)\s*(?:MIN(?:IMUM)?\.?\s+)?(?:BASE\s+|COUNTER\s*|QUICKSEAM\s+|CURB\s+)?FLASHING\b|"
    r"\bFLASHING\s*(?:HT\.?|HEIGHT|=|:)\s*(\d{1,2}'\s*-?\s*\d{1,2}\"?|\d{1,2}(?:\.\d+)?\s*(?:\"|IN\.?))\b|"
    r"\b(\d{1,2}\")\s*(?:\(\d+\s*mm\)\s*)?QUICKSEAM\s+(?:FORMFLASH|FLASHING)\b",
    re.I,
)
_OVERHANG_RE = re.compile(r"\b(?:OVERHANG|EAVE\s+PROJECTION|SOFFIT\s+WIDTH)\b", re.I)
_BOUNDARY_RE = re.compile(r"\b(?:ROOF\s+EDGE|ROOF\s+PERIMETER|PARAPET\s+WALL|ROOF\s+BOUNDARY|DRIP\s+EDGE|COPING\s+ALL\s+AROUND)\b", re.I)
_PITCHED_SYSTEM_SIGNALS = re.compile(
    r"\b(?:ASPHALT\s+SHINGLES?|ARCHITECTURAL\s+SHINGLES?|STANDING\s+SEAM|RIDGE\s+VENT|GABLE|HIP\s+RAFTER|RAKE\s+EDGE|ICE\s*(?:&|AND)\s*WATER\s+SHIELD|PITCH\s*[=:]?\s*(?:[3-9]|1[0-2])\s*[:/]\s*12)\b",
    re.I,
)
_FLAT_SYSTEM_SIGNALS = re.compile(
    r"\b(?:TPO|EPDM|PVC|MODIFIED\s+BITUMEN|BUILT[\s-]+UP\s+ROOF|BUR|LOW[\s-]+SLOPE|PARAPET|SCUPPER|ROOF\s+DRAIN|OVERFLOW\s+DRAIN|TAPERED\s+(?:POLY)?ISO|RUBBERGARD|1/4\"\s*(?:/|PER)\s*1'-0\"?)\b",
    re.I,
)
_OVERFLOW_DRAIN_RE = re.compile(r"\b(?:OVERFLOW\s+(?:ROOF\s+)?DRAIN|SECONDARY\s+DRAIN|OFD[-\s]?\d*)\b", re.I)
_ROOF_DRAIN_RE = re.compile(r"\b(?:PRIMARY\s+)?ROOF\s+DRAIN\b|\bRD[-\s]?\d+\b", re.I)
_SCUPPER_RE = re.compile(r"\b(?:OVERFLOW\s+)?SCUPPER\b", re.I)
_HVAC_EQUIP_RE = re.compile(
    r"\b(?:HVAC|RTU[-\s]?\d*|ROOF\s*TOP\s*UNIT|EXHAUST\s+FAN|MAKE[-\s]?UP\s+AIR|MAU[-\s]?\d*|ROOF\s+HATCH|SKYLIGHT|DUNNAGE|CURB(?!\s*LEVEL))\b",
    re.I,
)
_PENETRATION_RE = re.compile(r"\b(?:PIPE\s+BOOT|PITCH\s+POCKET|VENT\s+STACK|ROOF\s+PENETRATION|CONDUIT\s+FLASHING)\b", re.I)
_DEMO_SCOPE_RE = re.compile(
    r"\b(?:REMOVE\s+EXISTING\s+ROOF|TEAR[\s-]*OFF|ROOF\s+DEMOLITION|DEMO\s+EXISTING\s+MEMBRANE|STRIP\s+TO\s+DECK)\b",
    re.I,
)
_ETR_SCOPE_RE = re.compile(r"\b(?:EXISTING\s+TO\s+REMAIN|E\.T\.R\.|REMAIN\s+IN\s+PLACE|PROTECT\s+EXISTING\s+ROOF)\b", re.I)

_ASSEMBLY_ID_RE = re.compile(
    r"\b(?:RA-\d+[A-Z]?|ROOF\s+(?:ASSEMBLY|TYPE)\s*[-#:]?\s*[A-Z0-9-]+|MEMBRANE\s+TYPE\s+[A-Z0-9-]+)\b",
    re.I,
)
_MEMBRANE_RE = re.compile(
    r"\b(?:\d{2,3}\s*MIL\s+(?:TPO|EPDM|PVC)|TPO\s+MEMBRANE|EPDM\s+MEMBRANE|PVC\s+MEMBRANE|MODIFIED\s+BITUMEN|SBS\s+CAP|ARCHITECTURAL\s+SHINGLE|STANDING\s+SEAM)\b",
    re.I,
)
_THICKNESS_RE = re.compile(
    r"\b(?:\d{2,3}\s*MIL|\d(?:\.\d+)?\s*(?:\"|IN\.?)\s*(?:POLYISO|ISO|INSULATION|COVER\s*BOARD|DENSDECK|SECUROCK)|R-\d{1,3}(?:\.\d+)?)\b",
    re.I,
)
_ATTACH_RE = re.compile(
    r"\b(?:MECHANICALLY\s+ATTACHED|FULLY\s+ADHERED|BALLASTED|INDUCTION\s+WELDED|HOT\s+MOPPED|TORCH\s+APPLIED|SELF[-\s]?ADHERED)\b",
    re.I,
)
_MANUFACTURER_RE = re.compile(
    r"\b(?:CARLISLE|FIRESTONE|ELEVATE|JOHNS\s+MANVILLE|GAF|SARNAFIL|SIKA|VERSICO|TREMCO|SOPREMA|GARLAND|OWENS\s+CORNING|CERTAINTEED|TAMKO|IKO|BERRIDGE)\b",
    re.I,
)
_COVERAGE_RE = re.compile(
    r"\b(?:\d+(?:\.\d+)?\s*(?:SQ\.?\s*FT\.?|SF)\s*(?:/|PER)\s*(?:ROLL|BUNDLE|BOARD|PAIL|GAL|BUCKET|BOX|SQUARE)|100\s*SQ\.?\s*FT\.?|33\.3\s*SF/BUNDLE)\b",
    re.I,
)

_SECTION_CALLOUT_RE = re.compile(r"\b(?:SECTION|SEC\.?)\s*([A-Z0-9]{1,4})\s*/\s*([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d+)?)\b", re.I)
_DETAIL_CALLOUT_RE = re.compile(r"\b([A-Z0-9]{1,4})\s*/\s*([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d+)?[A-Z]?)\b")
_SEE_SHEET_RE = re.compile(
    r"\b(?:SEE|REFER\s+TO|PER)\s+(?:SHEET|DWG|DETAIL|SECTION|SCHEDULE)?\s*([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d+)?[A-Z]?)\b",
    re.I,
)
_MFR_DETAIL_RE = re.compile(r"\b([A-Z]{1,3}-\d{1,2}\.\d{1,2}[A-Z]?)\b")
_MFR_DETAIL_CODE_RE = re.compile(r"^[A-Z]{1,3}-\d{1,2}\.\d{1,2}")
_CODE_PREFIX_RE = re.compile(r"^(?:NFPA|ASTM|UL|FM|IBC|ASHRAE|ANSI|OSHA|SMACNA|NRCA)-?\d", re.I)
_SPEC_REF_RE = re.compile(r"\b(?:SECTION\s+)?(07\s*\d{2}\s*\d{2}(?:\.\d{2})?)\b", re.I)
_REVISION_RE = re.compile(
    r"\b(?:ADDENDUM\s*[#.:-]?\s*[A-Z0-9-]+|REV(?:ISION)?\s*[#.:-]?\s*[A-Z0-9-]+|ASI\s*[#.:-]?\s*\d+|BULLETIN\s*[#.:-]?\s*\d+)\b",
    re.I,
)
_REV_TOKEN_RE = re.compile(
    r"\b(?:ADDENDUM|ASI|BULLETIN|REV(?:ISION)?)\s*[#.:-]?\s*(\d{1,4}|[A-Z]{1,2})\b|\bR(\d{1,3})\b",
    re.I,
)


def normalize_sheet_key(val: str | None) -> str:
    if not val:
        return ""
    return re.sub(r"[^A-Z0-9]", "", normalize("NFKC", val).upper())


def parse_ft_in(text: str | None) -> float | None:
    if not text:
        return None
    s = " ".join(str(text).strip().upper().split())
    m = re.search(r"(\d{1,3})'\s*-?\s*(\d{1,2})(?:\s+(\d)/(\d))?\"?", s)
    if m:
        ft = int(m.group(1))
        inch = int(m.group(2))
        frac = (int(m.group(3)) / int(m.group(4))) if (m.group(3) and m.group(4) and int(m.group(4))) else 0.0
        return round(ft + (inch + frac) / 12.0, 3)
    m = re.search(r"^(\d+(?:\.\d+)?)\s*(?:'|FT|FEET)$", s)
    if m:
        return round(float(m.group(1)), 3)
    m = re.search(r"^(\d+(?:\.\d+)?)\s*(?:\"|IN\.?|INCH(?:ES)?)$", s)
    if m:
        return round(float(m.group(1)) / 12.0, 3)
    return None


def _spatial_bucket(bbox: list | None) -> tuple[int, int] | None:
    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return None
    try:
        cx = (float(bbox[0]) + float(bbox[2])) / 2.0
        cy = (float(bbox[1]) + float(bbox[3])) / 2.0
        return (int(cx // 140), int(cy // 140))
    except (TypeError, ValueError):
        return None


def _box_center(bbox: list | None) -> tuple[float, float] | None:
    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return None
    try:
        return ((float(bbox[0]) + float(bbox[2])) / 2.0, (float(bbox[1]) + float(bbox[3])) / 2.0)
    except (TypeError, ValueError):
        return None


def _add_entity(
    entities: list[dict],
    seen: set[tuple[str, str, str]],
    *,
    category: str,
    entity_type: str,
    label: str,
    normalized_value: str,
    raw_text: str,
    source_type: str,
    confidence: float,
    bbox: list | None = None,
    details: dict | None = None,
    allow_multiple_spatial: bool = False,
) -> None:
    spatial = _spatial_bucket(bbox) if allow_multiple_spatial else None
    key = (entity_type, normalized_value[:140], f"{spatial}" if spatial is not None else raw_text[:140])
    if key in seen:
        return
    seen.add(key)
    entities.append({
        "category": category,
        "entity_type": entity_type,
        "label": label[:255],
        "normalized_value": normalized_value[:255],
        "raw_text": raw_text[:1000],
        "source_type": source_type,
        "confidence": round(confidence, 3),
        "verified": False,
        "bbox": bbox,
        "details": details or {},
    })


def _extract_spatial_levels_and_parapets(
    lines: list[dict],
    entities: list[dict],
    seen_entities: set[tuple[str, str, str]],
    source_type: str,
    base_conf: float,
) -> None:
    datums: list[dict] = []
    elevs: list[dict] = []
    for line in lines:
        raw = " ".join(str(line.get("text") or "").split())
        if not raw:
            continue
        c = _box_center(line.get("box"))
        if not c:
            continue
        if _DATUM_LABEL_RE.match(raw):
            datums.append({"label": raw.upper(), "center": c, "box": line.get("box"), "raw": raw})
        el_m = _ELEVATION_RE.search(raw)
        if el_m:
            try:
                el_val = float(el_m.group(1).replace(" ", ""))
                elevs.append({"value": el_val, "center": c, "box": line.get("box"), "raw": raw})
            except ValueError:
                pass

    paired_levels: list[dict] = []
    for d in datums:
        best_e = None
        best_dist = 1e9
        for e in elevs:
            dy = abs(d["center"][1] - e["center"][1])
            dx = abs(d["center"][0] - e["center"][0])
            if dy <= 60.0 and dx <= 280.0:
                dist = dx + dy * 2.0
                if dist < best_dist:
                    best_dist = dist
                    best_e = e
        if best_e:
            paired_levels.append({**d, "elevation_ft": best_e["value"], "elevation_raw": best_e["raw"]})
            _add_entity(
                entities, seen_entities,
                category="geometry",
                entity_type="roof_level",
                label=f"{d['label']} ({best_e['raw']})",
                normalized_value=d["label"],
                raw_text=f"{d['raw']} {best_e['raw']}",
                source_type=source_type,
                confidence=round(base_conf - 0.03, 3),
                bbox=d["box"],
                details={"level_name": d["label"], "elevation_ft": best_e["value"], "elevation_text": best_e["raw"]},
                allow_multiple_spatial=True,
            )

    roof_datums = [p for p in paired_levels if p["label"] in ("ROOF", "HIGH ROOF", "MAIN ROOF", "LOW ROOF")]
    parapet_datums = [p for p in paired_levels if "PARAPET" in p["label"]]
    for p in parapet_datums:
        for r in roof_datums:
            if abs(p["center"][0] - r["center"][0]) <= 260.0:
                diff = round(p["elevation_ft"] - r["elevation_ft"], 3)
                if 0.5 <= diff <= 15.0:
                    _add_entity(
                        entities, seen_entities,
                        category="geometry",
                        entity_type="parapet_height",
                        label=f"Parapet Height {diff:.2f} ft ({r['label']} to {p['label']})",
                        normalized_value=f"{diff:.2f} FT",
                        raw_text=f"{r['raw']} {r['elevation_raw']} -> {p['raw']} {p['elevation_raw']}",
                        source_type=source_type,
                        confidence=round(base_conf - 0.05, 3),
                        bbox=p["box"],
                        details={
                            "height_ft": diff,
                            "roof_elevation_ft": r["elevation_ft"],
                            "parapet_elevation_ft": p["elevation_ft"],
                            "derived_from": "elevation_datum_diff",
                        },
                        allow_multiple_spatial=True,
                    )
                    break


def extract_revision_identifier(lines: list[dict]) -> str:
    for line in lines:
        text = " ".join(str(line.get("text") or "").split())
        if not text or len(text) > 80:
            continue
        match = _REVISION_RE.search(text)
        if match:
            return match.group(0).upper()[:64]
    return ""


def classify_roof_page_deterministic(
    lines: list[dict],
    *,
    drawing_number: str = "",
    extracted_title: str = "",
    source_type: str = "pdf_text",
) -> dict[str, Any]:
    """Deterministic classification across the 11 Roofing categories from title block and page text."""
    title_upper = (extracted_title or "").upper()
    num_upper = (drawing_number or "").upper()
    sample_text = "\n".join(" ".join(str(l.get("text") or "").split()) for l in lines[:240]).upper()
    combined = f"{num_upper} {title_upper}".strip()
    head_text = f"{combined} {sample_text[:2500]}"

    if re.search(r"\bROOF\s+DEMOLITION\b|\bDEMO\s+ROOF\b", combined) or (
        "DEMOLITION" in title_upper and "ROOF" in sample_text
    ):
        return _cls_result("Roof Demolition Plan", 0.92, source_type)

    # Structural Roof Framing Plan (must distinguish actual Roof Framing from e.g. Fourth Floor Framing noting "(ROOF BELOW)").
    has_floor_framing = bool(
        re.search(
            r"\b(?:CELLAR|BASEMENT|GROUND|FIRST|1ST|SECOND|2ND|THIRD|3RD|FOURTH|4TH|MEZZANINE)\s+(?:FLOOR\s+)?FRAMING\s+PLAN\b",
            head_text,
        )
    )
    if re.search(r"\bROOF\s+FRAMING(?:\s+PLAN)?\b", head_text) or (
        num_upper.startswith("S")
        and not has_floor_framing
        and (
            ("ROOF" in title_upper and "ROOF BELOW" not in title_upper)
            or ("ROOF DECK" in sample_text[:2500] and "FRAMING PLAN" in sample_text[:2500])
        )
    ):
        return _cls_result("Roof Framing Plan", 0.90, source_type)

    if re.search(r"\bROOF\s+DRAINAGE\b|\bTAPERED\s+INSULATION\s+PLAN\b", combined):
        return _cls_result("Roof Drainage Plan", 0.90, source_type)
    if re.search(r"\bROOF\s+ASSEMBL(?:Y|IES)\b|\bROOFING\s+SCHEDULE\b|\bROOF\s+TYPE\s+SCHEDULE\b", combined + " " + sample_text[:1500]):
        return _cls_result("Roof Assembly Schedule", 0.88, source_type)
    if re.search(r"\bROOF(?:ING)?\s+SPECIFICATION|\bSECTION\s+07\s*\d{2}", combined + " " + sample_text[:2000]):
        return _cls_result("Roofing Specification", 0.88, source_type)

    # Roof Details (structural parapet/flashing details and mechanical roof-mounted equipment/curb/portal details).
    is_notes_sheet = bool(
        re.search(
            r"\b(?:NOTES?|SPECIFICATIONS?)\b",
            combined,
        )
        or re.search(
            r"\b(?:WELDING\s+OPERATIONS|LIGHT\s+GAUGE\s+FRAMING|STRUCTURAL\s+FRAMING\s+NOTES|GENERAL\s+NOTES)\b",
            sample_text[:2000],
        )
    )
    if re.search(
        r"\bROOF\s+DETAIL|\bPARAPET\s+DETAIL|\bFLASHING\s+DETAIL|\bCURB\s+DETAIL|\bSCUPPER\s+DETAIL|"
        r"\b(?:FIRESTONE|CARLISLE|GAF|ELEVATE|SARNAFIL|SOPREMA)\s+ROOFING\b",
        combined + " " + sample_text[:1800],
    ) or (
        not is_notes_sheet
        and (bool(re.search(r"\bDETAILS?\b", combined)) or bool(re.search(r"\bDETAILS\b", sample_text[:2000])))
        and re.search(
            r"\bROOF\s+(?:MOUNTED|TOP)\b|\bROOFING\b|\b(?:COUNTER\s+)?FLASHING\b|\bPARAPET\b|\bROOF\s+DECK\b",
            sample_text[:2800],
        )
    ):
        return _cls_result("Roof Detail", 0.86, source_type)

    if re.search(r"\bROOF\s*PLAN\b|\bLOW\s*ROOF\b|\bHIGH\s*ROOF\b|\bMAIN\s+ROOF\b", combined):
        return _cls_result("Roof Plan", 0.94, source_type)
    if re.search(r"\bBUILDING\s+SECTION|\bWALL\s+SECTION|\bSECTIONS?\b", combined):
        return _cls_result("Building Section", 0.88, source_type)
    if re.search(r"\bELEVATIONS?\b", combined):
        return _cls_result("Building Elevation", 0.88, source_type)
    if has_floor_framing or re.search(
        r"\bFLOOR\s+PLAN|\bSITE\s+PLAN|\bCOVER\s+SHEET|\bDRAWING\s+INDEX|\bCELLAR\s+PLAN|\bGENERAL\s+NOTES|\bSPECIFICATIONS?\b|\bSCHEDULES?\b",
        combined,
    ):
        return _cls_result("General Architectural Plan", 0.82, source_type)
    if (
        not is_notes_sheet
        and not re.search(
            r"\b(?:NOTES?|SCHEDULES?|SPECIFICATIONS?|DOORS?|WINDOWS?|CEILING|EGRESS|STAIR|BATHROOM|ELEVATOR|FACADE|SIGNAGE|DETAILS?|SECTIONS?|FRAMING)\b",
            combined,
        )
        and re.search(r"\bROOF\b|\bLOW\s*ROOF\b", sample_text)
        and ("PARAPET" in sample_text or "DRAIN" in sample_text or "SLOPE" in sample_text)
    ):
        return _cls_result("Roof Plan", 0.68, source_type, review_status="needs_review")
    return _cls_result("Other / Unknown", 0.40, source_type, review_status="needs_review")


def _cls_result(category: str, confidence: float, source_type: str, *, review_status: str | None = None) -> dict[str, Any]:
    return {
        "detected_page_type": category,
        "classification_confidence": round(confidence, 3),
        "detection_source": source_type,
        "review_status": review_status or ("needs_review" if confidence < 0.82 else "unverified"),
    }


def extract_roofing_entities_and_refs(
    lines: list[dict],
    *,
    source_type: str = "pdf_text",
    page_category: str = "Other / Unknown",
) -> tuple[list[dict], list[dict]]:
    """Extract grounded roofing geometry, heights, terminology, assemblies, drainage & cross-sheet references."""
    entities: list[dict] = []
    references: list[dict] = []
    seen_entities: set[tuple[str, str, str]] = set()
    seen_refs: set[tuple[str, str]] = set()
    base_conf = 0.9 if source_type == "pdf_text" else 0.78

    pitched_hits: list[str] = []
    flat_hits: list[str] = []

    for line in lines:
        raw = " ".join(str(line.get("text") or "").split())
        if not raw:
            continue
        bbox = line.get("box")
        upper = raw.upper()

        for m in _PITCHED_SYSTEM_SIGNALS.finditer(raw):
            sig = m.group(0).strip().upper()
            if sig not in pitched_hits:
                pitched_hits.append(sig)
        for m in _FLAT_SYSTEM_SIGNALS.finditer(raw):
            sig = m.group(0).strip().upper()
            if sig not in flat_hits:
                flat_hits.append(sig)

        for m in _SLOPE_RE.finditer(raw):
            val = m.group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_slope", label=f"Slope {val}",
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )
        if _BARE_SLOPE_RE.match(raw):
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="slope_callout", label=raw,
                normalized_value=upper, raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.12, 3), bbox=bbox, allow_multiple_spatial=True,
            )
        for m in _RISE_RUN_RE.finditer(raw):
            val = m.group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="rise_run", label=f"Rise/Run {val}",
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.03, 3), bbox=bbox,
            )
            num_m = re.match(r"(\d{1,2}(?:\.\d+)?)\s*[:/]\s*12", val)
            if num_m and float(num_m.group(1)) >= 3.0 and val.upper() not in pitched_hits:
                pitched_hits.append(val.upper())

        if _ROOF_LEVEL_RE.search(raw):
            val = _ROOF_LEVEL_RE.search(raw).group(0).strip()
            lvl_details: dict[str, Any] = {"level_name": val.upper()}
            el_m = _ELEVATION_RE.search(raw)
            if el_m:
                try:
                    lvl_details["elevation_ft"] = float(el_m.group(1).replace(" ", ""))
                except ValueError:
                    pass
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_level", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, details=lvl_details, allow_multiple_spatial=True,
            )

        for m in _ELEVATION_RE.finditer(raw):
            val = m.group(0).strip()
            el_num = None
            try:
                el_num = float(m.group(1).replace(" ", ""))
            except ValueError:
                pass
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_elevation", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, details={"elevation_ft": el_num} if el_num is not None else {},
            )

        pm = _PARAPET_INLINE_RE.search(raw)
        if pm:
            pval = next((g for g in pm.groups() if g), "").strip()
            h_ft = (float(pval) / 12.0 if pval.isdigit() and int(pval) >= 12 else parse_ft_in(pval))
            if h_ft is not None and 0.25 <= h_ft <= 20.0:
                _add_entity(
                    entities, seen_entities,
                    category="geometry", entity_type="parapet_height", label=f"Parapet Height {pval}",
                    normalized_value=f"{h_ft:.2f} FT", raw_text=raw, source_type=source_type,
                    confidence=base_conf, bbox=bbox, details={"height_ft": h_ft, "raw_measurement": pval},
                )

        fm = _FLASHING_HT_RE.search(raw)
        if fm:
            fval = next((g for g in fm.groups() if g), "").strip()
            h_ft = parse_ft_in(fval)
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="flashing_height", label=f"Flashing Height {fval}",
                normalized_value=fval.upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.04, 3), bbox=bbox,
                details={"height_ft": h_ft, "height_in": round(h_ft * 12.0, 2) if h_ft else None},
            )

        if _OVERHANG_RE.search(raw):
            dim = _DIM_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="overhang_dimension",
                label=f"Overhang {dim.group(0)}" if dim else "Overhang note",
                normalized_value=(dim.group(0) if dim else raw[:80]).upper(),
                raw_text=raw, source_type=source_type, confidence=round(base_conf - 0.05, 3), bbox=bbox,
            )
        elif _BOUNDARY_RE.search(raw):
            val = _BOUNDARY_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_boundary", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.05, 3), bbox=bbox,
            )

        if ("ROOF" in upper or "PARAPET" in upper or "SLOPE" in upper) and _DIM_RE.search(raw):
            dim_val = _DIM_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_dimension", label=dim_val,
                normalized_value=dim_val.upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.06, 3), bbox=bbox,
            )

        if _OVERFLOW_DRAIN_RE.search(raw):
            _add_entity(
                entities, seen_entities,
                category="drainage", entity_type="overflow_drain", label="Overflow Drain",
                normalized_value="OVERFLOW DRAIN", raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )
        elif _ROOF_DRAIN_RE.search(raw):
            dm = _ROOF_DRAIN_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="drainage", entity_type="roof_drain", label=dm.group(0).strip(),
                normalized_value=dm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )
        if _SCUPPER_RE.search(raw):
            sm = _SCUPPER_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="drainage", entity_type="scupper", label=sm.group(0).strip(),
                normalized_value=sm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )

        if _HVAC_EQUIP_RE.search(raw):
            hm = _HVAC_EQUIP_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="equipment", entity_type="hvac_curb", label=hm.group(0).strip(),
                normalized_value=hm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.04, 3), bbox=bbox, allow_multiple_spatial=True,
            )
        if _PENETRATION_RE.search(raw):
            penm = _PENETRATION_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="equipment", entity_type="roof_penetration", label=penm.group(0).strip(),
                normalized_value=penm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.04, 3), bbox=bbox, allow_multiple_spatial=True,
            )

        if _DEMO_SCOPE_RE.search(raw):
            dm = _DEMO_SCOPE_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="demolition", entity_type="demo_scope", label=dm.group(0).strip(),
                normalized_value=dm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _ETR_SCOPE_RE.search(raw):
            em = _ETR_SCOPE_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="demolition", entity_type="existing_to_remain", label=em.group(0).strip(),
                normalized_value=em.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )

        for term_name, term_re in TERMINOLOGY_PATTERNS:
            if term_re.search(raw):
                _add_entity(
                    entities, seen_entities,
                    category="terminology", entity_type="roofing_term", label=term_name,
                    normalized_value=term_name.upper(), raw_text=raw, source_type=source_type,
                    confidence=base_conf, bbox=bbox,
                )

        if _ASSEMBLY_ID_RE.search(raw):
            val = _ASSEMBLY_ID_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="assembly_id", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _MEMBRANE_RE.search(raw):
            val = _MEMBRANE_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="membrane_type", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _THICKNESS_RE.search(raw):
            val = _THICKNESS_RE.search(raw).group(0).strip()
            etype = "insulation_spec" if ("ISO" in val.upper() or "R-" in val.upper()) else "material_thickness"
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type=etype, label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.03, 3), bbox=bbox,
            )
        if _ATTACH_RE.search(raw):
            val = _ATTACH_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="attachment_req", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _MANUFACTURER_RE.search(raw):
            val = _MANUFACTURER_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="specification", entity_type="manufacturer_ref", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _COVERAGE_RE.search(raw):
            val = _COVERAGE_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="specification", entity_type="product_coverage", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.05, 3), bbox=bbox,
            )
        if any(k in upper for k in ("POLYISO", "TPO", "EPDM", "PVC", "COVER BOARD", "VAPOR", "MODIFIED BITUMEN", "SHINGLE")) and (
            "+" in raw or "/" in raw or "OVER" in upper
        ):
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="layer_sequence", label=raw[:120],
                normalized_value=raw[:200].upper(), raw_text=raw, source_type=source_type,
                confidence=round(base_conf - 0.05, 3), bbox=bbox,
            )

        for m in _SECTION_CALLOUT_RE.finditer(raw):
            sec_id, sheet_num = m.group(1).upper(), m.group(2).upper()
            if _CODE_PREFIX_RE.match(sheet_num):
                continue
            key = ("roof_plan_to_section", f"{sec_id}/{sheet_num}")
            if key not in seen_refs:
                seen_refs.add(key)
                references.append({
                    "reference_type": "roof_plan_to_section",
                    "reference_label": f"{sec_id}/{sheet_num}",
                    "target_drawing_number": sheet_num,
                    "target_sheet_key": normalize_sheet_key(sheet_num),
                    "target_identifier": sec_id,
                    "evidence_text": raw[:500],
                    "bbox": bbox,
                    "confidence": base_conf,
                })

        for m in _DETAIL_CALLOUT_RE.finditer(raw):
            det_id, sheet_num = m.group(1).upper(), m.group(2).upper()
            if _CODE_PREFIX_RE.match(sheet_num):
                continue
            key = ("roof_plan_to_detail", f"{det_id}/{sheet_num}")
            if ("roof_plan_to_section", f"{det_id}/{sheet_num}") in seen_refs:
                continue
            if key not in seen_refs:
                seen_refs.add(key)
                references.append({
                    "reference_type": "roof_plan_to_detail",
                    "reference_label": f"{det_id}/{sheet_num}",
                    "target_drawing_number": sheet_num,
                    "target_sheet_key": normalize_sheet_key(sheet_num),
                    "target_identifier": det_id,
                    "evidence_text": raw[:500],
                    "bbox": bbox,
                    "confidence": base_conf,
                })

        for m in _SEE_SHEET_RE.finditer(raw):
            sheet_num = m.group(1).upper()
            if _CODE_PREFIX_RE.match(sheet_num) or _MFR_DETAIL_CODE_RE.match(sheet_num):
                continue
            ref_type = (
                "roof_plan_to_assembly_schedule"
                if any(w in upper for w in ("SCHEDULE", "ASSEMBLY", "ROOF TYPE"))
                else "sheet_reference"
            )
            key = (ref_type, sheet_num)
            if key not in seen_refs:
                seen_refs.add(key)
                references.append({
                    "reference_type": ref_type,
                    "reference_label": sheet_num,
                    "target_drawing_number": sheet_num,
                    "target_sheet_key": normalize_sheet_key(sheet_num),
                    "target_identifier": None,
                    "evidence_text": raw[:500],
                    "bbox": bbox,
                    "confidence": round(base_conf - 0.05, 3),
                })

        for m in _MFR_DETAIL_RE.finditer(raw):
            det_code = m.group(1).upper()
            if re.match(r"^R-\d", det_code):
                continue
            key = ("manufacturer_detail_ref", det_code)
            if key not in seen_refs:
                seen_refs.add(key)
                references.append({
                    "reference_type": "manufacturer_detail_ref",
                    "reference_label": det_code,
                    "target_drawing_number": det_code,
                    "target_sheet_key": normalize_sheet_key(det_code),
                    "target_identifier": det_code,
                    "evidence_text": raw[:500],
                    "bbox": bbox,
                    "confidence": round(base_conf - 0.08, 3),
                })

        for m in _SPEC_REF_RE.finditer(raw):
            spec_num = " ".join(m.group(1).split())
            ref_type = (
                "assembly_schedule_to_spec"
                if page_category in ("Roof Assembly Schedule", "Roof Plan", "Roof Detail")
                else "sheet_reference"
            )
            key = (ref_type, spec_num)
            if key not in seen_refs:
                seen_refs.add(key)
                references.append({
                    "reference_type": ref_type,
                    "reference_label": f"SPEC {spec_num}",
                    "target_drawing_number": None,
                    "target_sheet_key": None,
                    "target_identifier": spec_num,
                    "evidence_text": raw[:500],
                    "bbox": bbox,
                    "confidence": base_conf,
                })

    _extract_spatial_levels_and_parapets(lines, entities, seen_entities, source_type, base_conf)

    roof_sys: str | None = None
    if pitched_hits and flat_hits:
        roof_sys = "mixed"
    elif pitched_hits:
        roof_sys = "pitched"
    elif flat_hits and (
        page_category
        in ("Roof Plan", "Roof Detail", "Roof Assembly Schedule", "Roof Drainage Plan", "Roof Demolition Plan", "Building Section", "Building Elevation")
        or len(flat_hits) >= 2
    ):
        roof_sys = "flat"

    if roof_sys:
        _add_entity(
            entities, seen_entities,
            category="geometry",
            entity_type="roof_system",
            label=f"Roof System: {roof_sys}",
            normalized_value=roof_sys.upper(),
            raw_text=f"pitched={pitched_hits[:5]}; flat={flat_hits[:5]}",
            source_type=source_type,
            confidence=0.88 if (roof_sys != "mixed" and (len(pitched_hits) + len(flat_hits)) >= 2) else 0.72,
            bbox=None,
            details={"roof_system": roof_sys, "pitched_signals": pitched_hits[:8], "flat_signals": flat_hits[:8]},
        )

    return entities, references


def nearby_lines_for_geometry(
    lines: list[dict],
    points: list[list[float]],
    *,
    radius_px: float = 260.0,
    limit: int = 25,
) -> list[dict]:
    if not points or not lines:
        return []
    xs = [float(p[0]) for p in points if len(p) >= 2]
    ys = [float(p[1]) for p in points if len(p) >= 2]
    if not xs or not ys:
        return []
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    hits: list[dict] = []
    for line in lines:
        text = " ".join(str(line.get("text") or "").split())
        box = line.get("box")
        if not text or not isinstance(box, (list, tuple)) or len(box) < 4:
            continue
        try:
            lx0, ly0, lx1, ly1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
        except (TypeError, ValueError):
            continue
        cx, cy = (lx0 + lx1) / 2.0, (ly0 + ly1) / 2.0
        dx = max(min_x - cx, 0.0, cx - max_x)
        dy = max(min_y - cy, 0.0, cy - max_y)
        dist = math.hypot(dx, dy)
        vdist = min(math.hypot(px - cx, py - cy) for px, py in zip(xs, ys))
        best = min(dist, vdist)
        if best <= radius_px:
            hits.append({"text": text, "box": [lx0, ly0, lx1, ly1], "distance_px": round(best, 1)})
    hits.sort(key=lambda h: (h["distance_px"], h["text"]))
    return hits[:limit]


def synthesize_proposed_assemblies_from_entities(
    entities: list[dict],
    *,
    sheet_id: str,
    page_number: int,
    drawing_number: str = "",
) -> list[dict]:
    membranes = [e for e in entities if e.get("entity_type") in ("membrane_type", "ai_roof_assembly")]
    insuls = [e for e in entities if e.get("entity_type") in ("insulation_spec", "material_thickness")]
    covers = [e for e in entities if e.get("entity_type") == "cover_board"]
    vapors = [e for e in entities if e.get("entity_type") == "vapor_barrier"]
    attach = [e for e in entities if e.get("entity_type") == "attachment_req"]
    mfrs = [e for e in entities if e.get("entity_type") == "manufacturer_ref"]
    asm_ids = [e for e in entities if e.get("entity_type") == "assembly_id"]

    proposals: list[dict] = []
    seen_codes: set[str] = set()
    for ent in entities:
        if ent.get("entity_type") == "ai_roof_assembly":
            asm = (ent.get("details") or {}).get("assembly") or {}
            code = str(asm.get("assembly_id") or ent.get("normalized_value") or "RA-AI").upper()
            if code in seen_codes:
                continue
            seen_codes.add(code)
            layers: list[dict] = []
            if asm.get("vapor_barrier"):
                layers.append({"role": "vapor_barrier", "material_name": str(asm["vapor_barrier"])})
            if asm.get("insulation"):
                layers.append({"role": "insulation", "material_name": str(asm["insulation"]), "r_value": asm.get("r_value")})
            if asm.get("cover_board"):
                layers.append({"role": "cover_board", "material_name": str(asm["cover_board"])})
            if asm.get("membrane"):
                layers.append({"role": "membrane", "material_name": str(asm["membrane"]), "thickness": asm.get("thickness") or ""})
            proposals.append({
                "code": code,
                "name": str(asm.get("membrane") or ent.get("label") or code),
                "manufacturer": str(asm.get("manufacturer") or ""),
                "attachment_method": str(asm.get("attachment") or ""),
                "slope": str(asm.get("slope") or ""),
                "layers": layers,
                "sheet_id": sheet_id,
                "page_number": page_number,
                "drawing_number": drawing_number,
                "confidence": float(ent.get("confidence") or 0.78),
                "source_type": "ai",
                "verified": False,
            })

    if not proposals and (membranes or insuls or covers or asm_ids):
        code = asm_ids[0]["normalized_value"] if asm_ids else f"DET-{drawing_number or page_number}"
        layers = []
        for vb in vapors[:2]:
            layers.append({"role": "vapor_barrier", "material_name": vb["label"]})
        for ins in insuls[:3]:
            layers.append({"role": "insulation", "material_name": ins["label"]})
        for cb in covers[:2]:
            layers.append({"role": "cover_board", "material_name": cb["label"]})
        for mb in membranes[:2]:
            layers.append({"role": "membrane", "material_name": mb["label"]})
        if layers:
            conf_vals = [float(x.get("confidence") or 0.8) for x in (membranes + insuls + covers)]
            proposals.append({
                "code": code,
                "name": membranes[0]["label"] if membranes else f"Extracted Assembly ({drawing_number or f'P{page_number}'})",
                "manufacturer": mfrs[0]["label"] if mfrs else "",
                "attachment_method": attach[0]["label"] if attach else "",
                "slope": "",
                "layers": layers,
                "sheet_id": sheet_id,
                "page_number": page_number,
                "drawing_number": drawing_number,
                "confidence": round(sum(conf_vals) / max(len(conf_vals), 1), 3),
                "source_type": "pdf_text",
                "verified": False,
            })
    return proposals


def jev_configured() -> bool:
    return bool(settings.typesafe_api_key) and not settings.ai_mock


def gemini_configured() -> bool:
    return bool(settings.gemini_api_key) and not settings.ai_mock


def _png_for_jev(img: Image.Image, max_px: int = JEV_IMAGE_MAX) -> bytes:
    thumb = img.convert("RGB")
    thumb.thumbnail((max_px, max_px), Image.LANCZOS)
    buf = io.BytesIO()
    thumb.save(buf, format="PNG")
    return buf.getvalue()


def _encode_png_bytes(image_path: str | None, max_px: int = JEV_IMAGE_MAX) -> list[bytes]:
    if not image_path or not Path(image_path).is_file():
        return []
    try:
        with Image.open(image_path) as img:
            return [_png_for_jev(img, max_px=max_px)]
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
    if not jev_configured():
        return None
    png = _png_for_jev(image)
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
                "kind": jev_choice("What is the primary Roofing category of this construction page?", ROOF_PAGE_KINDS),
                "has_assemblies": jev_noul(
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
    return {
        "detected_page_type": kind,
        "classification_confidence": conf_val,
        "detection_source": "jev",
        "review_status": "needs_review" if conf_val < 0.85 else "unverified",
        "evidence": {"model": usage.get("model"), "page_number": page_number},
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
            system, prompt, ROOF_ASSEMBLY_AI_SCHEMA, images, need=None, max_output_tokens=max_tokens, model=model_name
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
        parts = [p for p in (asm.get("membrane"), asm.get("thickness"), asm.get("insulation"), asm.get("cover_board"), asm.get("attachment")) if p]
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
            "details": {"provider": "gemini", "model": usage.get("model"), "schema": "ROOF_ASSEMBLY_AI_SCHEMA", "assembly": asm},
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
    entities: list[dict] = []
    meta: dict[str, Any] = {"providers_tried": [], "status": "skipped"}

    if jev_configured() and page_image_path and Path(page_image_path).is_file():
        meta["providers_tried"].append("jev")
        try:
            with Image.open(page_image_path) as img:
                width, height = img.size
                png = _png_for_jev(img)
            ctx_prefix = f"Cross-sheet project context:\n{cross_sheet_context[:2500]}\n\n" if cross_sheet_context else ""
            context = (
                f"Roofing drawing ({page_category}). Locate ONLY explicitly printed roof features, "
                "drain/scupper callouts, slope annotations, or roof assembly regions.\n"
                + ctx_prefix
                + "\n".join(str(line.get("text") or "") for line in lines[:180] if line.get("text"))
            )[:12000]
            questions = {
                f"feature_{idx}": jev_box(
                    f"Draw a tight box around the primary '{label}' element or callout if visibly printed; criteria: {desc}"
                )
                for idx, (label, desc) in enumerate(DETECTION_CATEGORIES.items())
            }
            answers, usage = vp.ask_jev(context, questions, png)
            labels = list(DETECTION_CATEGORIES.keys())
            for idx, label in enumerate(labels):
                ans = answers.get(f"feature_{idx}") or {}
                conf = ans.get("confidence")
                conf_val = float(conf) if isinstance(conf, (int, float)) else 0.0
                box = ans.get("box")
                if conf_val < 0.55 or not isinstance(box, dict):
                    continue
                x0 = round(max(0.0, min(1.0, float(box.get("x0", 0)))) * width, 1)
                y0 = round(max(0.0, min(1.0, float(box.get("y0", 0)))) * height, 1)
                x1 = round(max(0.0, min(1.0, float(box.get("x1", 0)))) * width, 1)
                y1 = round(max(0.0, min(1.0, float(box.get("y1", 0)))) * height, 1)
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
                    "bbox": [x0, y0, x1, y1],
                    "details": {"provider": "jev", "model": usage.get("model"), "page_category": page_category},
                })
            meta["status"] = "ok"
        except (llm.AIError, OSError):
            if raise_on_error:
                raise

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
                system, prompt, ROOF_PAGE_INTELLIGENCE_SCHEMA, images, need=None, max_output_tokens=max_tokens, model=model_name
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
                        "normalized_value": str(lvl["name"]).strip().upper()[:255],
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
                        "normalized_value": s.upper()[:255],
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
    joined = " | ".join(h["text"] for h in nearby[:12]).upper()
    scope = (
        "demo"
        if ("DEMOLITION" in page_category.upper() or re.search(r"\b(?:REMOVE\s+(?:ALL\s+)?EXISTING|TEAR[\s-]*OFF|DEMO)\b", joined))
        else ("existing_to_remain" if re.search(r"\b(?:EXISTING\s+TO\s+REMAIN|E\.T\.R\.)\b", joined) else "new")
    )
    pitch_match = re.search(r"\b(\d{1,2}(?:\.\d+)?\s*[:/]\s*12)\b", joined)
    suggested_pitch = pitch_match.group(1).replace(" ", "").replace("/", ":") if pitch_match else page_default_pitch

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
    elif kind in ("polygon", "area") or tool in ("polygon", "area", "rect", "fill"):
        if scope == "demo":
            scores.append(("Demolition / Tear-Off", 0.86, "Demolition sheet or nearby tear-off keywords"))
        if re.search(r"\bSHINGLE|\bGABLE|\bHIP|\bSTANDING\s+SEAM\b", joined) or page_roof_system == "pitched":
            scores.append((
                "Pitched Roof Plane",
                0.86 if re.search(r"\bSHINGLE|\bGABLE|\bSLOPE\b", joined) else 0.72,
                "Pitched roof system / shingle / gable indicators",
            ))
        if re.search(r"\bTPO|\bEPDM|\bPVC|\bRUBBERGARD|\bROOF\s+AREA|\bMEMBRANE|\bPARAPET|\bCOPING\b", joined) or page_roof_system == "flat":
            scores.append((
                "Membrane Area",
                0.88 if re.search(r"\bROOF\s+AREA|\bTPO|\bEPDM|\bMEMBRANE\b", joined) else 0.74,
                "Low-slope membrane / roof area indicators",
            ))
        if not scores:
            scores.append(("Membrane Area", 0.50, "Area marking without explicit roof system text nearby"))
    else:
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
            if page_roof_system == "flat":
                scores.append(("Parapet", 0.56, "Perimeter line on flat roof plan without explicit nearby label"))
            elif page_roof_system == "pitched":
                scores.append(("Eave", 0.52, "Perimeter line on pitched roof plan without explicit nearby label"))
            else:
                scores.append(("Ridge", 0.45, "Ambiguous linear marking; estimator confirmation required"))

    scores.sort(key=lambda x: x[1], reverse=True)
    top_comp, top_conf, top_reason = scores[0]
    if len(scores) > 1 and (top_conf - scores[1][1]) < 0.08:
        top_conf = min(top_conf, 0.72)

    return {
        "component": top_comp,
        "condition_type": COMPONENT_TO_CONDITION_TYPE.get(top_comp, "roof_field"),
        "edge_role": COMPONENT_TO_EDGE_ROLE.get(top_comp),
        "scope": scope,
        "roof_system": page_roof_system or (
            "pitched" if top_comp in ("Pitched Roof Plane", "Ridge", "Hip", "Valley", "Rake", "Eave")
            else "flat" if top_comp in ("Parapet", "Membrane Area") else None
        ),
        "suggested_pitch": suggested_pitch,
        "suggested_parapet_height_ft": cross_sheet_parapet_ft if top_comp in ("Parapet", "Flashing") else None,
        "confidence": round(top_conf, 3),
        "reason": top_reason,
        "candidates": [
            {"component": c, "condition_type": COMPONENT_TO_CONDITION_TYPE.get(c, "roof_field"), "confidence": round(cf, 3)}
            for c, cf, _ in scores[:3]
        ],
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
    """Interpret an estimator's marked geometry using nearby text, cross-sheet context, Jev & Gemini."""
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

        if jev_configured() and page_image_path and Path(page_image_path).is_file():
            try:
                with Image.open(page_image_path) as img:
                    png = _png_for_jev(img)
                answers, usage = vp.ask_jev(
                    ctx_prompt[:12000],
                    {
                        "component": jev_choice(f"Which Roofing component does this estimator '{tool}' marking represent?", MARKING_COMPONENT_CHOICES),
                        "scope": jev_choice("Which construction scope applies?", {"new": "New work", "demo": "Demolition / tear-off", "existing_to_remain": "Existing to remain"}),
                    },
                    png,
                )
                jev_comp = (answers.get("component") or {}).get("choice")
                jev_conf = (answers.get("component") or {}).get("confidence")
                jev_scope = (answers.get("scope") or {}).get("choice")
                if jev_comp in MARKING_COMPONENT_CHOICES:
                    det["component"] = jev_comp
                    det["condition_type"] = COMPONENT_TO_CONDITION_TYPE.get(jev_comp, det["condition_type"])
                    det["edge_role"] = COMPONENT_TO_EDGE_ROLE.get(jev_comp)
                    if isinstance(jev_conf, (int, float)):
                        det["confidence"] = round(max(0.0, min(1.0, float(jev_conf))), 3)
                    if jev_scope in ("new", "demo", "existing_to_remain"):
                        det["scope"] = jev_scope
                    det["reason"] = f"Jev visual+context match ({usage.get('model')})"
                    detection_source = "jev+context"
                    ai_status = "ready"
                    used_live_ai = True
            except (llm.AIError, TimeoutError, OSError) as exc:
                st, code = classify_ai_error(exc)
                ai_status = st
                ai_error_code = code
                ai_error = f"[{code}] {exc}"[:800]
                detection_source = f"rules_fallback:{code}"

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
                    det["condition_type"] = COMPONENT_TO_CONDITION_TYPE.get(g_comp, det["condition_type"])
                    det["edge_role"] = COMPONENT_TO_EDGE_ROLE.get(g_comp)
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
    missing_inputs: list[str] = []
    if det.get("roof_system") == "pitched" and not det.get("suggested_pitch") and det["component"] in (
        "Pitched Roof Plane", "Hip", "Valley", "Rake"
    ):
        missing_inputs.append("pitch")
    if det["component"] == "Parapet" and det.get("suggested_parapet_height_ft") is None:
        missing_inputs.append("parapet_height_ft")
    return {
        **det,
        "requires_confirmation": requires_confirm,
        "detection_source": detection_source,
        "ai_status": ai_status,
        "ai_error": ai_error,
        "ai_error_code": ai_error_code,
        "source_sheet": drawing_number or f"P-{page_number}",
        "page_number": page_number,
        "bbox": nearby[0].get("box") if nearby else None,
        "missing_inputs": missing_inputs,
        "nearby_evidence": nearby[:8],
    }


def build_cross_sheet_context_digest(db: Session, project_id: str, sheet_id: str) -> tuple[str, float | None]:
    metas = {m.sheet_id: m for m in db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == project_id).all()}
    refs = (
        db.query(RoofingSheetReference)
        .filter(RoofingSheetReference.project_id == project_id)
        .filter((RoofingSheetReference.source_sheet_id == sheet_id) | (RoofingSheetReference.target_sheet_id == sheet_id))
        .all()
    )
    linked_ids = {sheet_id}
    parts: list[str] = []
    for r in refs:
        if r.target_sheet_id:
            linked_ids.add(r.target_sheet_id)
        linked_ids.add(r.source_sheet_id)
        parts.append(f"Ref {r.reference_type}: {r.reference_label} ({r.evidence_text[:120]})")

    for sid, m in metas.items():
        if not m.is_superseded and m.detected_page_type in ("Building Section", "Roof Assembly Schedule", "Roof Detail"):
            linked_ids.add(sid)

    ents = (
        db.query(RoofingExtractedEntity)
        .filter(
            RoofingExtractedEntity.project_id == project_id,
            RoofingExtractedEntity.sheet_id.in_(list(linked_ids)),
            RoofingExtractedEntity.entity_type.in_([
                "roof_slope", "rise_run", "parapet_height", "flashing_height",
                "assembly_id", "membrane_type", "insulation_spec", "roof_level", "roof_system",
            ]),
        )
        .all()
    )
    parapet_ft: float | None = None
    for e in ents:
        m = metas.get(e.sheet_id)
        snum = (m.drawing_number if m else "") or e.sheet_id[:8]
        parts.append(f"[{snum}] {e.entity_type}: {e.label} ({e.raw_text[:100]})")
        if e.entity_type == "parapet_height" and parapet_ft is None and isinstance((e.details or {}).get("height_ft"), (int, float)):
            parapet_ft = float(e.details["height_ft"])
    return "\n".join(parts[:60]), parapet_ft


def revision_sort_key(rev_label: str | None, *, created_at: datetime | None = None) -> tuple:
    raw = (rev_label or "").strip().upper()
    kind_rank = 0
    major = 0
    minor = ""
    if raw:
        m = _REV_TOKEN_RE.search(raw)
        if m:
            if "ADDENDUM" in m.group(0):
                kind_rank = 3
            elif "ASI" in m.group(0) or "BULLETIN" in m.group(0):
                kind_rank = 2
            else:
                kind_rank = 1
            tok = (m.group(1) or m.group(2) or "").strip()
            if tok.isdigit():
                major = int(tok)
            elif tok.isalpha():
                val = 0
                for ch in tok:
                    val = val * 26 + (ord(ch) - ord("A") + 1)
                major = val
            minor = tok
        else:
            kind_rank = 1
            minor = raw
    ts = created_at.timestamp() if created_at else 0.0
    return (kind_rank, major, minor, ts)


def apply_revision_precedence(db: Session, project_id: str) -> dict[str, int]:
    rows = (
        db.query(RoofingSheetMeta, Sheet)
        .join(Sheet, RoofingSheetMeta.sheet_id == Sheet.id)
        .filter(RoofingSheetMeta.project_id == project_id)
        .order_by(Sheet.created_at, Sheet.page_index)
        .all()
    )
    by_key: dict[str, list[tuple[RoofingSheetMeta, Sheet]]] = {}
    for meta, sheet in rows:
        num = meta.drawing_number or sheet.number or ""
        if not num or re.match(r"^P-\d+$", num.strip(), re.I):
            meta.is_superseded = False
            meta.superseded_by_sheet_id = None
            continue
        skey = normalize_sheet_key(num)
        if skey:
            by_key.setdefault(skey, []).append((meta, sheet))

    superseded_count = 0
    active_count = 0
    for skey, group in by_key.items():
        if len(group) == 1:
            meta, _ = group[0]
            meta.is_superseded = False
            meta.superseded_by_sheet_id = None
            active_count += 1
            continue
        ranked = sorted(
            group,
            key=lambda pair: (revision_sort_key(pair[0].revision_identifier, created_at=pair[1].created_at), pair[1].page_index),
        )
        winner_meta, winner_sheet = ranked[-1]
        winner_meta.is_superseded = False
        winner_meta.superseded_by_sheet_id = None
        active_count += 1
        for older_meta, _ in ranked[:-1]:
            older_meta.is_superseded = True
            older_meta.superseded_by_sheet_id = winner_sheet.id
            superseded_count += 1
    db.flush()
    return {"active": active_count, "superseded": superseded_count}


def resolve_project_references(db: Session, project_id: str) -> int:
    metas = db.query(RoofingSheetMeta, Sheet).join(Sheet, RoofingSheetMeta.sheet_id == Sheet.id).filter(RoofingSheetMeta.project_id == project_id).all()
    key_to_sheet: dict[str, str] = {}
    active_by_type: dict[str, list[tuple[RoofingSheetMeta, Sheet]]] = {}
    for meta, sheet in metas:
        if meta.is_superseded:
            continue
        active_by_type.setdefault(meta.detected_page_type, []).append((meta, sheet))
        for candidate in (meta.drawing_number, sheet.number):
            k = normalize_sheet_key(candidate)
            if k:
                key_to_sheet[k] = sheet.id

    refs = db.query(RoofingSheetReference).filter(RoofingSheetReference.project_id == project_id).all()
    resolved = 0
    existing_pairs: set[tuple[str, str]] = set()
    for r in refs:
        if r.target_sheet_key and r.target_sheet_key in key_to_sheet:
            r.target_sheet_id = key_to_sheet[r.target_sheet_key]
            r.status = "resolved"
            resolved += 1
        elif r.reference_type in ("assembly_schedule_to_spec", "manufacturer_detail_ref"):
            r.status = "resolved"
            resolved += 1
        else:
            r.status = "pending"
        if r.target_sheet_id:
            existing_pairs.add((r.source_sheet_id, r.target_sheet_id))

    # Discipline-level cross-sheet pairing when primary roof plans link to elevations/sections/details
    roof_plans = active_by_type.get("Roof Plan", []) + active_by_type.get("Roof Framing Plan", [])
    supporting = (
        active_by_type.get("Building Elevation", [])
        + active_by_type.get("Building Section", [])
        + active_by_type.get("Roof Assembly Schedule", [])
    )
    if roof_plans and supporting:
        primary_meta, primary_sheet = roof_plans[0]
        pnum = primary_meta.drawing_number or primary_sheet.number or f"P-{primary_sheet.page_index + 1}"
        for tmeta, ts in supporting:
            if (primary_sheet.id, ts.id) in existing_pairs:
                continue
            tnum = tmeta.drawing_number or ts.number or f"P-{ts.page_index + 1}"
            ref_type = "roof_plan_to_assembly_schedule" if tmeta.detected_page_type == "Roof Assembly Schedule" else "roof_plan_to_section"
            db.add(RoofingSheetReference(
                project_id=project_id,
                file_id=primary_sheet.file_id,
                source_sheet_id=primary_sheet.id,
                source_page_number=primary_sheet.page_index + 1,
                reference_type=ref_type,
                reference_label=f"INFERRED->{tnum}"[:128],
                target_drawing_number=tnum,
                target_sheet_key=normalize_sheet_key(tnum),
                target_sheet_id=ts.id,
                status="resolved",
                evidence_text=f"Cross-sheet discipline link from {pnum} to {tmeta.detected_page_type} {tnum} ({tmeta.extracted_title or ts.title or ''})"[0:500],
                confidence=0.72,
            ))
            existing_pairs.add((primary_sheet.id, ts.id))
            resolved += 1

    # Link Roof Details that explicitly share roofing entities (parapet/flashing/curb/drain) with Roof Plans
    details = active_by_type.get("Roof Detail", [])
    if roof_plans and details:
        primary_meta, primary_sheet = roof_plans[0]
        pnum = primary_meta.drawing_number or primary_sheet.number or f"P-{primary_sheet.page_index + 1}"
        detail_ids = [ts.id for _, ts in details]
        det_ents = (
            db.query(RoofingExtractedEntity.sheet_id, RoofingExtractedEntity.entity_type)
            .filter(RoofingExtractedEntity.project_id == project_id, RoofingExtractedEntity.sheet_id.in_(detail_ids))
            .all()
        )
        roof_signal_sheets = {
            sid for sid, etype in det_ents
            if etype in ("parapet_height", "flashing_height", "roof_drain", "overflow_drain", "scupper", "roofing_term", "membrane_type", "roof_slope")
        }
        for tmeta, ts in details:
            if ts.id not in roof_signal_sheets or (primary_sheet.id, ts.id) in existing_pairs:
                continue
            tnum = tmeta.drawing_number or ts.number or f"P-{ts.page_index + 1}"
            db.add(RoofingSheetReference(
                project_id=project_id,
                file_id=primary_sheet.file_id,
                source_sheet_id=primary_sheet.id,
                source_page_number=primary_sheet.page_index + 1,
                reference_type="roof_plan_to_detail",
                reference_label=f"INFERRED->{tnum}"[:128],
                target_drawing_number=tnum,
                target_sheet_key=normalize_sheet_key(tnum),
                target_sheet_id=ts.id,
                status="resolved",
                evidence_text=f"Cross-sheet roof detail match from {pnum} to {tnum} ({tmeta.extracted_title or ts.title or ''})"[0:500],
                confidence=0.68,
            ))
            existing_pairs.add((primary_sheet.id, ts.id))
            resolved += 1

    db.flush()
    return resolved


def upsert_sheet_entities_and_refs(
    db: Session,
    *,
    sheet: Sheet,
    entities: list[dict],
    references: list[dict],
    source_filter: str | None = None,
) -> None:
    if source_filter:
        db.query(RoofingExtractedEntity).filter(
            RoofingExtractedEntity.sheet_id == sheet.id,
            RoofingExtractedEntity.source_type == source_filter,
        ).delete(synchronize_session=False)
    else:
        db.query(RoofingExtractedEntity).filter(RoofingExtractedEntity.sheet_id == sheet.id).delete(synchronize_session=False)
        db.query(RoofingSheetReference).filter(RoofingSheetReference.source_sheet_id == sheet.id).delete(synchronize_session=False)

    for ent in entities:
        db.add(RoofingExtractedEntity(
            project_id=sheet.project_id,
            file_id=sheet.file_id,
            sheet_id=sheet.id,
            page_number=sheet.page_index + 1,
            category=ent["category"],
            entity_type=ent["entity_type"],
            label=ent["label"][:255],
            normalized_value=str(ent.get("normalized_value") or "")[:255],
            raw_text=str(ent.get("raw_text") or "")[:1000],
            bbox=ent.get("bbox"),
            source_type=ent.get("source_type") or "pdf_text",
            confidence=float(ent.get("confidence") or 0.7),
            verified=bool(ent.get("verified", False)),
            details=ent.get("details"),
        ))

    if not source_filter:
        for ref in references:
            db.add(RoofingSheetReference(
                project_id=sheet.project_id,
                file_id=sheet.file_id,
                source_sheet_id=sheet.id,
                source_page_number=sheet.page_index + 1,
                reference_type=ref["reference_type"],
                reference_label=ref["reference_label"][:128],
                target_drawing_number=ref.get("target_drawing_number"),
                target_sheet_key=ref.get("target_sheet_key"),
                status="pending",
                evidence_text=str(ref.get("evidence_text") or "")[:500],
                bbox=ref.get("bbox"),
                confidence=float(ref.get("confidence") or 0.7),
            ))
    db.flush()


def sync_project_intelligence_issues(db: Session, project_id: str) -> None:
    """Create persistent open RoofingReviewIssue records for unresolved classification, missing pitch/scale, conflicting scale/elevations, or unlinked details."""
    metas = db.query(RoofingSheetMeta, Sheet).join(Sheet, RoofingSheetMeta.sheet_id == Sheet.id).filter(RoofingSheetMeta.project_id == project_id).all()
    ents = db.query(RoofingExtractedEntity).filter(RoofingExtractedEntity.project_id == project_id).all()
    refs = db.query(RoofingSheetReference).filter(RoofingSheetReference.project_id == project_id, RoofingSheetReference.status == "resolved").all()
    referenced_targets = {r.target_sheet_id for r in refs if r.target_sheet_id}

    open_issues = (
        db.query(RoofingReviewIssue)
        .filter(
            RoofingReviewIssue.project_id == project_id,
            RoofingReviewIssue.status == "open",
            RoofingReviewIssue.issue_type.in_([
                "missing_scale", "missing_pitch", "unclassified_sheet",
                "conflicting_scale", "unlinked_detail", "conflicting_elevation",
            ]),
        )
        .all()
    )
    meta_by_sheet = {sheet.id: (meta, sheet) for meta, sheet in metas}
    existing_keys: set[tuple[str, str | None]] = set()
    for issue in open_issues:
        ms = meta_by_sheet.get(issue.sheet_id or "")
        if issue.issue_type == "missing_scale" and ms is not None:
            m, s = ms
            is_rp = m.detected_page_type in ("Roof Plan", "Roof Framing Plan", "Roof Demolition Plan", "Roof Drainage Plan")
            if s.pixels_per_foot or not is_rp or m.is_superseded:
                issue.status = "resolved"
                issue.resolved_at = datetime.now(timezone.utc)
                continue
        if issue.issue_type == "unlinked_detail" and issue.sheet_id in referenced_targets:
            issue.status = "resolved"
            issue.resolved_at = datetime.now(timezone.utc)
            continue
        existing_keys.add((issue.issue_type, issue.sheet_id))

    level_elevs: dict[str, list[tuple[str, float, str]]] = {}
    for meta, sheet in metas:
        if meta.is_superseded:
            continue
        dnum = meta.drawing_number or sheet.number or f"Page {sheet.page_index + 1}"
        is_roof_plan = meta.detected_page_type in ("Roof Plan", "Roof Framing Plan", "Roof Demolition Plan", "Roof Drainage Plan")
        sheet_ents = [e for e in ents if e.sheet_id == sheet.id]
        if is_roof_plan and not sheet.pixels_per_foot and ("missing_scale", sheet.id) not in existing_keys:
            db.add(RoofingReviewIssue(
                project_id=project_id,
                sheet_id=sheet.id,
                issue_type="missing_scale",
                severity="error",
                title=f"Missing scale on {dnum}",
                description="Roof drawing does not have a verified scale (`pixels_per_foot`).",
                required_action="Verify printed scale or calibrate 2 points on this sheet before finalizing quantities.",
                source_evidence={"sheet_id": sheet.id},
            ))
        sv = sheet.scale_verification or {}
        if is_roof_plan and sv.get("method") == "unresolved" and len(sv.get("labels") or []) > 1 and ("conflicting_scale", sheet.id) not in existing_keys:
            db.add(RoofingReviewIssue(
                project_id=project_id,
                sheet_id=sheet.id,
                issue_type="conflicting_scale",
                severity="warning",
                title=f"Multiple / conflicting scales on {dnum}",
                description=f"Sheet contains multiple scale labels ({', '.join(sv.get('labels') or [])[:120]}).",
                required_action="Verify the active roof-plan viewport scale or calibrate directly.",
                source_evidence={"sheet_id": sheet.id, "labels": sv.get("labels") or []},
            ))
        has_pitch = bool(meta.default_pitch or any(e.entity_type in ("roof_slope", "rise_run") for e in sheet_ents))
        if is_roof_plan and meta.roof_system in ("pitched", "mixed") and not has_pitch and ("missing_pitch", sheet.id) not in existing_keys:
            db.add(RoofingReviewIssue(
                project_id=project_id,
                sheet_id=sheet.id,
                issue_type="missing_pitch",
                severity="warning",
                title=f"No explicit pitch detected on {dnum}",
                description="Pitched roof plan has no verified rise:run pitch; estimator must assign pitch per roof plane.",
                required_action="Assign explicit pitch (e.g., 6:12) on each roof plane.",
                source_evidence={"sheet_id": sheet.id},
            ))
        if meta.detected_page_type == "Roof Detail" and sheet.id not in referenced_targets and ("unlinked_detail", sheet.id) not in existing_keys:
            db.add(RoofingReviewIssue(
                project_id=project_id,
                sheet_id=sheet.id,
                issue_type="unlinked_detail",
                severity="info",
                title=f"Unlinked roof detail sheet {dnum}",
                description="Detail sheet has no resolved cross-sheet callout or matched roofing detail keywords linking it to a roof plan.",
                required_action="Verify whether this detail applies to a roof assembly or resolve sheet reference.",
                source_evidence={"sheet_id": sheet.id},
            ))
        for e in sheet_ents:
            if e.entity_type == "roof_level" and isinstance((e.details or {}).get("elevation_ft"), (int, float)):
                lname = str(e.normalized_value or e.label).strip().upper()
                level_elevs.setdefault(lname, []).append((sheet.id, float(e.details["elevation_ft"]), dnum))

    for lname, hits in level_elevs.items():
        vals = {round(v, 2) for _, v, _ in hits}
        if len(vals) > 1 and (max(vals) - min(vals)) > 1.0:
            first_sid = hits[0][0]
            if ("conflicting_elevation", first_sid) not in existing_keys:
                summary = ", ".join(f"{dn}: {v:.2f}ft" for _, v, dn in hits[:4])
                db.add(RoofingReviewIssue(
                    project_id=project_id,
                    sheet_id=first_sid,
                    issue_type="conflicting_elevation",
                    severity="warning",
                    title=f"Conflicting elevation datum for {lname}",
                    description=f"Extracted elevations for {lname} disagree across sheets ({summary}).",
                    required_action="Verify roof datum elevation in sections/elevations and confirm Roof Level height.",
                    source_evidence={"level_name": lname, "values": summary},
                ))
    db.flush()


def analyze_sheet_intelligence(
    db: Session,
    *,
    sheet: Sheet,
    use_ai: bool = True,
    actor_email: str = "system",
) -> dict[str, Any]:
    """Run deterministic + optional Jev/Gemini document intelligence on a single shared Sheet."""
    pf = db.get(PlanFile, sheet.file_id) if sheet.file_id else None
    doc_cache: dict[str, Any] = {}
    lines: list[dict] = []
    if pf and pf.path and os.path.exists(pf.path):
        try:
            lines = sheet_lines(sheet, pf.path, doc_cache)
        finally:
            for d in doc_cache.values():
                try:
                    d.close()
                except Exception:
                    pass

    meta = db.get(RoofingSheetMeta, sheet.id)
    page_cat = meta.detected_page_type if meta else "Other / Unknown"
    dnum = (meta.drawing_number if meta else "") or sheet.number or ""
    cross_ctx, _ = build_cross_sheet_context_digest(db, sheet.project_id, sheet.id)

    det_ents, det_refs = extract_roofing_entities_and_refs(lines, source_type="pdf_text", page_category=page_cat)
    upsert_sheet_entities_and_refs(db, sheet=sheet, entities=det_ents, references=det_refs)

    ai_status = "skipped"
    ai_error: str | None = None
    ai_error_code: str | None = None
    ai_ents_added: list[dict] = []

    if use_ai:
        if settings.ai_mock:
            ai_status = "disabled_mock"
        elif not (jev_configured() or gemini_configured()):
            ai_status = "unconfigured"
        else:
            try:
                ai_ents, ai_meta = extract_roof_intelligence_with_ai(
                    sheet.image_path,
                    lines,
                    page_category=page_cat,
                    drawing_number=dnum,
                    page_number=sheet.page_index + 1,
                    cross_sheet_context=cross_ctx,
                    raise_on_error=True,
                )
                if page_cat in ("Roof Assembly Schedule", "Roof Plan", "Roof Detail", "Roofing Specification") and gemini_configured():
                    asm_ents, _, _ = extract_roof_assemblies_with_ai(
                        sheet.image_path,
                        lines,
                        page_category=page_cat,
                        drawing_number=dnum,
                        page_number=sheet.page_index + 1,
                        cross_sheet_context=cross_ctx,
                        raise_on_error=False,
                    )
                    ai_ents.extend(asm_ents)
                upsert_sheet_entities_and_refs(db, sheet=sheet, entities=ai_ents, references=[], source_filter="ai")
                ai_ents_added = ai_ents
                ai_status = ai_meta.get("status", "ok")
            except (llm.AIError, TimeoutError) as exc:
                ai_status, ai_error_code = classify_ai_error(exc)
                ai_error = f"[{ai_error_code}] {exc}"[:800]
                db.add(RoofingReviewIssue(
                    project_id=sheet.project_id,
                    sheet_id=sheet.id,
                    issue_type="ai_provider_error",
                    severity="warning",
                    title=f"AI analysis failed ({ai_error_code}) on {dnum or f'Page {sheet.page_index + 1}'}",
                    description=ai_error,
                    required_action="Check AI provider credentials/credits or rely on deterministic extraction and manual verification.",
                    source_evidence={"code": ai_error_code, "sheet_id": sheet.id},
                ))

    resolve_project_references(db, sheet.project_id)
    apply_revision_precedence(db, sheet.project_id)
    sync_project_intelligence_issues(db, sheet.project_id)
    record_audit_event(
        db,
        project_id=sheet.project_id,
        entity_type="sheet",
        entity_id=sheet.id,
        action="analyze_sheet_intelligence",
        actor_email=actor_email,
        after_state={"ai_status": ai_status, "deterministic_count": len(det_ents), "ai_count": len(ai_ents_added)},
    )
    sync_open_questions(db, sheet.project_id)
    db.flush()
    return {
        "sheet_id": sheet.id,
        "deterministic_entities": len(det_ents),
        "references": len(det_refs),
        "ai_entities": len(ai_ents_added),
        "ai_status": ai_status,
        "ai_error": ai_error,
        "ai_error_code": ai_error_code,
    }
