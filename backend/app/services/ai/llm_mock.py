"""Dev-only canned AI answers (AI_MOCK=true). Lets you click through the AI screens without an API key.

The answers match the demo plan set created by app.seed, not your real drawings.
"""

import time

USAGE = {"model": "mock", "input_tokens": 0, "output_tokens": 0}


def mock_extract(schema: dict) -> tuple[dict, dict]:
    time.sleep(1.5)  # feel like a real call
    props = schema["properties"]
    if "sheet_number" in props:
        return {"sheet_number": "A-601", "sheet_title": "PARTITION TYPES & SCHEDULES (MOCK)",
                "discipline": "architectural", "sheet_type": "partition_types",
                "primary_scale": {"label": '1/4" = 1\'-0"', "paper_inches_per_foot": 0.25},
                "contains_partition_types": True, "contains_door_schedule": True,
                "confidence": "medium", "notes": "Mock answer"}, USAGE
    if "wall_types" in props:
        return {"wall_types": [
            {"tag": "A1", "description": '3-5/8" 20ga studs @16", 1 layer 5/8" Type X each side', "stud_size": '3-5/8"',
             "stud_gauge": "20GA", "stud_spacing_in": 16, "side1_layers": 1, "side2_layers": 1, "board_type": '5/8" Type X',
             "fire_rating": "", "insulation": False, "height_note": "to deck", "confidence": "high"},
            {"tag": "A2", "description": '3-5/8" 20ga studs @16", 2 layers 5/8" Type X each side', "stud_size": '3-5/8"',
             "stud_gauge": "20GA", "stud_spacing_in": 16, "side1_layers": 2, "side2_layers": 2, "board_type": '5/8" Type X',
             "fire_rating": "1 HR", "insulation": False, "height_note": "", "confidence": "high"},
            {"tag": "B1", "description": '1-5/8" furring @24", 1 layer 5/8" one side', "stud_size": '1-5/8"',
             "stud_gauge": "", "stud_spacing_in": 24, "side1_layers": 1, "side2_layers": 0, "board_type": '5/8" GWB',
             "fire_rating": "", "insulation": False, "height_note": "", "confidence": "high"},
            {"tag": "C1", "description": '6" 18ga studs @16", 2 layers one side, 1 layer other', "stud_size": '6"',
             "stud_gauge": "18GA", "stud_spacing_in": 16, "side1_layers": 2, "side2_layers": 1, "board_type": '5/8" Type X',
             "fire_rating": "", "insulation": True, "height_note": "", "confidence": "medium"},
        ], "notes": "Mock answer"}, USAGE
    return {"doors": [
        {"mark": m, "width_in": w, "height_in": 84, "quantity": 1, "door_type": t, "frame": "HM", "fire_rating": r}
        for m, w, t, r in [("101", 36, "A", ""), ("102", 36, "A", ""), ("103", 36, "A", ""), ("104", 72, "B", ""),
                           ("105", 36, "A", "20 MIN"), ("106", 42, "C", "")]
    ], "notes": "Mock answer"}, USAGE
