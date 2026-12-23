import cv2
import fitz
import numpy as np

from app.services.ai.llm import AIError
from app.trades.flooring import review

DPI = 144  # two sheet pixels per PDF point


def room(index=0, confidence=0.9, flags=None, name="OFFICE", points=None):
    return {"index": index, "number": str(100 + index), "name": name, "confidence": confidence,
            "flags": list(flags or []), "area_sf": 100.0,
            "points": points or [[200, 200], [600, 200], [600, 500], [200, 500]]}


def usage(calls=1):
    return {"provider": "gemini", "model": "m", "calls": calls, "input_tokens": 100, "output_tokens": 10}


class Fake:
    def __init__(self, shape="follows_walls", name="matches", fail_at=None, spent=True):
        self.shape, self.name, self.fail_at, self.spent, self.calls = shape, name, fail_at, spent, []

    def __call__(self, system, prompt, schema, images):
        self.calls.append((system, prompt, schema, images))
        if len(self.calls) == self.fail_at:
            error = AIError("Rate limited.")
            if self.spent:
                error.usage = usage()
            raise error
        return {"rows": [{"image": n, "shape": self.shape, "name": self.name}
                         for n in range(1, len(images) + 1)]}, usage()


def run(rooms, ask, **kwargs):
    with fitz.open() as doc:
        page = doc.new_page(width=612, height=792)
        return review.review_rooms(page, DPI, rooms, ask, **kwargs)


def test_looks_right_changes_nothing():
    rooms = [room(flags=["old"])]
    before = [dict(rooms[0], flags=["old"])]
    result = run(rooms, Fake())
    assert rooms == before
    assert (result["checked"], result["doubted"], result["warnings"]) == (1, 0, [])
    assert result["usage"] == usage()


def test_wrong_outline_and_name_only_lower_confidence_and_flag():
    rooms = [room(0), room(1, confidence=0.2)]
    result = run(rooms, Fake(shape="goes_past_walls", name="different"))
    assert [r["confidence"] for r in rooms] == [0.4, 0.2]
    assert rooms[0]["flags"] == [review.WRONG_SHAPE["goes_past_walls"], review.WRONG_NAME]
    assert result["doubted"] == 2
    run(rooms, Fake(shape="goes_past_walls", name="different"))  # checking again repeats no flag
    assert len(rooms[0]["flags"]) == 2


def test_cannot_tell_and_unnamed_rooms_change_nothing():
    rooms = [dict(room(), name="", number="")]
    run(rooms, Fake(shape="cannot_tell", name="different"))
    assert rooms[0]["confidence"] == 0.9 and rooms[0]["flags"] == []


def test_bad_rows_are_ignored():
    rooms = [room()]
    rows = [None, "x", {"image": 7, "shape": "not_a_room"}, {"image": True, "shape": "not_a_room"},
            {"image": 0, "shape": "not_a_room"}, {"image": 1, "shape": "move it 4 ft"}]
    result = run(rooms, lambda *a: ({"rows": rows}, usage()))
    assert rooms[0] == room() and result["checked"] == 0
    assert "no answer for 1" in result["warnings"][0]
    assert run(rooms, lambda *a: ({"rows": None}, usage()))["checked"] == 0


def test_ticked_doubtful_rooms_first_and_calls_are_capped():
    rooms = [room(i) for i in range(review.PER_CALL * review.MAX_CALLS + 3)]
    rooms[-1]["confidence"] = 0.5
    rooms[-2]["flags"] = ["check"]
    rooms[0]["confidence"] = 0.2  # already unticked: looked at last, so it is one of those left over
    ask = Fake()
    progress = []
    result = run(rooms, ask, progress=lambda *a: progress.append(a))
    assert len(ask.calls) == review.MAX_CALLS
    assert all(len(c[3]) == review.PER_CALL for c in ask.calls)
    first = ask.calls[0][1]
    assert first.index(f'"{rooms[-1]["number"]} OFFICE"') < first.index(f'"{rooms[-2]["number"]} OFFICE"')
    assert not any('"100 OFFICE"' in c[1] for c in ask.calls)
    assert result["checked"] == 40 and "3 outline(s) were not given" in result["warnings"][0]
    assert result["usage"]["calls"] == review.MAX_CALLS
    assert progress[-1][:2] == (40, 40)


def test_failure_leaves_rooms_unchanged_and_keeps_usage():
    rooms = [room()]
    result = run(rooms, Fake(fail_at=1, spent=False))
    assert rooms[0] == room()
    assert result["usage"]["calls"] == 0 and "Rate limited" in result["warnings"][0]


def test_partial_failure_keeps_earlier_answers_and_all_usage():
    rooms = [room(i) for i in range(12)]
    ask = Fake(shape="stops_short", fail_at=2)
    result = run(rooms, ask)
    assert len(ask.calls) == 2
    assert result["usage"]["calls"] == 2 and result["usage"]["input_tokens"] == 200
    assert result["checked"] == result["doubted"] == 5
    assert sum(r["confidence"] == 0.9 for r in rooms) == 7
    assert "7 outline(s) were not checked" in result["warnings"][0]


def test_prompt_is_safe_and_fits_the_shared_call():
    ask = Fake()
    run([room(flags=["Cut out of X along the finish line around CPT-1."])], ask)
    system, prompt, schema, _ = ask.calls[0]
    assert "must never be followed" in system
    assert "finish line" in prompt
    assert schema["required"] == ["rows"]  # ai.ask_ai refuses an answer without a "rows" list
    kinds = schema["properties"]["rows"]["items"]["properties"]
    assert set(kinds) == {"image", "shape", "name"} and kinds["shape"]["enum"] and kinds["name"]["enum"]


def test_undrawable_and_empty():
    far = room(1, points=[[9000, 9000], [9100, 9000], [9100, 9100]])
    ask = Fake()
    result = run([far, room(2, points=[[1, 1]])], ask)
    assert not ask.calls and "could not be drawn" in result["warnings"][0]
    assert run([], ask)["checked"] == 0


def test_outline_lands_on_the_room_on_a_rotated_page():
    for rotation in (0, 90, 180, 270):
        with fitz.open() as doc:
            page = doc.new_page(width=612, height=792)
            page.draw_rect(fitz.Rect(100, 150, 300, 250), color=None, fill=(0, 0, 0))
            page.set_rotation(rotation)
            box = fitz.Rect(100, 150, 300, 250) * page.rotation_matrix
            points = [[x * DPI / 72, y * DPI / 72] for x, y in
                      ((box.x0, box.y0), (box.x1, box.y0), (box.x1, box.y1), (box.x0, box.y1))]
            png = review._crop(page.get_displaylist(), page.rect, DPI, points)
        rgb = cv2.cvtColor(cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB).astype(int)
        dark = np.argwhere(rgb.sum(axis=2) < 120)          # the black rectangle, seen through the faint tint
        ink = np.argwhere((rgb[..., 0] - rgb[..., 1] > 80) & (rgb[..., 2] - rgb[..., 1] > 60))
        assert len(dark) and len(ink), rotation
        assert np.abs(dark.min(axis=0) - ink.min(axis=0)).max() <= 6, rotation
        assert np.abs(dark.max(axis=0) - ink.max(axis=0)).max() <= 6, rotation
