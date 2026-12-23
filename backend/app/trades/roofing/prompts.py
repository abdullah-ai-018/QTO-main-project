"""Roofing AI prompts, schemas, and category definitions (Jev & Gemini)."""

from __future__ import annotations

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

ROOF_PAGE_CATEGORIES: tuple[str, ...] = tuple(ROOF_PAGE_KINDS.keys())

ROOF_ASSEMBLY_AI_SCHEMA: dict = {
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

ROOF_PAGE_INTELLIGENCE_SCHEMA: dict = {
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

DETECTION_CATEGORIES: dict[str, str] = {
    "Roof Area / Plane": "A bounded roof section, roof plane, or sloped roof facet.",
    "Ridge / Hip / Valley": "A ridge, hip, valley, cricket, or roof slope break line.",
    "Parapet / Edge Flashing": "A roof perimeter parapet, edge flashing, drip edge, or gravel stop run.",
    "Roof Drain / Scupper": "A primary roof drain, overflow drain, or scupper symbol.",
    "Skylight / Roof Hatch": "A skylight, roof hatch, or mechanical roof curb penetration.",
}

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

COMPONENT_TO_EDGE_ROLE: dict[str, str] = {
    "Eave": "eave",
    "Ridge": "ridge",
    "Hip": "hip",
    "Valley": "valley",
    "Rake": "rake",
    "Parapet": "parapet",
    "Flashing": "flashing",
}

COMPONENT_TO_CONDITION_TYPE: dict[str, str] = {
    "Eave": "eave",
    "Ridge": "ridge",
    "Hip": "hip",
    "Valley": "valley",
    "Rake": "rake",
    "Parapet": "parapet",
    "Flashing": "flashing",
    "Membrane Area": "roof_field",
    "Pitched Roof Plane": "roof_plane",
    "Drain": "roof_drain",
    "Overflow Drain": "overflow_drain",
    "Scupper": "scupper",
    "Skylight / Hatch": "skylight",
    "HVAC / Curb": "hvac_curb",
    "Penetration": "penetration",
    "Demolition / Tear-Off": "tear_off",
}

ROOF_MARKING_AI_SCHEMA: dict = {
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


def jev_choice(question: str, choices: dict[str, str]) -> dict:
    return {"type": "choice", "question": question, "choices": choices}


def jev_box(question: str) -> dict:
    return {"type": "box", "question": question}


def jev_noul(question: str) -> dict:
    return {"type": "noul", "question": question}
