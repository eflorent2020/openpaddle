"""Adapter mapping tests against recorded real PP-StructureV3 output (tests/fixtures/paddle/,
from the Phase 0 spike).

No paddle import needed: the adapter consumes plain dicts (Phase 0 evidence).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.exceptions import AppError
from app.documents import ir
from app.engines.base import OcrPageOptions
from app.engines.paddle.adapter import adapt_page, validate_options
from app.engines.paddle.models import PaddleInitConfig

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/paddle"
EN_JSON = FIXTURES / "sample_en_table_res.json"
FR_JSON = FIXTURES / "sample_fr_res.json"
EN_PNG = FIXTURES / "sample_en_table.png"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_en_page_mapping() -> None:
    res = load(EN_JSON)
    result = adapt_page(res, EN_PNG.read_bytes(), page_number=1, dpi=200, formula_enabled=False)
    labels = [b["block_label"] for b in res["parsing_res_list"]]
    # every label seen in the spike JSON is mapped explicitly (no UNSUPPORTED_REGION)
    assert ir.UNSUPPORTED_REGION not in [w.code for w in result.warnings]
    assert "paragraph_title" in labels and "table" in labels and "footer" in labels
    headings = [b for b in result.blocks if isinstance(b, ir.Heading)]
    assert headings and all(h.size_hint and h.size_hint > 0 for h in headings)
    tables = [b for b in result.blocks if isinstance(b, ir.Table)]
    assert len(tables) == 1
    table = tables[0]
    assert len(table.rows) == 5 and len(table.rows[0]) == 4
    first_cell_text = "".join(
        n.text
        for b in table.rows[0][0].blocks
        if isinstance(b, ir.Paragraph)
        for n in b.inlines
        if isinstance(n, ir.Text)
    )
    assert first_cell_text == "Region"
    assert table.meta.confidence is not None and 0.9 < table.meta.confidence <= 1.0
    footers = [b for b in result.blocks if isinstance(b, ir.Footer)]
    assert len(footers) == 1
    assert result.mean_confidence is not None and result.mean_confidence > 0.98
    # all blocks carry source=ocr and page_number
    assert all(b.meta.source == "ocr" and b.meta.page_number == 1 for b in result.blocks)


def test_fr_page_mapping_accents() -> None:
    res = load(FR_JSON)
    result = adapt_page(res, None, page_number=2, dpi=200, formula_enabled=False)

    def collect(blocks: list[ir.Block]) -> str:
        parts: list[str] = []
        for b in blocks:
            if isinstance(b, (ir.Paragraph, ir.Heading)):
                parts.extend(n.text for n in b.inlines if isinstance(n, ir.Text))
            elif isinstance(b, ir.ListBlock):
                for item in b.items:
                    parts.append(collect(item.blocks))
        return " ".join(parts)

    text = collect(result.blocks)
    assert "société" in text.lower()
    assert "réseau" in text or "Développer" in text
    # numbered list blocks merged into a ListBlock
    lists = [b for b in result.blocks if isinstance(b, ir.ListBlock)]
    assert lists and lists[0].ordered is True
    assert result.mean_confidence is not None and result.mean_confidence > 0.98


def test_image_crop_assets() -> None:
    res = load(EN_JSON)
    # the spike page has no figure regions; synthesize one to test cropping
    res2 = dict(res)
    res2["parsing_res_list"] = [
        {"block_label": "image", "block_content": "", "block_bbox": [100, 100, 400, 300]}
    ]
    result2 = adapt_page(res2, EN_PNG.read_bytes(), page_number=3, dpi=200, formula_enabled=False)
    assert len(result2.assets) == 1
    asset = result2.assets[0]
    assert asset.format == "png" and asset.data.startswith(b"\x89PNG")
    assert asset.id == "img_p3_001"
    image_block = result2.blocks[0]
    assert isinstance(image_block, ir.Image) and image_block.asset_id == asset.id


def test_unknown_label_warns_not_fails() -> None:
    res = {
        "parsing_res_list": [
            {
                "block_label": "weird_region",
                "block_content": "du texte",
                "block_bbox": [0, 0, 10, 10],
            }
        ],
        "overall_ocr_res": {"rec_boxes": [], "rec_scores": []},
    }
    result = adapt_page(res, None, page_number=1, dpi=200, formula_enabled=False)
    assert [w.code for w in result.warnings] == [ir.UNSUPPORTED_REGION]
    assert isinstance(result.blocks[0], ir.Paragraph)
    assert result.mean_confidence is None


def test_formula_disabled_keeps_image_and_warns() -> None:
    res = {
        "parsing_res_list": [
            {"block_label": "formula", "block_content": "E=mc^2", "block_bbox": [0, 0, 10, 10]}
        ],
        "overall_ocr_res": {"rec_boxes": [], "rec_scores": []},
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    assert ir.UNSUPPORTED_REGION in [w.code for w in result.warnings]
    enabled = adapt_page(res, None, 1, 200, formula_enabled=True)
    formula = enabled.blocks[0]
    assert (
        isinstance(formula, ir.Formula) and formula.kind == "latex" and formula.content == "E=mc^2"
    )


def test_list_merge_and_nesting() -> None:
    res = {
        "parsing_res_list": [
            {
                "block_label": "text",
                "block_content": "• premier",
                "block_bbox": [72, 100, 300, 115],
            },
            {
                "block_label": "text",
                "block_content": "• sous-point",
                "block_bbox": [92, 120, 300, 135],
            },
            {
                "block_label": "text",
                "block_content": "• deuxième",
                "block_bbox": [72, 140, 300, 155],
            },
            {
                "block_label": "text",
                "block_content": "paragraphe normal",
                "block_bbox": [72, 180, 300, 195],
            },
        ],
        "overall_ocr_res": {"rec_boxes": [], "rec_scores": []},
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    lists = [b for b in result.blocks if isinstance(b, ir.ListBlock)]
    assert len(lists) == 1
    assert len(lists[0].items) == 2
    nested = [b for b in lists[0].items[0].blocks if isinstance(b, ir.ListBlock)]
    assert len(nested) == 1
    assert isinstance(result.blocks[-1], ir.Paragraph)


def test_numpy_arrays_in_live_result() -> None:
    """Live results carry ndarrays (rec_boxes) — `x or []` on them raises; regression."""
    np = pytest.importorskip("numpy")
    res = {
        "parsing_res_list": [
            {
                "block_label": "text",
                "block_content": "bonjour",
                "block_bbox": np.array([10, 10, 200, 30]),
            }
        ],
        "overall_ocr_res": {
            "rec_boxes": np.array([[12, 12, 190, 28]], dtype=np.int16),
            "rec_scores": np.array([0.97], dtype=np.float32),
        },
        "table_res_list": [],
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    assert result.mean_confidence == pytest.approx(0.97)
    block = result.blocks[0]
    assert isinstance(block, ir.Paragraph)
    assert block.meta.confidence == pytest.approx(0.97)


def test_live_layoutblock_normalization() -> None:
    """LayoutBlock.to_dict() returns raw __dict__ (label/content/bbox) — regression."""

    class FakeLayoutBlock:
        def __init__(self) -> None:
            self.label = "text"
            self.content = "bonjour live"
            self.bbox = [10, 10, 200, 30]
            self.index = 0
            self.order_index = 1

        def to_dict(self) -> dict:
            return self.__dict__

    res = {
        "parsing_res_list": [FakeLayoutBlock()],
        "overall_ocr_res": {"rec_boxes": [], "rec_scores": []},
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    assert not result.warnings
    assert isinstance(result.blocks[0], ir.Paragraph)
    text = "".join(n.text for n in result.blocks[0].inlines if isinstance(n, ir.Text))
    assert text == "bonjour live"


def test_validate_options() -> None:
    init = PaddleInitConfig(enable_formula=False, enable_tables=True)
    validate_options(OcrPageOptions(language="fr"), init)
    with pytest.raises(AppError) as exc:
        validate_options(OcrPageOptions(language="fr", use_formula_recognition=True), init)
    assert exc.value.code == "INVALID_OPTIONS"
    with pytest.raises(AppError) as exc:
        validate_options(OcrPageOptions(language="xx"), init)
    assert exc.value.code == "UNSUPPORTED_LANGUAGE"
    with pytest.raises(AppError) as exc:
        validate_options(OcrPageOptions(language="fr", text_rec_score_thresh=1.5), init)
    assert exc.value.code == "INVALID_OPTIONS"


# ---- review regressions (Phase 5)


def page(*blocks: dict) -> dict:
    return {
        "parsing_res_list": list(blocks),
        "overall_ocr_res": {"rec_boxes": [], "rec_scores": []},
    }


@pytest.mark.parametrize("content", ["", "   ", "<html><body></body></html>", "<p>no rows</p>"])
def test_unparsable_table_region_keeps_text_and_warns(content: str) -> None:
    result = adapt_page(
        page({"block_label": "table", "block_content": content, "block_bbox": [0, 0, 50, 50]}),
        None,
        1,
        200,
        formula_enabled=False,
    )
    assert [w.code for w in result.warnings] == [ir.UNSUPPORTED_REGION]
    assert not any(isinstance(b, ir.Table) for b in result.blocks)
    if "no rows" in content:
        assert result.blocks == [
            ir.Paragraph(meta=result.blocks[0].meta, inlines=[ir.Text("no rows")])
        ]


def test_table_spans_sanitized() -> None:
    html = '<table><tr><td colspan="abc">a</td><td rowspan="100000">b</td><td colspan="0">c</td></tr></table>'
    result = adapt_page(
        page({"block_label": "table", "block_content": html, "block_bbox": [0, 0, 50, 50]}),
        None,
        1,
        200,
        formula_enabled=False,
    )
    table = result.blocks[0]
    assert isinstance(table, ir.Table)
    assert [(c.colspan, c.rowspan) for c in table.rows[0]] == [(1, 1), (1, 64), (1, 1)]


def test_one_block_list_is_split_into_items() -> None:
    content = "• premier point\nqui continue\n• deuxième\n• troisième"
    result = adapt_page(
        page({"block_label": "text", "block_content": content, "block_bbox": [72, 100, 300, 160]}),
        None,
        1,
        200,
        formula_enabled=False,
    )
    assert len(result.blocks) == 1
    lst = result.blocks[0]
    assert isinstance(lst, ir.ListBlock) and len(lst.items) == 3
    first = lst.items[0].blocks[0]
    assert isinstance(first, ir.Paragraph) and first.inlines == [
        ir.Text("premier point qui continue")
    ]


def test_list_items_keep_block_confidence() -> None:
    res = page({"block_label": "text", "block_content": "• a\n• b", "block_bbox": [0, 0, 100, 40]})
    res["overall_ocr_res"] = {
        "rec_boxes": [[0, 0, 50, 10], [0, 20, 50, 30]],
        "rec_scores": [0.9, 0.7],
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    lst = result.blocks[0]
    assert isinstance(lst, ir.ListBlock)
    assert lst.meta.confidence == pytest.approx(0.8)


def test_doc_title_pinned_to_h1() -> None:
    from app.documents.headings import assign_heading_levels

    res = page(
        {"block_label": "doc_title", "block_content": "Titre", "block_bbox": [0, 0, 300, 30]},
        {
            "block_label": "paragraph_title",
            "block_content": "Énorme section",
            "block_bbox": [0, 50, 300, 150],
        },
        {
            "block_label": "paragraph_title",
            "block_content": "Petite",
            "block_bbox": [0, 200, 300, 220],
        },
    )
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    doc = ir.Document(blocks=result.blocks)
    assign_heading_levels(doc)
    levels = [(b.inlines[0].text, b.level) for b in doc.blocks if isinstance(b, ir.Heading)]
    assert levels == [("Titre", 1), ("Énorme section", 2), ("Petite", 3)]


@pytest.mark.parametrize("bbox", [[0, 0, 0, 0], [500, 500, 400, 400], [-50, -50, 1, 1]])
def test_degenerate_image_box_is_skipped(bbox: list[int]) -> None:
    result = adapt_page(
        page({"block_label": "image", "block_content": "", "block_bbox": bbox}),
        EN_PNG.read_bytes(),
        1,
        200,
        formula_enabled=False,
    )
    assert result.assets == [] and result.blocks == []


def test_out_of_bounds_box_is_clamped() -> None:
    result = adapt_page(
        page(
            {"block_label": "image", "block_content": "", "block_bbox": [-20, -20, 100000, 100000]}
        ),
        EN_PNG.read_bytes(),
        1,
        200,
        formula_enabled=False,
    )
    assert len(result.assets) == 1


def test_preprocessed_png_used_only_when_preprocessing_ran() -> None:
    import numpy as np

    from app.engines.paddle.adapter import preprocessed_png

    bgr = np.zeros((10, 20, 3), dtype=np.uint8)
    bgr[:, :, 0] = 255  # blue in BGR
    assert (
        preprocessed_png(
            {
                "model_settings": {"use_doc_preprocessor": False},
                "doc_preprocessor_res": {"output_img": bgr},
            }
        )
        is None
    )
    png = preprocessed_png(
        {
            "model_settings": {"use_doc_preprocessor": True},
            "doc_preprocessor_res": {"output_img": bgr},
        }
    )
    assert png is not None
    import io

    from PIL import Image

    with Image.open(io.BytesIO(png)) as image:
        assert image.size == (20, 10)
        assert image.getpixel((0, 0)) == (0, 0, 255)  # BGR -> RGB


def test_wrapped_lines_rejoined_with_a_space() -> None:
    """PP-StructureV3 glues wrapped lines ("progresséde"); the adapter restores the space
    from the block's own recognized lines (Phase 8 gate finding)."""
    result = adapt_page(load(FR_JSON), None, 1, 200, formula_enabled=False)
    text = " ".join(n.text for b in result.blocks if isinstance(b, ir.Paragraph) for n in b.inlines)
    assert "progressé de 12,4" in text and "progresséde" not in text


@pytest.mark.parametrize(
    ("lines", "joined"),
    [
        (["le chiffre a progressé", "de 12,4 %"], "le chiffre a progressé de 12,4 %"),
        (["nous dévelop-", "pons"], "nous développons"),
        (["Rapport 2026-", "Annexe"], "Rapport 2026- Annexe"),
        (["日本語の", "テキスト"], "日本語のテキスト"),
        (["中文", "text"], "中文text"),
        (["", " seul "], "seul"),
    ],
)
def test_join_ocr_lines(lines: list[str], joined: str) -> None:
    from app.engines.paddle.adapter import join_ocr_lines

    assert join_ocr_lines(lines) == joined


def test_rejoin_only_when_lines_reproduce_the_content() -> None:
    res = {
        "parsing_res_list": [
            {"block_label": "text", "block_content": "abcdef", "block_bbox": [0, 0, 100, 40]},
            {"block_label": "text", "block_content": "autre chose", "block_bbox": [0, 50, 100, 90]},
        ],
        "overall_ocr_res": {
            "rec_boxes": [[0, 0, 100, 10], [0, 20, 100, 30], [0, 55, 100, 65], [0, 75, 100, 85]],
            "rec_scores": [0.9, 0.9, 0.9, 0.9],
            "rec_texts": ["abc", "def", "sans", "rapport"],
        },
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    texts = [b.inlines[0].text for b in result.blocks if isinstance(b, ir.Paragraph)]
    assert texts == ["abc def", "autre chose"]  # second block: lines don't match -> kept


def test_list_block_split_on_recognized_lines() -> None:
    res = {
        "parsing_res_list": [
            {
                "block_label": "text",
                "block_content": "• premier• second",
                "block_bbox": [0, 0, 200, 40],
            }
        ],
        "overall_ocr_res": {
            "rec_boxes": [[0, 0, 200, 10], [0, 20, 200, 30]],
            "rec_scores": [0.9, 0.9],
            "rec_texts": ["• premier", "• second"],
        },
    }
    result = adapt_page(res, None, 1, 200, formula_enabled=False)
    assert isinstance(result.blocks[0], ir.ListBlock) and len(result.blocks[0].items) == 2


def test_table_accents_are_not_mojibake() -> None:
    """libxml2's HTML parser defaults to ISO-8859-1: UTF-8 table HTML must be declared as such
    (a livret de famille came back as "PrÃ©noms", "Ã‰poux", "nÂ°")."""
    html = (
        "<html><body><table><tr><td>Extrait de l'acte de mariage n° 12</td>"
        "<td>Prénoms : Frédéric</td></tr><tr><td>Époux</td><td>à 14 heures</td></tr>"
        "</table></body></html>"
    )
    result = adapt_page(
        page({"block_label": "table", "block_content": html, "block_bbox": [0, 0, 50, 50]}),
        None,
        1,
        200,
        formula_enabled=False,
    )
    table = result.blocks[0]
    assert isinstance(table, ir.Table)
    texts = [c.blocks[0].inlines[0].text for row in table.rows for c in row]
    assert texts == [
        "Extrait de l'acte de mariage n° 12",
        "Prénoms : Frédéric",
        "Époux",
        "à 14 heures",
    ]
    assert not any("Ã" in t or "Â" in t for t in texts)


def test_unparsable_table_text_keeps_accents() -> None:
    result = adapt_page(
        page(
            {
                "block_label": "table",
                "block_content": "<p>Né à Béthune</p>",
                "block_bbox": [0, 0, 9, 9],
            }
        ),
        None,
        1,
        200,
        formula_enabled=False,
    )
    assert result.blocks[0].inlines[0].text == "Né à Béthune"


def test_picture_region_keeps_one_line_per_recognized_line() -> None:
    res = {
        "parsing_res_list": [
            {
                "block_label": "image",
                "block_content": "SEXEFRA glued",
                "block_bbox": [0, 0, 400, 200],
            }
        ],
        "overall_ocr_res": {
            "rec_boxes": [
                [0, 0, 300, 20],
                [0, 40, 300, 60],
                [0, 80, 300, 100],
                [500, 500, 600, 520],
            ],
            "rec_scores": [0.9, 0.9, 0.9, 0.9],
            "rec_texts": ["SEXE / Sex", "M", "NATIONALITÉ / Nationality", "outside"],
        },
    }
    with_crop = adapt_page(res, EN_PNG.read_bytes(), 1, 200, formula_enabled=False)
    image = with_crop.blocks[0]
    assert isinstance(image, ir.Image)
    assert image.ocr_text == "SEXE / Sex\nM\nNATIONALITÉ / Nationality"  # region lines only
    no_crop = adapt_page(res, None, 1, 200, formula_enabled=False)
    para = no_crop.blocks[0]
    assert isinstance(para, ir.Paragraph)
    assert [type(n).__name__ for n in para.inlines] == [
        "Text",
        "LineBreak",
        "Text",
        "LineBreak",
        "Text",
    ]
