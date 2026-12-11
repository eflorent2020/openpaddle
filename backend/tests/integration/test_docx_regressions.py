"""Regressions from the Phase 3 review: constructs real Word documents use that the first
synthetic fixtures did not (each case lost content or produced wrong structure before)."""

from __future__ import annotations

import io

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

from app.documents import ir
from app.documents.docx.extractor import extract_docx
from app.documents.markdown.renderer import render
from tests.fixtures.docx_builders import add_part, append_to_body, rewrite_part, save

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def markdown_of(data: bytes) -> tuple[str, list[str]]:
    doc = extract_docx(data)
    result = render(doc)
    return result.markdown, [w.code for w in doc.warnings + result.warnings]


def body(*fragments: str) -> bytes:
    return append_to_body(save(Document()), list(fragments))


def p(inner: str) -> str:
    return f"<w:p {W}>{inner}</w:p>"


def r(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


# ---- 3. content inside wrappers is never dropped


def test_smart_tag_content_is_kept() -> None:
    xml = p(
        r("Signé le ")
        + '<w:smartTag w:uri="urn:schemas-microsoft-com:office:smarttags" w:element="date">'
        + r("12 mai 2026")
        + "</w:smartTag>"
        + r(".")
    )
    assert markdown_of(body(xml))[0] == "Signé le 12 mai 2026.\n"


def test_custom_xml_and_bidi_wrappers_are_kept() -> None:
    block = f'<w:customXml {W} w:element="clause"><w:p>{r("Clause.")}</w:p></w:customXml>'
    inline = p(
        f'<w:customXml w:element="nom">{r("Dupont")}</w:customXml><w:dir w:val="rtl">{r(" ok")}</w:dir>'
    )
    assert markdown_of(body(block, inline))[0] == "Clause.\n\nDupont ok\n"


def test_hyperlink_children_are_walked_fully() -> None:
    xml = p(
        '<w:hyperlink w:anchor="x">'
        + r("lien ")
        + f'<w:ins w:id="1" w:author="a">{r("inséré")}</w:ins>'
        + "</w:hyperlink>"
    )
    markdown, warnings = markdown_of(body(xml))
    assert markdown == "lien inséré\n"
    assert ir.TRACKED_CHANGES_ACCEPTED in warnings


MC = (
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:v="urn:schemas-microsoft-com:vml"'
)


def text_box_paragraph(text: str) -> str:
    """What Word 2010+ writes for a text box: DrawingML in mc:Choice, VML in mc:Fallback."""
    box = f"<w:txbxContent><w:p>{r(text)}</w:p></w:txbxContent>"
    return (
        f"<w:p {W} {MC}>" + r("Avant.") + "<w:r><mc:AlternateContent>"
        '<mc:Choice Requires="wps"><w:drawing><wp:anchor><wp:docPr id="1" name="Zone 1"/><a:graphic>'
        '<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        f"<wps:wsp><wps:txbx>{box}</wps:txbx><wps:bodyPr/></wps:wsp></a:graphicData></a:graphic>"
        "</wp:anchor></w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict><v:shape><v:textbox>{box}</v:textbox></v:shape></w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r></w:p>"
    )


def test_alternate_content_text_box_read_once_with_warning() -> None:
    markdown, warnings = markdown_of(body(text_box_paragraph("Texte encadré.")))
    assert markdown == "Avant.\n\nTexte encadré.\n"  # once: Choice only, not Fallback too
    assert ir.TEXTBOX_FLATTENED in warnings


def test_alternate_content_fallback_used_without_choice() -> None:
    xml = (
        f"<w:p {W} {MC}><w:r><mc:AlternateContent><mc:Fallback><w:pict><v:shape><v:textbox>"
        f"<w:txbxContent><w:p>{r('Seulement VML.')}</w:p></w:txbxContent>"
        "</v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"
    )
    assert markdown_of(body(xml))[0] == "Seulement VML.\n"


def _row(a: str, b: str) -> str:
    return f"<w:tr><w:tc><w:p>{r(a)}</w:p></w:tc><w:tc><w:p>{r(b)}</w:p></w:tc></w:tr>"


def _table(look: str, rows: str) -> str:
    return (
        f"<w:tbl {W}><w:tblPr><w:tblLook {look}/></w:tblPr>"
        "<w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>" + rows + "</w:tbl>"
    )


def test_content_controls_around_rows_and_cells_are_kept() -> None:
    rows = (
        _row("Nom", "Valeur")
        + f"<w:sdt><w:sdtContent>{_row('ligne', 'sdt')}</w:sdtContent></w:sdt>"
        + "<w:tr><w:tc><w:p>"
        + r("cellule")
        + f"</w:p></w:tc><w:sdt><w:sdtContent><w:tc><w:p>{r('sdt')}</w:p></w:tc></w:sdtContent></w:sdt></w:tr>"
        + f'<w:customXml w:element="ligne">{_row("custom", "xml")}</w:customXml>'
    )
    markdown = markdown_of(body(_table('w:firstRow="1"', rows)))[0]
    assert markdown == (
        "| Nom | Valeur |\n| --- | --- |\n| ligne | sdt |\n| cellule | sdt |\n| custom | xml |\n"
    )


# ---- 10. legacy tblLook bitmask


def test_legacy_tbllook_bitmask_marks_the_header_row() -> None:
    legacy = _table('w:val="04A0"', _row("Nom", "Valeur") + _row("a", "1"))  # 0x0020 set
    assert markdown_of(body(legacy))[0].startswith("| Nom | Valeur |\n| --- | --- |")
    no_header = _table('w:val="0400"', _row("Nom", "Valeur") + _row("a", "1"))  # 0x0020 clear
    assert markdown_of(body(no_header))[0].startswith("<table>")
    # the explicit attribute wins over the bitmask
    explicit_off = _table('w:val="04A0" w:firstRow="0"', _row("Nom", "Valeur") + _row("a", "1"))
    assert markdown_of(body(explicit_off))[0].startswith("<table>")


# ---- 5. outlineLvl 9 = body text


def test_outline_level_9_is_body_text() -> None:
    xml = p('<w:pPr><w:outlineLvl w:val="9"/></w:pPr>' + r("Corps."))
    assert markdown_of(body(xml))[0] == "Corps.\n"
    d = Document()
    heading = d.add_heading("Plus un titre", level=1)  # Heading1 style, outlineLvl 0 in the style
    heading._p.get_or_add_pPr().append(parse_xml(f'<w:outlineLvl {W} w:val="9"/>'))
    # Not a heading any more, but it keeps the Heading 1 style's bold font, as in Word.
    assert markdown_of(save(d))[0] == "**Plus un titre**\n"


# ---- 4. numbered headings + 11. numbering model


def _numbering_xml(*parts: str) -> bytes:
    return f"<w:numbering {W}>{''.join(parts)}</w:numbering>".encode()


def _abstract(aid: str, levels: str, extra: str = "") -> str:
    return f'<w:abstractNum w:abstractNumId="{aid}">{extra}{levels}</w:abstractNum>'


def _lvl(ilvl: int, fmt: str, text: str, start: int = 1) -> str:
    return (
        f'<w:lvl w:ilvl="{ilvl}"><w:start w:val="{start}"/><w:numFmt w:val="{fmt}"/>'
        f'<w:lvlText w:val="{text}"/></w:lvl>'
    )


def _with_numbering(data: bytes, xml: bytes) -> bytes:
    with_part = add_part(data, "word/numbering.xml", xml, reltype="numbering")
    return with_part


def _numpr(num_id: str, ilvl: int = 0) -> str:
    return f'<w:numPr><w:ilvl w:val="{ilvl}"/><w:numId w:val="{num_id}"/></w:numPr>'


def test_numbered_headings_stay_headings_with_their_number() -> None:
    numbering = _numbering_xml(
        _abstract("1", _lvl(0, "decimal", "%1.") + _lvl(1, "decimal", "%1.%2")),
        '<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>',
    )
    fragments = [
        p(f'<w:pPr><w:pStyle w:val="Heading1"/>{_numpr("1", 0)}</w:pPr>' + r("Introduction")),
        p(r("Texte.")),
        p(f'<w:pPr><w:pStyle w:val="Heading2"/>{_numpr("1", 1)}</w:pPr>' + r("Contexte")),
        p(f'<w:pPr><w:pStyle w:val="Heading2"/>{_numpr("1", 1)}</w:pPr>' + r("Objectifs")),
        p(f'<w:pPr><w:pStyle w:val="Heading1"/>{_numpr("1", 0)}</w:pPr>' + r("Méthode")),
        p(f'<w:pPr><w:pStyle w:val="Heading2"/>{_numpr("1", 1)}</w:pPr>' + r("Données")),
    ]
    data = _with_numbering(body(*fragments), numbering)
    assert markdown_of(data)[0] == (
        "# 1. Introduction\n\nTexte.\n\n## 1.1 Contexte\n\n## 1.2 Objectifs\n\n"
        "# 2. Méthode\n\n## 2.1 Données\n"
    )


def test_instances_of_one_abstract_list_share_counters() -> None:
    numbering = _numbering_xml(
        _abstract("1", _lvl(0, "decimal", "%1.")),
        '<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>',
        '<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>',
        # restarted instance: its own counters
        '<w:num w:numId="3"><w:abstractNumId w:val="1"/>'
        '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>',
    )
    fragments = [
        p(f"<w:pPr>{_numpr('1')}</w:pPr>" + r("un")),
        p(f"<w:pPr>{_numpr('1')}</w:pPr>" + r("deux")),
        p(r("Interruption.")),
        p(f"<w:pPr>{_numpr('2')}</w:pPr>" + r("trois")),  # same abstract list: continues
        p(r("Interruption.")),
        p(f"<w:pPr>{_numpr('3')}</w:pPr>" + r("un bis")),  # restart
    ]
    data = _with_numbering(body(*fragments), numbering)
    assert markdown_of(data)[0] == (
        "1. un\n2. deux\n\nInterruption.\n\n3. trois\n\nInterruption.\n\n1. un bis\n"
    )


def test_num_style_link_lists_use_the_linked_definition() -> None:
    numbering = _numbering_xml(
        # the list style's real definition: bullets
        _abstract("10", _lvl(0, "bullet", "•"), '<w:styleLink w:val="ListePuces"/>'),
        # the abstract list paragraphs use: only a link, no levels
        _abstract("11", "", '<w:numStyleLink w:val="ListePuces"/>'),
        '<w:num w:numId="10"><w:abstractNumId w:val="10"/></w:num>',
        '<w:num w:numId="11"><w:abstractNumId w:val="11"/></w:num>',
    )

    def add_list_style(root: etree._Element) -> None:
        root.append(
            etree.fromstring(
                f'<w:style {W} w:type="numbering" w:styleId="ListePuces"><w:name w:val="Liste puces"/>'
                f'<w:pPr><w:numPr><w:numId w:val="10"/></w:numPr></w:pPr></w:style>'
            )
        )

    data = body(*(p(f"<w:pPr>{_numpr('11')}</w:pPr>" + r(t)) for t in ("a", "b")))
    data = rewrite_part(_with_numbering(data, numbering), "word/styles.xml", add_list_style)
    assert markdown_of(data)[0] == "- a\n- b\n"


def test_numfmt_none_is_not_a_list() -> None:
    numbering = _numbering_xml(
        _abstract("1", _lvl(0, "none", "")),
        '<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>',
    )
    data = _with_numbering(
        body(p(f"<w:pPr>{_numpr('1')}</w:pPr>" + r("Sans marqueur."))), numbering
    )
    assert markdown_of(data)[0] == "Sans marqueur.\n"


def test_python_docx_numbered_heading_template() -> None:
    """Same case through python-docx's own template numbering (List Number's numId)."""
    d = Document()
    style_numpr = d.styles["List Number"].element.find(qn("w:pPr")).find(qn("w:numPr"))
    num_id = style_numpr.find(qn("w:numId")).get(qn("w:val"))
    for title in ("Introduction", "Contexte"):
        heading = d.add_heading(title, level=1)
        heading._p.get_or_add_pPr().append(
            parse_xml(f'<w:numPr {W}><w:ilvl w:val="0"/><w:numId w:val="{num_id}"/></w:numPr>')
        )
        d.add_paragraph("Texte.")
    buf = io.BytesIO()
    d.save(buf)
    markdown = markdown_of(buf.getvalue())[0]
    assert markdown == "# 1. Introduction\n\nTexte.\n\n# 2. Contexte\n\nTexte.\n"
    assert "1. #" not in markdown


# ---- low-priority review items


def _fld(kind: str) -> str:
    return f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'


def _instr(text: str) -> str:
    return f'<w:r><w:instrText xml:space="preserve">{text}</w:instrText></w:r>'


def test_nested_fields_keep_the_outer_result() -> None:
    # outer field result "Voir page " + nested PAGEREF result "3" + outer result continues
    xml = p(
        _fld("begin")
        + _instr(" REF _Ref1 \\h ")
        + _fld("separate")
        + r("Voir page ")
        + _fld("begin")
        + _instr(" PAGEREF _Ref1 ")
        + _fld("separate")
        + r("3")
        + _fld("end")
        + r(" du rapport")
        + _fld("end")
        + r(".")
    )
    assert markdown_of(body(xml))[0] == "Voir page 3 du rapport.\n"


def test_field_inside_an_instruction_is_hidden() -> None:
    # a field nested in the outer field's *instruction* is not display text
    xml = p(
        _fld("begin")
        + _instr(" IF ")
        + _fld("begin")
        + _instr(" DATE ")
        + _fld("separate")
        + r("CACHÉ")
        + _fld("end")
        + _instr(' = 1 "a" "b" ')
        + _fld("separate")
        + r("résultat")
        + _fld("end")
    )
    assert markdown_of(body(xml))[0] == "résultat\n"


def test_malformed_grid_span_does_not_crash() -> None:
    rows = (
        '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="deux"/></w:tcPr><w:p>' + r("a") + "</w:p></w:tc>"
        "<w:tc><w:p>" + r("b") + "</w:p></w:tc></w:tr>"
    )
    markdown = markdown_of(body(_table('w:firstRow="1"', rows)))[0]
    assert markdown == "| a | b |\n| --- | --- |\n"


def test_localized_title_style_recognized_by_its_builtin_name() -> None:
    def add_titre(root: etree._Element) -> None:
        root.append(
            etree.fromstring(
                f'<w:style {W} w:type="paragraph" w:styleId="Titre"><w:name w:val="Title"/></w:style>'
            )
        )

    data = rewrite_part(
        body(p('<w:pPr><w:pStyle w:val="Titre"/></w:pPr>' + r("Rapport annuel"))),
        "word/styles.xml",
        add_titre,
    )
    assert markdown_of(data)[0] == "# Rapport annuel\n"


def test_header_images_are_not_shipped_when_headers_are_excluded() -> None:
    from tests.fixtures.docx_builders import png_bytes

    d = Document()
    d.sections[0].header.paragraphs[0].add_run().add_picture(io.BytesIO(png_bytes((255, 0, 0))))
    d.add_paragraph().add_run().add_picture(io.BytesIO(png_bytes((0, 0, 255))))
    doc = extract_docx(save(d))
    assert [a.id for a in doc.assets] == ["img_001", "img_002"]  # body first, then header
    result = render(doc)
    assert result.asset_ids == ["img_001"]
    assert "asset:img_002" not in result.markdown
