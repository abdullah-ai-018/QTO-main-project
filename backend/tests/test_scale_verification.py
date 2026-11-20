import fitz

from app.services.documents.scale_verification import printed_plan_scale


def test_floor_plan_label_distinguishes_differently_scaled_details():
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((40, 40), 'CELLAR PLAN SCALE: 3/16" = 1\'-0"')
        page.insert_text((40, 100), 'DETAIL SCALE: 1/2" = 1\'-0"')
        proof = printed_plan_scale(page, 100)
        assert proof["method"] == "automatic" and proof["pixels_per_foot"] == 18.75
        assert "CELLAR PLAN" in proof["evidence"]


def test_full_page_scan_with_ocr_layer_requires_calibration():
    with fitz.open() as document:
        page = document.new_page(width=700, height=500)
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 140, 100), False)
        pixmap.clear_with(255)
        page.insert_image(page.rect, pixmap=pixmap)
        page.insert_text((40, 40), 'SCALE: 3/16" = 1\'-0"')
        proof = printed_plan_scale(page, 100)
        assert proof["method"] == "unresolved" and "scan" in proof["reason"]


def test_scale_below_plan_caption_ignores_not_to_scale_for_a_separate_view():
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((250, 120), "CELLAR PLAN")
        page.insert_text((250, 134), '3/16"=1\'-0"')
        page.insert_text((40, 134), "N.T.S.")
        proof = printed_plan_scale(page, 150)
        assert proof["method"] == "automatic"
        assert proof["pixels_per_foot"] == 28.125


def test_detail_scale_without_a_floor_plan_scale_does_not_verify_the_sheet():
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((200, 120), "DETAIL 4")
        page.insert_text((200, 134), '1/2"=1\'-0"')
        assert printed_plan_scale(page, 150)["method"] == "unresolved"
