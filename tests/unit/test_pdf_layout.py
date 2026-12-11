from __future__ import annotations

import pytest

from app.documents import ir
from app.documents.pdf import layout

PAGE_W = 595.0


def chars(
    text: str,
    x0: float,
    top: float,
    size: float = 11.0,
    font: str = "Helvetica",
    advance: float | None = None,
) -> list[layout.Char]:
    """pdfplumber-like char dicts for a string drawn from (x0, top); spaces are real chars."""
    step = advance if advance is not None else 0.5 * size
    out: list[layout.Char] = []
    x = x0
    for ch in text:
        out.append(
            {
                "text": ch,
                "x0": x,
                "x1": x + step,
                "top": top,
                "bottom": top + size,
                "size": size,
                "fontname": font,
            }
        )
        x += step
    return out


def line(
    text: str, x0: float = 72, top: float = 100, size: float = 11, bold: bool = False
) -> layout.Line:
    return layout.Line.simple(
        text, x0=x0, x1=x0 + 228, top=top, bottom=top + size, size=size, bold=bold
    )


def flow_texts(flows: list[layout.Flow]) -> list[tuple[str, list[str]]]:
    return [(f.kind, [ln.text for ln in f.lines]) for f in flows]


# ---- columns: vertical evidence only


def test_sparse_single_column_page_is_never_split() -> None:
    # the bug: on a page with few lines, a gap between two words looked like a gutter
    page = chars("Contenu de la page, suffisamment long pour être du texte.", 72, 100)
    page += chars("Deuxième ligne courte.", 72, 300)
    flows, gutter, ambiguous = layout.build_flows(page, PAGE_W, [])
    assert gutter is None and not ambiguous
    assert flow_texts(flows) == [
        (
            "full",
            ["Contenu de la page, suffisamment long pour être du texte.", "Deuxième ligne courte."],
        )
    ]


def test_two_columns_under_a_full_width_title() -> None:
    page = chars(
        "Un titre pleine largeur traversant la gouttière centrale", 72, 60, size=20, advance=8
    )
    for i in range(6):
        top = 120 + i * 14
        page += chars(f"Gauche ligne {i + 1} du texte.", 72, top)
        page += chars(f"Droite ligne {i + 1} du texte.", 330, top)
    page += chars("Conclusion", 72, 220, size=16)  # short full-width heading under the columns
    flows, gutter, _ = layout.build_flows(page, PAGE_W, [])
    assert gutter is not None and 230 < gutter < 330
    kinds = [kind for kind, _ in flow_texts(flows)]
    assert kinds == ["full", "left", "right", "full"]
    assert flows[0].lines[0].text.startswith("Un titre pleine largeur traversant")
    assert flows[1].lines[0].text == "Gauche ligne 1 du texte."
    assert flows[2].lines[-1].text == "Droite ligne 6 du texte."
    assert flows[3].lines[0].text == "Conclusion"


def test_gutter_rejects_narrow_cells_and_bullet_columns() -> None:
    frags = [layout.Fragment(i, 72, 90, i * 14, i * 14 + 11) for i in range(8)]  # bullets
    frags += [layout.Fragment(i, 300, 520, i * 14, i * 14 + 11) for i in range(8)]  # text
    assert layout.detect_gutter(frags, PAGE_W) == (None, False)


# ---- lines: spaces, superscripts, styles, links


def test_glued_and_tab_separated_text_gets_spaces() -> None:
    gap = chars("Région", 72, 100) + chars("2025", 200, 100)  # table-like gap
    built = layout.make_line(gap, [])
    assert built.text == "Région 2025"


def test_superscript_is_a_separate_run() -> None:
    body = chars("en 2026", 72, 100)
    mark = {
        "text": "1",
        "x0": body[-1]["x1"],
        "x1": body[-1]["x1"] + 3,
        "top": 98,
        "bottom": 105,
        "size": 7,
        "fontname": "Helvetica",
    }
    built = layout.make_line([*body, mark], [])
    assert [(r.text, r.sup) for r in built.runs] == [("en 2026", False), ("1", True)]
    inlines = layout.runs_to_inlines(built.runs, {"1": "1"})
    assert inlines[-1] == ir.FootnoteRef(id="1")
    # without a matching note, the mark can still never merge into the number
    assert layout.runs_to_inlines(built.runs)[-1] == ir.Text(text="^1")


def test_bold_italic_and_links_become_inline_runs() -> None:
    text = chars("Le ", 72, 100) + chars("résultat", 88.5, 100, font="Helvetica-Bold")
    text += chars(" est ", 132.5, 100) + chars("ici", 160, 100, font="Helvetica-Oblique")
    link_box = ("https://example.com/r", (159.0, 99.0, 177.0, 112.0))
    built = layout.make_line(text, [link_box])
    inlines = layout.runs_to_inlines(built.runs)
    assert inlines == [
        ir.Text(text="Le "),
        ir.Text(text="résultat", bold=True),
        ir.Text(text=" est "),
        ir.Link(href="https://example.com/r", children=[ir.Text(text="ici", italic=True)]),
    ]


# ---- list markers


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("• point", "bullet", 1),
        ("•Marché glued", "bullet", 1),  # no gap after the glyph (LibreOffice default)
        ("● point", "bullet", 1),
        ("○ point", "bullet", 1),
        ("■ point", "bullet", 1),
        ("◦ point", "bullet", 1),
        ("➢ point", "bullet", 1),
        (" point", "bullet", 1),  # Symbol-font bullet of Word-made PDFs
        ("� point", "bullet", 1),  # unmapped glyph opening a line
        ("- point", "bullet", 1),
        ("3. point", "decimal", 3),
        ("2) point", "decimal", 2),
        ("1.Développer glued", "decimal", 1),
        ("c) troisième", "letter", 3),  # ambiguous with roman 100: the sequence decides
        ("iv. quatrième", "roman", 4),
    ],
)
def test_list_markers(text: str, kind: str, value: int) -> None:
    marker = layout.list_marker(text)
    assert marker is not None and (marker.kind, marker.value) == (kind, value)


@pytest.mark.parametrize(
    "text",
    [
        "-5 % de croissance",
        "*note",
        "10.5 %",
        "2026. Une année",
        "1.2 Titre",
        "1.1Contexte",
        "Texte",
    ],
)
def test_not_list_markers(text: str) -> None:
    assert layout.list_marker(text) is None


def test_letter_markers_need_a_sequence() -> None:
    dupont = layout.list_marker("M. Dupont a signé le contrat.")
    assert dupont is not None and dupont.kind == "letter"
    assert not layout.is_marker_sequence([dupont])  # alone: a paragraph, not a list
    a, b = layout.list_marker("a) un"), layout.list_marker("b) deux")
    assert a is not None and b is not None and layout.is_marker_sequence([a, b])
    i, iii = layout.list_marker("i. un"), layout.list_marker("iii. trois")
    assert i is not None and iii is not None and not layout.is_marker_sequence([i, iii])
    romans = [layout.list_marker(t) for t in ("i. un", "ii. deux", "iii. trois")]
    assert all(romans) and layout.sequence_values([m for m in romans if m]) == [1, 2, 3]
    letters = [layout.list_marker(t) for t in ("c) trois", "d) quatre")]
    assert all(letters) and layout.sequence_values([m for m in letters if m]) == [3, 4]
    bullet = layout.list_marker("• seul")
    assert bullet is not None and layout.is_marker_sequence([bullet])


# ---- paragraphs


def test_join_dehyphenates_all_hyphen_kinds() -> None:
    for hyphen in ("-", chr(0x00AD), chr(0x2010)):  # hyphen, soft hyphen, U+2010
        lines = [line(f"Nous dévelop{hyphen}", top=100), line("pons des outils", top=114)]
        assert layout.join_lines(lines) == "Nous développons des outils"
    keep = [line("Rapport 2026-", top=100), line("Annexe", top=114)]  # uppercase next: kept
    assert layout.join_lines(keep) == "Rapport 2026- Annexe"


def test_paragraph_breaks_from_line_pitch_even_with_overlapping_boxes() -> None:
    # glyph boxes taller than the pitch (negative gaps): pitch 13, paragraph pitch 21
    tops = [100, 113, 126, 147, 160, 181]
    lines = [layout.Line.simple(f"ligne {i}", top=t, bottom=t + 15) for i, t in enumerate(tops)]
    groups = layout.group_paragraphs(lines, 11.0)
    assert [[ln.text for ln in g] for g in groups] == [
        ["ligne 0", "ligne 1", "ligne 2"],
        ["ligne 3", "ligne 4"],
        ["ligne 5"],
    ]


def test_first_line_indent_starts_a_paragraph() -> None:
    lines = [
        line("fin du paragraphe précédent", x0=72, top=100),
        line("Nouveau paragraphe", x0=90, top=113),
        line("suite", x0=72, top=126),
    ]
    groups = layout.group_paragraphs(lines, 11.0)
    assert [[ln.text for ln in g] for g in groups] == [
        ["fin du paragraphe précédent"],
        ["Nouveau paragraphe", "suite"],
    ]


def test_multiline_heading_stays_one_group() -> None:
    lines = [
        line("Analyse comparative des méthodes de", size=20, top=60, bold=True),
        line("conversion documentaire", size=20, top=84, bold=True),
        line("Texte du corps.", size=11, top=120),
    ]
    groups = layout.group_paragraphs(lines, 11.0)
    assert [len(g) for g in groups] == [2, 1]


def test_is_heading_signals() -> None:
    assert layout.is_heading(line("Titre", size=16), 11)
    assert layout.is_heading(line("Titre gras", size=12, bold=True), 11)
    assert not layout.is_heading(line("Titre gras même taille", size=11, bold=True), 11)
    assert not layout.is_heading(line("Une phrase qui finit par un point.", size=16), 11)


def test_indent_depths() -> None:
    assert layout.indent_depths([72, 90, 72, 108, 91]) == {72: 0, 90: 1, 108: 2, 91: 1}
