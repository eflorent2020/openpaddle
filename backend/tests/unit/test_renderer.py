from __future__ import annotations

import base64

from app.documents import ir
from app.documents.markdown.renderer import RenderOptions, render


def meta() -> ir.BlockMeta:
    return ir.BlockMeta(source="native")


def para(text: str, **fmt: bool) -> ir.Paragraph:
    return ir.Paragraph(meta=meta(), inlines=[ir.Text(text=text, **fmt)])


def doc(*blocks: ir.Block, assets: list[ir.Asset] | None = None) -> ir.Document:
    return ir.Document(
        blocks=list(blocks),
        metadata=ir.DocMetadata(format="docx"),
        assets=assets or [],
    )


def md(document: ir.Document, options: RenderOptions | None = None) -> str:
    return render(document, options).markdown


def test_heading_levels_clamped() -> None:
    h = ir.Heading(meta=meta(), level=9, inlines=[ir.Text(text="Titre")])
    assert md(doc(h)) == "###### Titre\n"


def test_emphasis_whitespace_outside_markers() -> None:
    p = ir.Paragraph(
        meta=meta(),
        inlines=[ir.Text(text=" gras ", bold=True), ir.Text(text="suite")],
    )
    # whitespace moves outside the markers; a paragraph's leading space is then trimmed
    assert md(doc(p)) == "**gras** suite\n"


def test_emphasis_order_and_underline() -> None:
    p = ir.Paragraph(
        meta=meta(),
        inlines=[ir.Text(text="x", bold=True, italic=True, strike=True, underline=True)],
    )
    assert md(doc(p)) == "<u>**_~~x~~_**</u>\n"
    assert md(doc(p), RenderOptions(html_allowed=False)) == "**_~~x~~_**\n"


def test_code_span_not_escaped() -> None:
    p = ir.Paragraph(meta=meta(), inlines=[ir.Text(text="a*b", code=True)])
    assert md(doc(p)) == "`a*b`\n"
    p2 = ir.Paragraph(meta=meta(), inlines=[ir.Text(text="a`b", code=True)])
    assert md(doc(p2)) == "``a`b``\n"


def test_hard_break() -> None:
    p = ir.Paragraph(meta=meta(), inlines=[ir.Text(text="a"), ir.LineBreak(), ir.Text(text="b")])
    assert md(doc(p)) == "a  \nb\n"


def test_link_and_footnote_ref() -> None:
    p = ir.Paragraph(
        meta=meta(),
        inlines=[
            ir.Link(href="https://x.test/a b", children=[ir.Text(text="texte", bold=True)]),
            ir.FootnoteRef(id="1"),
        ],
    )
    assert md(doc(p)) == "[**texte**](<https://x.test/a b>)[^1]\n"


def test_ordered_start_and_nesting() -> None:
    inner = ir.ListBlock(
        meta=meta(),
        ordered=False,
        items=[ir.ListItem(blocks=[para("sous")])],
    )
    outer = ir.ListBlock(
        meta=meta(),
        ordered=True,
        start=5,
        items=[
            ir.ListItem(blocks=[para("cinq")]),
            ir.ListItem(blocks=[para("six"), inner]),
        ],
    )
    assert md(doc(outer)) == "5. cinq\n6. six\n   - sous\n"


def test_loose_list_when_multi_block_items() -> None:
    lst = ir.ListBlock(
        meta=meta(),
        items=[
            ir.ListItem(blocks=[para("a"), para("a2")]),
            ir.ListItem(blocks=[para("b")]),
        ],
    )
    assert md(doc(lst)) == "- a\n\n  a2\n\n- b\n"


def cell(text: str, header: bool = False, colspan: int = 1, rowspan: int = 1) -> ir.Cell:
    return ir.Cell(
        blocks=[para(text)] if text else [],
        colspan=colspan,
        rowspan=rowspan,
        is_header=header,
    )


def test_gfm_table() -> None:
    t = ir.Table(
        meta=meta(),
        rows=[
            [cell("A", header=True), cell("B", header=True)],
            [cell("1"), cell("2")],
        ],
    )
    assert md(doc(t)) == "| A | B |\n| --- | --- |\n| 1 | 2 |\n"


def test_merged_table_html() -> None:
    t = ir.Table(
        meta=meta(),
        rows=[
            [cell("H", header=True, colspan=2)],
            [cell("x", rowspan=2), cell("y")],
            [cell("z")],
        ],
    )
    out = md(doc(t))
    assert '<th colspan="2">H</th>' in out
    assert '<td rowspan="2">x</td>' in out


def test_no_header_goes_html() -> None:
    t = ir.Table(meta=meta(), rows=[[cell("a"), cell("b")]])
    assert md(doc(t)).startswith("<table>")


def test_flattened_table_with_warnings() -> None:
    t = ir.Table(
        meta=meta(),
        rows=[
            [cell("H", colspan=2)],
            [cell("x"), cell("y")],
        ],
    )
    result = render(doc(t), RenderOptions(html_allowed=False))
    codes = [w.code for w in result.warnings]
    assert ir.TABLE_FLATTENED in codes
    assert ir.TABLE_HEADER_ASSUMED in codes
    assert "| H |  |" in result.markdown


def test_images_modes() -> None:
    asset = ir.Asset(id="img_001", format="png", data=b"\x89PNG-data")
    img = ir.Image(meta=meta(), asset_id="img_001", alt="Logo", ocr_text="texte OCR")
    d = doc(img, assets=[asset])
    # recognized text is never dropped: it follows the image in every mode
    assert md(d) == "![Logo](asset:img_001)\n\ntexte OCR\n"
    assert md(d, RenderOptions(images="none")) == "texte OCR\n"
    embedded = md(d, RenderOptions(images="embed"))
    b64 = base64.b64encode(asset.data).decode()
    assert embedded == f"![Logo](data:image/png;base64,{b64})\n\ntexte OCR\n"
    bare = doc(ir.Image(meta=meta(), asset_id="img_001", alt="Logo"), assets=[asset])
    assert md(bare) == "![Logo](asset:img_001)\n"


def test_picture_region_text_one_line_per_line() -> None:
    """ID cards, forms: each recognized line stays a line (hard breaks), never one blob."""
    asset = ir.Asset(id="img_001", format="png", data=b"\x89PNG-data")
    img = ir.Image(
        meta=meta(),
        asset_id="img_001",
        ocr_text="NOM / Surname\nBRICHE\n\nIDFRA<<<",
    )
    d = doc(img, assets=[asset])
    assert md(d, RenderOptions(images="none")) == "NOM / Surname  \nBRICHE  \nIDFRA\\<\\<\\<\n"
    assert md(d).endswith("NOM / Surname  \nBRICHE  \nIDFRA\\<\\<\\<\n")


def test_page_markers() -> None:
    p1 = ir.Paragraph(meta=ir.BlockMeta(source="ocr", page_number=1), inlines=[ir.Text(text="un")])
    p2 = ir.Paragraph(
        meta=ir.BlockMeta(source="ocr", page_number=2), inlines=[ir.Text(text="deux")]
    )
    out = md(doc(p1, p2), RenderOptions(page_markers=True))
    assert out == "<!-- page: 1 -->\n\nun\n\n<!-- page: 2 -->\n\ndeux\n"


def test_quote_code_formula() -> None:
    q = ir.Quote(meta=meta(), blocks=[para("cité"), para("suite")])
    assert md(doc(q)) == "> cité\n>\n> suite\n"
    code = ir.CodeBlock(meta=meta(), text="a ``` b", language="py")
    assert md(doc(code)) == "````py\na ``` b\n````\n"
    f = ir.Formula(meta=meta(), kind="latex", content="E=mc^2")
    assert md(doc(f)) == "$$E=mc^2$$\n"
    assert md(doc(ir.Formula(meta=meta(), kind="text", content="a*b"))) == "a\\*b\n"


def test_footnote_definitions_multiblock() -> None:
    note = ir.Footnote(meta=meta(), id="1", blocks=[para("première"), para("seconde")])
    assert md(doc(note)) == "[^1]: première\n\n    seconde\n"


def test_headers_footers_removed_and_included() -> None:
    h = ir.Header(meta=meta(), blocks=[para("En-tête")])
    f = ir.Footer(meta=meta(), blocks=[para("Pied")])
    result = render(doc(para("corps"), h, f))
    assert "En-tête" not in result.markdown
    assert [w.code for w in result.warnings] == [ir.HEADER_FOOTER_REMOVED]
    included = md(doc(para("corps"), h, f), RenderOptions(include_headers_footers=True))
    assert "## Headers\n\nEn-tête" in included
    assert "## Footers\n\nPied" in included


def test_headers_deduplicated() -> None:
    h1 = ir.Header(meta=meta(), blocks=[para("Même")])
    h2 = ir.Header(meta=meta(), blocks=[para("Même")])
    out = md(doc(h1, h2), RenderOptions(include_headers_footers=True))
    assert out.count("Même") == 1


def test_determinism_and_nfc() -> None:
    combining = ir.Paragraph(meta=meta(), inlines=[ir.Text(text="e\u0301cole")])
    d = doc(para("a"), combining)
    first = render(d)
    second = render(d)
    assert first.markdown == second.markdown
    assert "\u0301" not in first.markdown  # NFC composed
    assert first.markdown == "a\n\nécole\n"


def test_empty_document() -> None:
    assert md(doc()) == ""


def test_whitespace_collapsed() -> None:
    p = ir.Paragraph(meta=meta(), inlines=[ir.Text(text="a\t b\n  c")])
    assert md(doc(p)) == "a b c\n"


# ---- regressions from the Phase 3 review -------------------------------------------------


def _cell(*inlines: ir.Inline, header: bool = False) -> ir.Cell:
    return ir.Cell(blocks=[ir.Paragraph(meta=meta(), inlines=list(inlines))], is_header=header)


def test_gfm_table_cells_are_escaped_once() -> None:
    table = ir.Table(
        meta=meta(),
        rows=[
            [_cell(ir.Text(text="Nom"), header=True), _cell(ir.Text(text="Note"), header=True)],
            [
                _cell(ir.Text(text="x", bold=True)),
                _cell(
                    ir.Link(href="https://a.b", children=[ir.Text(text="site")]),
                    ir.Text(text=" 2*3 a|b"),
                    ir.LineBreak(),
                    ir.Text(text="# pas un titre"),
                ),
            ],
        ],
    )
    assert md(doc(table)) == (
        "| Nom | Note |\n| --- | --- |\n"
        "| **x** | [site](https://a.b) 2\\*3 a\\|b<br># pas un titre |\n"
    )
    flattened = md(doc(table), RenderOptions(html_allowed=False))
    assert "| **x** | [site](https://a.b) 2\\*3 a\\|b # pas un titre |" in flattened


def test_disallowed_link_schemes_render_as_text() -> None:
    bad = ir.Link(href="javascript:alert(1)", children=[ir.Text(text="cliquer")])
    result = render(doc(ir.Paragraph(meta=meta(), inlines=[ir.Text(text="Voir "), bad])))
    assert result.markdown == "Voir cliquer\n"
    assert [w.code for w in result.warnings] == [ir.LINK_SCHEME_REMOVED]
    # same rule inside an HTML table (merged cell -> HTML)
    table = ir.Table(
        meta=meta(), rows=[[ir.Cell(blocks=[ir.Paragraph(meta=meta(), inlines=[bad])], colspan=2)]]
    )
    html_out = render(doc(table))
    assert "javascript" not in html_out.markdown
    assert '<td colspan="2">cliquer</td>' in html_out.markdown
    assert [w.code for w in html_out.warnings] == [ir.LINK_SCHEME_REMOVED]


def test_link_text_is_not_underlined() -> None:
    link = ir.Link(href="https://a.b", children=[ir.Text(text="le rapport", underline=True)])
    assert md(doc(ir.Paragraph(meta=meta(), inlines=[link]))) == "[le rapport](https://a.b)\n"
    table = ir.Table(
        meta=meta(), rows=[[ir.Cell(blocks=[ir.Paragraph(meta=meta(), inlines=[link])], colspan=2)]]
    )
    assert "<u>" not in md(doc(table))
    # underline outside links is unchanged
    plain = ir.Paragraph(meta=meta(), inlines=[ir.Text(text="souligné", underline=True)])
    assert md(doc(plain)) == "<u>souligné</u>\n"


def test_page_break_renders_nothing() -> None:
    out = md(doc(para("avant"), ir.PageBreak(meta=meta()), para("après")))
    assert out == "avant\n\naprès\n"


def test_rule_like_text_does_not_become_structure() -> None:
    out = md(
        doc(
            para("Intro"),
            para("---"),
            ir.Paragraph(
                meta=meta(),
                inlines=[ir.Text(text="Titre"), ir.LineBreak(), ir.Text(text="===")],
            ),
        )
    )
    assert out == "Intro\n\n\\---\n\nTitre  \n\\===\n"


def test_line_start_escaping_depends_on_position() -> None:
    # mid-paragraph: no line-start escapes; in a heading: none either
    p = ir.Paragraph(
        meta=meta(), inlines=[ir.Text(text="Voir "), ir.Text(text="1. point", bold=True)]
    )
    assert md(doc(p)) == "Voir **1. point**\n"
    h = ir.Heading(meta=meta(), level=1, inlines=[ir.Text(text="1. Introduction")])
    assert md(doc(h)) == "# 1. Introduction\n"
    # at a paragraph start it is escaped
    assert md(doc(para("1. point"))) == "1\\. point\n"


def test_image_inside_html_table_is_an_img_tag() -> None:
    img = ir.Image(meta=meta(), asset_id="img_001", alt='logo "A"')
    table = ir.Table(meta=meta(), rows=[[ir.Cell(blocks=[img], colspan=2)]])
    asset = ir.Asset(id="img_001", format="png", data=b"\x89PNG")
    document = ir.Document(blocks=[table], assets=[asset])
    assert '<td colspan="2"><img src="asset:img_001" alt="logo &quot;A&quot;"></td>' in md(document)
    embedded = md(document, RenderOptions(images="embed"))
    assert '<img src="data:image/png;base64,iVBORw==" alt="logo &quot;A&quot;">' in embedded
    none = md(document, RenderOptions(images="none"))
    assert "<img" not in none


def test_intraword_italic_uses_asterisks() -> None:
    p = ir.Paragraph(
        meta=meta(),
        inlines=[ir.Text(text="un"), ir.Text(text="believ", italic=True), ir.Text(text="able")],
    )
    assert md(doc(p)) == "un*believ*able\n"
    spaced = ir.Paragraph(
        meta=meta(),
        inlines=[ir.Text(text="un "), ir.Text(text="mot", italic=True), ir.Text(text=" seul")],
    )
    assert md(doc(spaced)) == "un _mot_ seul\n"
    # touching on one side is enough; bold + italic intraword
    left = ir.Paragraph(
        meta=meta(), inlines=[ir.Text(text="x"), ir.Text(text="y", italic=True, bold=True)]
    )
    assert md(doc(left)) == "x***y***\n"


def test_code_block_content_is_preserved_exactly() -> None:
    code = ir.CodeBlock(meta=meta(), text="a\n\n\n\nb   \n  c  ")
    out = md(doc(para("avant"), code, para("après")))
    assert out == "avant\n\n```\na\n\n\n\nb   \n  c  \n```\n\naprès\n"
    # a fence-like line inside a longer fence does not close it
    nested = ir.CodeBlock(meta=meta(), text="```\n\n\nx")
    assert md(doc(nested)) == "````\n```\n\n\nx\n````\n"


def test_asset_ids_list_only_rendered_images() -> None:
    body_img = ir.Image(meta=meta(), asset_id="img_001", alt="corps")
    logo = ir.Image(meta=meta(), asset_id="img_002", alt="logo")
    header = ir.Header(meta=meta(), blocks=[logo])
    assets = [
        ir.Asset(id="img_001", format="png", data=b"1"),
        ir.Asset(id="img_002", format="png", data=b"2"),
    ]
    document = ir.Document(blocks=[body_img, body_img, header], assets=assets)
    assert render(document).asset_ids == ["img_001"]  # header excluded, no duplicates
    included = render(document, RenderOptions(include_headers_footers=True))
    assert included.asset_ids == ["img_001", "img_002"]
    assert render(document, RenderOptions(images="embed")).asset_ids == []
    assert render(document, RenderOptions(images="none")).asset_ids == []


def test_join_across_pages_rules() -> None:
    def p(text: str, page: int, source: str = "native") -> ir.Paragraph:
        return ir.Paragraph(
            meta=ir.BlockMeta(source=source, page_number=page),  # type: ignore[arg-type]
            inlines=[ir.Text(text=text)],
        )

    assert (
        md(doc(p("commence et se", 1), p("poursuit ici.", 2))) == "commence et se poursuit ici.\n"
    )
    assert md(doc(p("coupé en dévelop-", 1), p("pement.", 2))) == "coupé en développement.\n"
    # terminal punctuation, uppercase start, same page, gap of a page, OCR: never joined
    assert md(doc(p("fin.", 1), p("suite", 2))) == "fin.\n\nsuite\n"
    assert md(doc(p("fin", 1), p("Suite", 2))) == "fin\n\nSuite\n"
    assert md(doc(p("fin", 1), p("suite", 1))) == "fin\n\nsuite\n"
    assert md(doc(p("fin", 1), p("suite", 3))) == "fin\n\nsuite\n"
    assert md(doc(p("fin", 1, "ocr"), p("suite", 2, "ocr"))) == "fin\n\nsuite\n"
