"""Roofing OCR/text entity extraction and cross-sheet reference detection.

Extracts only explicitly printed or spatially aligned drawing evidence from PDF text or OCR lines:
- A. Roof system classification signal (pitched vs flat/low-slope)
- B. Roof geometry & heights (slopes, rise/run, dimensions, levels, elevations, parapet & flashing heights, overhangs)
- C. Roofing assemblies, insulation & membranes (assembly IDs, materials, thicknesses, R-values, layer stacks, attachments)
- D. Drainage & rooftop equipment (drains, overflow drains, scuppers, HVAC units, curbs, skylights, hatches, penetrations)
- E. Demolition & existing-to-remain scope (tear-off, remove existing, existing-to-remain / E.T.R.)
- F. Manufacturers, products, coverage rates & cross-sheet references (plans -> details, sections, schedules, specs)
"""

from __future__ import annotations

import math
import re
from unicodedata import normalize

# B. Required Roofing terminology dictionary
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
]

# Geometry & Height patterns
_SLOPE_RE = re.compile(
    r"\bSLOPE\s*[:=]?\s*(?:\d+(?:-\d+)?/\d+\s*[\"”]?\s*(?:/|PER)\s*(?:FT|FOOT|1'-0\"?)|\d+(?:\.\d+)?%|\d+\s*[:/]\s*12)",
    re.I,
)
_BARE_SLOPE_RE = re.compile(r"^\s*(?:SLOPE(?:\s+TO\s+DRAIN)?|CRICKET\s+SLOPE)\s*$", re.I)
_RISE_RUN_RE = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?)\s*(?:[:/])\s*12\b|\b(\d/\d{1,2})\s*[\"”]?\s*(?:/|PER)\s*(?:1'-0\"?|FT|FOOT)\b",
    re.I,
)
_DIM_RE = re.compile(r"\b(\d{1,3})'\s*-?\s*(\d{1,2})(?:\s+(\d/\d))?\"|\b(\d{1,3}(?:\.\d+)?)\s*(?:FT|FEET)\b", re.I)
_INCHES_RE = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*(?:\"|IN\.?|INCH(?:ES)?)\b", re.I)
_ROOF_LEVEL_RE = re.compile(
    r"\b(?:HIGH\s+ROOF|LOW\s+ROOF|MAIN\s+ROOF|UPPER\s+ROOF|LOWER\s+ROOF|PENTHOUSE\s+ROOF|BULKHEAD\s+ROOF|ROOF\s+DECK|T\.?O\.?\s*(?:ROOF|PARAPET))\b",
    re.I,
)
_DATUM_LABEL_RE = re.compile(r"^(?:ROOF|PARAPET|BULKHEAD|HIGH\s+ROOF|LOW\s+ROOF|MAIN\s+ROOF|T\.?O\.?\s*PARAPET)$", re.I)
_ELEVATION_RE = re.compile(r"\b(?:EL\.?|ELEV\.?)\s*[=:]?\s*([+-]?\s*\d{1,4}(?:\.\d+)?)'?(?:-\d{1,2}\")?", re.I)
_PARAPET_INLINE_RE = re.compile(
    r"\bPARAPET(?:\s+WALL)?\s*(?:HT\.?|HEIGHT|=|:)?\s*(\d{1,2}'\s*-?\s*\d{1,2}\"?|\d{1,2}(?:\.\d+)?\s*(?:'|FT|\"|IN\.?))\b|"
    r"\b(\d{1,2}'\s*-?\s*\d{1,2}\"?|\d{1,2}\s*\")\s*(?:HIGH\s+)?PARAPET\b",
    re.I,
)
_FLASHING_HT_RE = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?)\s*(?:\"|IN\.?)\s*(?:MIN(?:IMUM)?\.?\s+)?(?:BASE\s+|COUNTER\s*|QUICKSEAM\s+|CURB\s+)?FLASHING\b|"
    r"\bFLASHING\s*(?:HT\.?|HEIGHT|=|:)\s*(\d{1,2}'\s*-?\s*\d{1,2}\"?|\d{1,2}(?:\.\d+)?\s*(?:\"|IN\.?))\b|"
    r"\b(\d{1,2}\")\s*(?:\(\d+\s*mm\)\s*)?QUICKSEAM\s+(?:FORMFLASH|FLASHING)\b",
    re.I,
)
_OVERHANG_RE = re.compile(r"\b(?:OVERHANG|EAVE\s+PROJECTION|SOFFIT\s+WIDTH)\b", re.I)
_BOUNDARY_RE = re.compile(r"\b(?:ROOF\s+EDGE|ROOF\s+PERIMETER|DRIP\s+EDGE|EXPANSION\s+JOINT|GRAVEL\s+STOP|COPING\s+ALL\s+AROUND)\b", re.I)

# Drainage & Equipment patterns
_OVERFLOW_DRAIN_RE = re.compile(r"\bOVERFLOW\s+(?:ROOF\s+)?DRAINS?\b|\bOFD[-\s]?\d*\b", re.I)
_ROOF_DRAIN_RE = re.compile(r"\b(?:PRIMARY\s+)?ROOF\s+DRAINS?\b|\bRD[-\s]?\d+\b", re.I)
_SCUPPER_RE = re.compile(r"\b(?:OVERFLOW\s+)?SCUPPERS?\b", re.I)
_HVAC_RE = re.compile(r"\b(?:HVAC\s+UNITS?|RTU[-\s]?\d*|ROOFTOP\s+UNIT|AIR\s+HANDLER|EXHAUST\s+FAN|CONDENSING\s+UNIT|MECHANICAL\s+UNIT|CRUSH\s+UNDER\s+AC)\b", re.I)
_CURB_RE = re.compile(r"\b(?:ROOF\s+CURB|EQUIPMENT\s+CURB|HVAC\s+CURB|CURB\s+FLASHING)\b", re.I)
_SKYLIGHT_HATCH_RE = re.compile(r"\b(?:\d{1,2}'-\d{1,2}\"\s*x\s*\d{1,2}'-\d{1,2}\"\s*)?(?:SKYLIGHTS?|ROOF\s+HATCH(?:ES)?|BULKHEAD\s+ROOF)\b", re.I)
_PENETRATION_RE = re.compile(r"\b(?:PIPE\s+(?:BOOT|FLASHING)|CONDUIT\s+FLASHING|PITCH\s+POCKET|PENETRATION\s+POCKET|PLUMBING\s+VENT|ROOF\s+VENT|VENT\s+STACK|STACK\s+FLASHING)\b", re.I)

# Demolition & Existing-to-Remain patterns
_DEMO_RE = re.compile(
    r"\b(?:REMOVE\s+(?:ALL\s+)?EXISTING(?:\s+\w+){0,3}|TEAR[\s-]*OFF(?:\s+EXISTING)?|DEMO(?:LITION)?\s+ROOF|RE-ROOF\s+APPLICATIONS?)\b",
    re.I,
)
_EXISTING_REMAIN_RE = re.compile(
    r"\b(?:EXISTING\s+(?:ROOF|MEMBRANE|DECK|EQUIPMENT)\s+TO\s+REMAIN|EXISTING\s+TO\s+REMAIN|E\.T\.R\.|PROTECT\s+EXISTING)\b",
    re.I,
)

# Roof system classification signals
_FLAT_SYSTEM_SIGNALS = re.compile(
    r"\b(?:TPO|EPDM|PVC|RUBBERGARD|BUILT[\s-]+UP|MODIFIED\s+BITUMEN|PARAPET|COPING|ROOF\s+DRAIN|SCUPPER|TAPERED\s+ISO|1/4\"\s*/\s*1'-0\"|1/8\"\s*/\s*1'-0\")\b",
    re.I,
)
_PITCHED_SYSTEM_SIGNALS = re.compile(
    r"\b(?:ASPHALT\s+SHINGLES?|ARCHITECTURAL\s+SHINGLES?|3-TAB|STANDING\s+SEAM|HIP\s+ROOF|GABLE|RAKE\s+EDGE|EAVE\s+EDGE|RIDGE\s+VENT|UNDERLAYMENT|ICE\s*(?:&|AND)\s*WATER|RAFTER|ROOF\s+TRUSS)\b",
    re.I,
)

# Assembly & Spec patterns
_ASSEMBLY_ID_RE = re.compile(
    r"\b(?:ROOF\s+(?:TYPE|ASSEMBLY|SYSTEM)|ASSEMBLY|SYSTEM)\s*[-:#]?\s*([A-Z]{1,3}[-.]?\d{1,2}[A-Z]?)\b|"
    r"^((?:RA|RT|RS|RM)[-.]?\d{1,2}[A-Z]?)\b",
    re.I,
)
_MEMBRANE_RE = re.compile(
    r"\b(?:RUBBERGARD\s+EPDM(?:\s+MEMBRANE)?|\d{2,3}\s*MIL\s+(?:TPO|EPDM|PVC)(?:\s+MEMBRANE)?|(?:TPO|EPDM|PVC)\s+MEMBRANE|ASPHALT\s+SHINGLES?|STANDING\s+SEAM\s+METAL|MODIFIED\s+BITUMEN)\b",
    re.I,
)
_THICKNESS_RE = re.compile(
    r"\b(\d{2,3}\s*MIL)\b|\b(\d+(?:\.\d+)?\s*(?:IN\.?|\"|INCH(?:ES)?))\s+(?:POLYISO|ISO|INSULATION|COVER\s*BOARD|MEMBRANE|GYPSUM|XPS|EPS)\b|"
    r"\b(R-\d{1,2}(?:\.\d+)?)\b",
    re.I,
)
_COVER_BOARD_RE = re.compile(r"\b(?:DENSDECK(?:\s+PRIME)?|SECUROCK|\d+(?:/\d)?\"?\s*COVER\s*BOARD|COVERBOARD)\b", re.I)
_VAPOR_BARRIER_RE = re.compile(r"\b(?:VAPOR\s+(?:BARRIER|RETARDER)|ICE\s*(?:&|AND)\s*WATER\s+SHIELD)\b", re.I)
_ATTACHMENT_RE = re.compile(
    r"\b(?:MECHANICALLY\s+ATTACHED|FULLY\s+ADHERED|MEMBRANE\s+ADHESIVE|BALLASTED|INDUCTION\s+WELDED|HOT\s+MOPPED|TORCH\s+APPLIED|COLD\s+ADHESIVE|FASTENED\s+AT\s+\d+\"\s*O\.?C\.?)\b",
    re.I,
)
_MANUFACTURER_RE = re.compile(
    r"\b(?:CARLISLE|FIRESTONE|HOLCIM|ELEVATE|GAF|JOHNS\s+MANVILLE|SIKA\s+SARNAFIL|SARNAFIL|SOPREMA|VERSICO|TREMCO|GARLAND|CERTAINTEED|OWENS\s+CORNING|MULE-HIDE|IKO|TAMKO|MBCI|BERRIDGE|QUICKSEAM|SURE-WELD)\b",
    re.I,
)
_COVERAGE_RE = re.compile(
    r"\b(?:\d+(?:\.\d+)?\s*(?:SQ\.?\s*FT|SF)\s*/\s*(?:ROLL|BUNDLE|SQUARE|GAL|PAIL|SHEET)|\d+\s+FASTENERS?\s*/\s*BOARD|\d+\s*(?:SQ|SQUARES))\b",
    re.I,
)
_REVISION_RE = re.compile(r"\b(?:REV(?:ISION)?\.?\s*([A-Z0-9]{1,6})|ADDENDUM\s*#?\s*([A-Z0-9]{1,4})|ASI\s*#?\s*(\d{1,4}))\b", re.I)

# Cross-sheet & Detail Reference patterns
_DETAIL_CALLOUT_RE = re.compile(
    r"(?:DETAIL\s+|DET\.?\s+|SEE\s+)?(\d{1,2}[A-Z]?)\s*/\s*([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d+)?[A-Z]?)\b",
    re.I,
)
_SECTION_CALLOUT_RE = re.compile(
    r"(?:SECTION\s+|SEC\.?\s+)([A-Z0-9]{1,3})\s*/\s*([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d+)?[A-Z]?)\b",
    re.I,
)
_SEE_SHEET_RE = re.compile(
    r"\b(?:SEE|REFER\s+TO|PER)\s+(?:SHEET|DWG\.?|DRAWING|DETAIL)?\s*([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d+)?[A-Z]?)\b",
    re.I,
)
_MFR_DETAIL_RE = re.compile(r"\b(?:REFER\s+TO\s+|DETAIL\s+)((?:LS|BT|D|U|W|P)-\d{1,2})\b", re.I)
_SPEC_REF_RE = re.compile(r"\b(?:SPEC(?:IFICATION)?\s+(?:SECTION\s+)?|SECTION\s+)(07\s*\d{2}\s*\d{2}(?:\.\d+)?)\b", re.I)

# Building/Zoning Code citations that are NOT drawing sheet numbers
_CODE_PREFIX_RE = re.compile(r"^(?:ZR|BC|FC|MC|PC|EC|IBC|IRC|ASTM|UL|FM|NFPA|ASCE|ANSI|ACI|AISC)\d*", re.I)
_MFR_DETAIL_CODE_RE = re.compile(r"^(?:LS|BT|D|U|W|P)-\d{1,2}$", re.I)


def normalize_sheet_key(value: str | None) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", normalize("NFKC", value or "")).upper()
    return re.sub(r"^([A-Z]+\d+)0+$", r"\1", cleaned) if "." in (value or "") else cleaned


def parse_ft_in(text: str | None) -> float | None:
    """Convert architectural feet-inches or inches text into decimal feet. Returns None if unparseable."""
    if not text:
        return None
    s = " ".join(text.strip().split())
    m_ftin = re.search(r"([+-]?\d{1,4})'\s*-?\s*(\d{1,2})(?:\s+(\d)/(\d))?\s*\"?", s)
    if m_ftin:
        sign = -1.0 if m_ftin.group(1).startswith("-") else 1.0
        feet = abs(float(m_ftin.group(1)))
        inches = float(m_ftin.group(2))
        if m_ftin.group(3) and m_ftin.group(4):
            inches += float(m_ftin.group(3)) / float(m_ftin.group(4))
        return round(sign * (feet + inches / 12.0), 4)
    m_dec_ft = re.search(r"([+-]?\d{1,4}(?:\.\d+)?)\s*(?:'|FT|FEET)(?=$|\s|[,;.)])", s, re.I)
    if m_dec_ft:
        return round(float(m_dec_ft.group(1)), 4)
    m_in = re.search(r"(\d{1,3}(?:\.\d+)?)\s*(?:\"|IN\.?|INCH(?:ES)?)(?=$|\s|[,;.)])", s, re.I)
    if m_in:
        return round(float(m_in.group(1)) / 12.0, 4)
    return None


def extract_revision_identifier(lines: list[dict], pdf_metadata: dict | None = None) -> str:
    """Extract an explicitly printed revision identifier from title block/page lines or PDF metadata."""
    for line in lines:
        text = " ".join(str(line.get("text") or "").split())
        if not text or len(text) > 80:
            continue
        match = _REVISION_RE.search(text)
        if match:
            token = next((g for g in match.groups() if g), "")
            if token:
                return f"REV {token.upper()}" if "REV" in match.group(0).upper() else match.group(0).upper()[:64]
    if pdf_metadata:
        subject = str(pdf_metadata.get("subject") or "")
        match = _REVISION_RE.search(subject)
        if match:
            return match.group(0).upper()[:64]
    return ""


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
        "normalized_value": normalized_value[:300],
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
    """Pair nearby elevation datums (e.g., ROOF EL.52.37' + PARAPET EL.55.87') on sections/elevations."""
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
        dx_best = None
        best_dist = 1e9
        for e in elevs:
            dy = abs(d["center"][1] - e["center"][1])
            dx = abs(d["center"][0] - e["center"][0])
            if dy <= 60.0 and dx <= 280.0:
                dist = dx + dy * 2.0
                if dist < best_dist:
                    best_dist = dist
                    dx_best = e
        if dx_best:
            paired_levels.append({**d, "elevation_ft": dx_best["value"], "elevation_raw": dx_best["raw"]})
            _add_entity(
                entities, seen_entities,
                category="geometry",
                entity_type="roof_level",
                label=f"{d['label']} ({dx_best['raw']})",
                normalized_value=d["label"],
                raw_text=f"{d['raw']} {dx_best['raw']}",
                source_type=source_type,
                confidence=base_conf - 0.03,
                bbox=d["box"],
                details={"level_name": d["label"], "elevation_ft": dx_best["value"], "elevation_text": dx_best["raw"]},
                allow_multiple_spatial=True,
            )

    # Derive parapet height = PARAPET elevation minus ROOF elevation in the same vertical datum column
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


def extract_roofing_entities_and_refs(
    lines: list[dict],
    *,
    source_type: str = "pdf_text",
    page_category: str = "Other / Unknown",
) -> tuple[list[dict], list[dict]]:
    """Extract grounded roofing entities and outbound references from one page's text/OCR lines."""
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

        # Track roof system signals
        for m in _PITCHED_SYSTEM_SIGNALS.finditer(raw):
            sig = m.group(0).strip().upper()
            if sig not in pitched_hits:
                pitched_hits.append(sig)
        for m in _FLAT_SYSTEM_SIGNALS.finditer(raw):
            sig = m.group(0).strip().upper()
            if sig not in flat_hits:
                flat_hits.append(sig)

        # --- A. Roof geometry & heights ---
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
                confidence=base_conf - 0.03, bbox=bbox,
            )
            # Numeric rise/run > 2:12 signals pitched
            num_m = re.match(r"(\d{1,2}(?:\.\d+)?)\s*[:/]\s*12", val)
            if num_m and float(num_m.group(1)) >= 3.0 and val.upper() not in pitched_hits:
                pitched_hits.append(val.upper())

        if _ROOF_LEVEL_RE.search(raw):
            val = _ROOF_LEVEL_RE.search(raw).group(0).strip()
            lvl_details: dict = {"level_name": val.upper()}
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
                confidence=base_conf, bbox=bbox, details=lvl_details,
                allow_multiple_spatial=True,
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
                confidence=base_conf, bbox=bbox,
                details={"elevation_ft": el_num} if el_num is not None else {},
            )

        pm = _PARAPET_INLINE_RE.search(raw)
        if pm:
            pval = next((g for g in pm.groups() if g), "").strip()
            h_ft = parse_ft_in(pval)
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
                raw_text=raw, source_type=source_type, confidence=base_conf - 0.05, bbox=bbox,
            )
        elif _BOUNDARY_RE.search(raw):
            val = _BOUNDARY_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_boundary", label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf - 0.05, bbox=bbox,
            )
        if ("ROOF" in upper or "PARAPET" in upper or "SLOPE" in upper) and _DIM_RE.search(raw):
            dim_val = _DIM_RE.search(raw).group(0).strip()
            _add_entity(
                entities, seen_entities,
                category="geometry", entity_type="roof_dimension", label=dim_val,
                normalized_value=dim_val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf - 0.06, bbox=bbox,
            )

        # --- D. Drainage (distinct drains, overflow drains, scuppers) ---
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

        # --- D2. HVAC equipment, curbs, skylights, penetrations ---
        if _HVAC_RE.search(raw):
            hm = _HVAC_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="equipment", entity_type="hvac_equipment", label=hm.group(0).strip(),
                normalized_value=hm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )
        if _CURB_RE.search(raw):
            cm = _CURB_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="equipment", entity_type="roof_curb", label=cm.group(0).strip(),
                normalized_value=cm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )
        if _SKYLIGHT_HATCH_RE.search(raw):
            km = _SKYLIGHT_HATCH_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="equipment", entity_type="skylight_hatch", label=km.group(0).strip(),
                normalized_value=km.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )
        if _PENETRATION_RE.search(raw):
            pm2 = _PENETRATION_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="equipment", entity_type="roof_penetration", label=pm2.group(0).strip(),
                normalized_value=pm2.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox, allow_multiple_spatial=True,
            )

        # --- E. Demolition & Existing-to-Remain scope ---
        if _DEMO_RE.search(raw):
            dm2 = _DEMO_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="demolition", entity_type="demo_scope", label=dm2.group(0).strip(),
                normalized_value=dm2.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf - 0.03, bbox=bbox, details={"scope": "demo"},
            )
        if _EXISTING_REMAIN_RE.search(raw):
            em2 = _EXISTING_REMAIN_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="demolition", entity_type="existing_to_remain", label=em2.group(0).strip(),
                normalized_value=em2.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf - 0.03, bbox=bbox, details={"scope": "existing_to_remain"},
            )

        # --- B. Roofing terminology ---
        for term, pattern in TERMINOLOGY_PATTERNS:
            if pattern.search(raw):
                _add_entity(
                    entities, seen_entities,
                    category="terminology", entity_type="roofing_term", label=term,
                    normalized_value=term.upper(), raw_text=raw, source_type=source_type,
                    confidence=base_conf, bbox=bbox,
                )

        # --- C. Roofing assembly & spec details ---
        asm_match = _ASSEMBLY_ID_RE.search(raw)
        if asm_match:
            ident = next((g for g in asm_match.groups() if g), "").strip().upper()
            if ident:
                _add_entity(
                    entities, seen_entities,
                    category="assembly", entity_type="assembly_id", label=f"Assembly {ident}",
                    normalized_value=ident, raw_text=raw, source_type=source_type,
                    confidence=base_conf, bbox=bbox,
                )
        if _MEMBRANE_RE.search(raw):
            mm = _MEMBRANE_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="membrane_type", label=mm.group(0).strip(),
                normalized_value=mm.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _COVER_BOARD_RE.search(raw):
            cb = _COVER_BOARD_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="cover_board", label=cb.group(0).strip(),
                normalized_value=cb.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _VAPOR_BARRIER_RE.search(raw):
            vb = _VAPOR_BARRIER_RE.search(raw)
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="vapor_barrier", label=vb.group(0).strip(),
                normalized_value=vb.group(0).strip().upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        for m in _THICKNESS_RE.finditer(raw):
            val = next((g for g in m.groups() if g), m.group(0)).strip()
            etype = "insulation_spec" if upper.startswith("R-") or val.upper().startswith("R-") else "material_thickness"
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type=etype, label=val,
                normalized_value=val.upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf, bbox=bbox,
            )
        if _ATTACHMENT_RE.search(raw):
            val = _ATTACHMENT_RE.search(raw).group(0).strip()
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
                confidence=base_conf - 0.05, bbox=bbox,
            )
        if any(k in upper for k in ("POLYISO", "TPO", "EPDM", "PVC", "COVER BOARD", "VAPOR", "MODIFIED BITUMEN", "SHINGLE")) and (
            "+" in raw or "/" in raw or "OVER" in upper
        ):
            _add_entity(
                entities, seen_entities,
                category="assembly", entity_type="layer_sequence", label=raw[:120],
                normalized_value=raw[:200].upper(), raw_text=raw, source_type=source_type,
                confidence=base_conf - 0.05, bbox=bbox,
            )

        # --- F. Cross-sheet & assembly references ---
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
                    "confidence": base_conf - 0.05,
                })

        for m in _MFR_DETAIL_RE.finditer(raw):
            det_code = m.group(1).upper()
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

    # Spatial pairing across nearby lines (roof level datums & parapet height derivation)
    _extract_spatial_levels_and_parapets(lines, entities, seen_entities, source_type, base_conf)

    # Infer explicit roof system classification signal (never on generic floor plans without roofing evidence)
    roof_sys: str | None = None
    if pitched_hits and flat_hits:
        roof_sys = "mixed"
    elif pitched_hits:
        roof_sys = "pitched"
    elif flat_hits and (
        page_category in ("Roof Plan", "Roof Detail", "Roof Assembly Schedule", "Roof Drainage Plan", "Roof Demolition Plan", "Building Section", "Building Elevation")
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
    """Return extracted PDF/OCR lines closest to a marked geometry (`points`), sorted nearest-first.

    Each returned row preserves `text`, `box`, and numeric `distance_px`.
    """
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
        # Distance from line bbox center to the marking bounding box (0 if inside marking box)
        dx = max(min_x - cx, 0.0, cx - max_x)
        dy = max(min_y - cy, 0.0, cy - max_y)
        dist = math.hypot(dx, dy)
        # Also check nearest vertex distance in case of long diagonal lines/edges
        vdist = min(math.hypot(px - cx, py - cy) for px, py in zip(xs, ys))
        best = min(dist, vdist)
        if best <= radius_px:
            hits.append({
                "text": text,
                "box": [lx0, ly0, lx1, ly1],
                "distance_px": round(best, 1),
            })

    hits.sort(key=lambda h: (h["distance_px"], h["text"]))
    return hits[:limit]


def synthesize_proposed_assemblies_from_entities(
    entities: list[dict],
    *,
    document_id: str,
    page_id: str,
    page_number: int,
    drawing_number: str = "",
) -> list[dict]:
    """Synthesize structured unverified RoofAssembly candidates from extracted page entities.

    Groups membrane, insulation/R-value, cover board, vapor barrier, attachment, and manufacturer
    findings on a sheet without inventing missing layers or dimensions.
    """
    membranes = [e for e in entities if e.get("entity_type") in ("membrane_type", "ai_roof_assembly")]
    insuls = [e for e in entities if e.get("entity_type") in ("insulation_spec", "material_thickness")]
    covers = [e for e in entities if e.get("entity_type") == "cover_board"]
    vapors = [e for e in entities if e.get("entity_type") == "vapor_barrier"]
    attach = [e for e in entities if e.get("entity_type") == "attachment_req"]
    mfrs = [e for e in entities if e.get("entity_type") == "manufacturer_ref"]
    asm_ids = [e for e in entities if e.get("entity_type") == "assembly_id"]

    # Prefer AI-structured assemblies (`ROOF_ASSEMBLY_AI_SCHEMA`) when present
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
                "document_id": document_id,
                "page_id": page_id,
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
                "document_id": document_id,
                "page_id": page_id,
                "page_number": page_number,
                "drawing_number": drawing_number,
                "confidence": round(sum(conf_vals) / max(len(conf_vals), 1), 3),
                "source_type": "pdf_text",
                "verified": False,
            })
    return proposals
