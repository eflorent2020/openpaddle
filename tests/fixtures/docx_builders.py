"""DOCX fixtures generated in code (PROMPT §10): python-docx + raw OOXML injection.

Each builder returns .docx bytes covering one feature family for the golden tests.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable

from docx import Document
from docx.enum.text import WD_BREAK
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from lxml import etree
from PIL import Image

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def save(d: Document) -> bytes:
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def rewrite_part(data: bytes, partname: str, fn: Callable[[etree._Element], None]) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries[partname])
    fn(root)
    entries[partname] = etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return out.getvalue()


def add_part(data: bytes, partname: str, xml: bytes, reltype: str | None = None) -> bytes:
    """Add a part + content-type override + optional relationship from document.xml."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    entries[partname] = xml

    ct = etree.fromstring(entries["[Content_Types].xml"])
    override = etree.SubElement(ct, f"{{{CT_NS}}}Override")
    override.set("PartName", "/" + partname)
    override.set(
        "ContentType",
        "application/vnd.openxmlformats-officedocument.wordprocessingml."
        + partname.rsplit("/", 1)[-1].replace(".xml", "")
        + "+xml",
    )
    entries["[Content_Types].xml"] = etree.tostring(ct, xml_declaration=True, encoding="UTF-8")

    if reltype is not None:
        rels_name = "word/_rels/document.xml.rels"
        rels = etree.fromstring(entries[rels_name])
        ids = [int(el.get("Id", "rId0")[3:]) for el in rels if el.get("Id", "").startswith("rId")]
        rel = etree.SubElement(rels, f"{{{REL_NS}}}Relationship")
        rel.set("Id", f"rId{max(ids, default=0) + 1}")
        rel.set("Type", f"{R_NS}/{reltype}")
        rel.set("Target", partname.split("/", 1)[-1])
        entries[rels_name] = etree.tostring(rels, xml_declaration=True, encoding="UTF-8")

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return out.getvalue()


def append_to_body(data: bytes, xml_fragments: list[str]) -> bytes:
    def fn(root: etree._Element) -> None:
        body = root.find(qn("w:body"))
        assert body is not None
        sect_pr = body.find(qn("w:sectPr"))
        for fragment in xml_fragments:
            el = parse_xml(fragment)
            if sect_pr is not None:
                sect_pr.addprevious(el)
            else:
                body.append(el)

    return rewrite_part(data, "word/document.xml", fn)


def png_bytes(color: tuple[int, int, int], size: int = 8) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format="PNG")
    return buf.getvalue()


def add_hyperlink_rel(data: bytes, url: str) -> tuple[bytes, str]:
    rels_name = "word/_rels/document.xml.rels"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    rels = etree.fromstring(entries[rels_name])
    ids = [int(el.get("Id", "rId0")[3:]) for el in rels if el.get("Id", "").startswith("rId")]
    rid = f"rId{max(ids, default=0) + 1}"
    rel = etree.SubElement(rels, f"{{{REL_NS}}}Relationship")
    rel.set("Id", rid)
    rel.set("Type", f"{R_NS}/hyperlink")
    rel.set("Target", url)
    rel.set("TargetMode", "External")
    entries[rels_name] = etree.tostring(rels, xml_declaration=True, encoding="UTF-8")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return out.getvalue(), rid


# ---------------------------------------------------------------- builders


def build_headings() -> bytes:
    d = Document()
    d.add_heading("Titre du document", level=0)
    d.add_heading("Section une", level=1)
    d.add_heading("Sous-section", level=2)
    d.add_heading("Détail", level=3)
    d.add_paragraph("Texte courant.")
    data = save(d)

    def add_custom_style(root: etree._Element) -> None:
        style = parse_xml(
            f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="TitreCustom">'
            '<w:name w:val="Titre personnalisé"/>'
            '<w:pPr><w:outlineLvl w:val="1"/></w:pPr>'
            "</w:style>"
        )
        root.append(style)

    data = rewrite_part(data, "word/styles.xml", add_custom_style)
    return append_to_body(
        data,
        [
            f'<w:p {nsdecls("w")}><w:pPr><w:pStyle w:val="TitreCustom"/></w:pPr>'
            "<w:r><w:t>Titre localisé</w:t></w:r></w:p>",
            f'<w:p {nsdecls("w")}><w:pPr><w:outlineLvl w:val="4"/></w:pPr>'
            "<w:r><w:t>Niveau cinq direct</w:t></w:r></w:p>",
        ],
    )


def build_nested_lists() -> bytes:
    d = Document()
    data = save(d)

    def add_numbering(root: etree._Element) -> None:
        levels = "".join(
            f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="bullet"/>'
            '<w:lvlText w:val="•"/><w:lvlJc w:val="left"/></w:lvl>'
            for i in range(3)
        )
        root.append(
            parse_xml(
                f'<w:abstractNum {nsdecls("w")} w:abstractNumId="102">{levels}</w:abstractNum>'
            )
        )
        root.append(
            parse_xml(f'<w:num {nsdecls("w")} w:numId="102"><w:abstractNumId w:val="102"/></w:num>')
        )

    data = rewrite_part(data, "word/numbering.xml", add_numbering)
    fragments = []
    for text, ilvl in [("item A", 0), ("item A.1", 1), ("item A.2", 1), ("item B", 0)]:
        fragments.append(
            f'<w:p {nsdecls("w")}><w:pPr><w:numPr><w:ilvl w:val="{ilvl}"/>'
            f'<w:numId w:val="102"/></w:numPr></w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>'
        )
    return append_to_body(data, fragments)


def build_numbered_restart() -> bytes:
    d = Document()
    data = save(d)

    def add_numbering(root: etree._Element) -> None:
        root.append(
            parse_xml(
                f'<w:abstractNum {nsdecls("w")} w:abstractNumId="100">'
                '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
                '<w:lvlText w:val="%1."/><w:lvlJc w:val="left"/></w:lvl>'
                "</w:abstractNum>"
            )
        )
        root.append(
            parse_xml(f'<w:num {nsdecls("w")} w:numId="100"><w:abstractNumId w:val="100"/></w:num>')
        )
        root.append(
            parse_xml(
                f'<w:num {nsdecls("w")} w:numId="101"><w:abstractNumId w:val="100"/>'
                '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>'
                "</w:num>"
            )
        )

    data = rewrite_part(data, "word/numbering.xml", add_numbering)
    fragments = []
    for text in ["premier", "deuxième", "troisième"]:
        fragments.append(
            f'<w:p {nsdecls("w")}><w:pPr><w:numPr><w:ilvl w:val="0"/>'
            '<w:numId w:val="100"/></w:numPr></w:pPr><w:r><w:t>' + text + "</w:t></w:r></w:p>"
        )
    fragments.append(f"<w:p {nsdecls('w')}><w:r><w:t>Interlude.</w:t></w:r></w:p>")
    for text in ["nouveau un", "nouveau deux"]:
        fragments.append(
            f'<w:p {nsdecls("w")}><w:pPr><w:numPr><w:ilvl w:val="0"/>'
            '<w:numId w:val="101"/></w:numPr></w:pPr><w:r><w:t>' + text + "</w:t></w:r></w:p>"
        )
    fragments.append(
        f'<w:p {nsdecls("w")}><w:pPr><w:numPr><w:ilvl w:val="0"/>'
        '<w:numId w:val="100"/></w:numPr></w:pPr><w:r><w:t>quatrième (continue)</w:t></w:r></w:p>'
    )
    return append_to_body(data, fragments)


def build_runs() -> bytes:
    d = Document()
    p = d.add_paragraph()
    p.add_run("gras").bold = True
    p.add_run(" et ")
    p.add_run("italique").italic = True
    p.add_run(" et ")
    r = p.add_run("souligné")
    r.underline = True
    p.add_run(" et ")
    p.add_run("barré").font.strike = True
    p.add_run(" et ")
    r = p.add_run("gras-italique")
    r.bold = True
    r.italic = True
    p.add_run(".")
    p2 = d.add_paragraph()
    p2.add_run("adjacent ")
    p2.add_run("même format")
    return save(d)


def build_escaping() -> bytes:
    d = Document()
    d.add_paragraph("a * b _ c [d] (e) `f` \\ g <h> | i ~~j~~")
    d.add_paragraph("# pas un titre")
    d.add_paragraph("> pas une citation")
    d.add_paragraph("- pas une liste")
    d.add_paragraph("1. pas une liste ordonnée")
    d.add_paragraph("snake_case_word et 10.5 %")
    return save(d)


def build_hyperlinks() -> bytes:
    d = Document()
    d.add_paragraph("Voir ")
    data = save(d)
    data, rid = add_hyperlink_rel(data, "https://example.com/rapport")

    def fn(root: etree._Element) -> None:
        body = root.find(qn("w:body"))
        assert body is not None
        first_p = body.find(qn("w:p"))
        assert first_p is not None
        first_p.append(
            parse_xml(
                f'<w:hyperlink {nsdecls("w", "r")} r:id="{rid}">'
                '<w:r><w:rPr><w:color w:val="0000FF"/><w:u w:val="single"/></w:rPr>'
                "<w:t>le rapport</w:t></w:r></w:hyperlink>"
            )
        )
        first_p.append(parse_xml(f"<w:r {nsdecls('w')}><w:t> en ligne.</w:t></w:r>"))

    return rewrite_part(data, "word/document.xml", fn)


def build_merged_tables() -> bytes:
    d = Document()
    t = d.add_table(rows=3, cols=3)
    texts = [
        ["En-tête fusionné", "", "C"],
        ["Fusion verticale", "b1", "c1"],
        ["", "b2", "c2"],
    ]
    for i, row in enumerate(texts):
        for j, text in enumerate(row):
            t.cell(i, j).text = text
    data = save(d)

    def fn(root: etree._Element) -> None:
        tbl = root.find(f".//{qn('w:tbl')}")
        assert tbl is not None
        rows = tbl.findall(qn("w:tr"))
        # row 0: first cell spans 2 columns, drop the second
        cells0 = rows[0].findall(qn("w:tc"))
        tc_pr = cells0[0].find(qn("w:tcPr"))
        assert tc_pr is not None
        tc_pr.append(parse_xml(f'<w:gridSpan {nsdecls("w")} w:val="2"/>'))
        rows[0].remove(cells0[1])
        # rows 1-2: vertical merge on column 0
        for row, kind in ((rows[1], "restart"), (rows[2], "continue")):
            cell = row.findall(qn("w:tc"))[0]
            pr = cell.find(qn("w:tcPr"))
            assert pr is not None
            pr.append(parse_xml(f'<w:vMerge {nsdecls("w")} w:val="{kind}"/>'))

    return rewrite_part(data, "word/document.xml", fn)


def build_nested_tables() -> bytes:
    d = Document()
    outer = d.add_table(rows=2, cols=2)
    outer.cell(0, 1).text = "Extérieur"
    outer.cell(1, 0).text = "Sous le tableau"
    inner = outer.cell(0, 0).add_table(rows=2, cols=2)
    inner.cell(0, 0).text = "a"
    inner.cell(0, 1).text = "b"
    inner.cell(1, 0).text = "c"
    inner.cell(1, 1).text = "d"
    return save(d)


def build_images() -> bytes:
    d = Document()
    d.add_paragraph("Avant les images.")
    d.add_picture(io.BytesIO(png_bytes((255, 0, 0))), width=None)
    d.add_picture(io.BytesIO(png_bytes((0, 0, 255))))
    d.add_paragraph("Après les images.")
    data = save(d)

    def fn(root: etree._Element) -> None:
        doc_prs = root.findall(f".//{qn('wp:docPr')}")
        if doc_prs:
            doc_prs[0].set("descr", "Logo rouge")

    return rewrite_part(data, "word/document.xml", fn)


def build_headers_footers() -> bytes:
    d = Document()
    section = d.sections[0]
    section.header.paragraphs[0].text = "Société Exemple - Confidentiel"
    section.footer.paragraphs[0].text = "Page 1 sur 1"
    d.add_paragraph("Corps du document.")
    return save(d)


def build_footnotes_endnotes() -> bytes:
    d = Document()
    d.add_paragraph("Affirmation importante.")
    data = save(d)
    footnote_xml = (
        f"<w:footnotes {nsdecls('w')}>"
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
        '<w:footnote w:id="1"><w:p><w:r><w:t>Note de bas de page.</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    ).encode()
    endnote_xml = (
        f"<w:endnotes {nsdecls('w')}>"
        '<w:endnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:endnote>'
        '<w:endnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:endnote>'
        '<w:endnote w:id="1"><w:p><w:r><w:t>Note de fin.</w:t></w:r></w:p></w:endnote>'
        "</w:endnotes>"
    ).encode()
    data = add_part(data, "word/footnotes.xml", footnote_xml, reltype="footnotes")
    data = add_part(data, "word/endnotes.xml", endnote_xml, reltype="endnotes")

    def fn(root: etree._Element) -> None:
        p = root.find(f".//{qn('w:p')}")
        assert p is not None
        p.append(parse_xml(f'<w:r {nsdecls("w")}><w:footnoteReference w:id="1"/></w:r>'))
        p.append(parse_xml(f"<w:r {nsdecls('w')}><w:t> Suite.</w:t></w:r>"))
        p.append(parse_xml(f'<w:r {nsdecls("w")}><w:endnoteReference w:id="1"/></w:r>'))

    return rewrite_part(data, "word/document.xml", fn)


def build_page_breaks() -> bytes:
    d = Document()
    p = d.add_paragraph("Avant la coupure.")
    p.add_run().add_break(WD_BREAK.PAGE)
    d.add_paragraph("Après la coupure.")
    return save(d)


def build_textboxes() -> bytes:
    d = Document()
    d.add_paragraph("Paragraphe principal.")
    data = save(d)
    drawing = (
        f"<w:p {nsdecls('w', 'wp', 'a')} "
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        "<w:r><w:drawing>"
        '<wp:inline distT="0" distB="0" distL="0" distR="0">'
        '<wp:extent cx="2000000" cy="800000"/><wp:docPr id="99" name="Zone 1"/>'
        "<a:graphic><a:graphicData "
        'uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        "<wps:wsp><wps:txbx><w:txbxContent>"
        "<w:p><w:r><w:t>Texte encadré.</w:t></w:r></w:p>"
        "</w:txbxContent></wps:txbx><wps:bodyPr/>"
        "</wps:wsp></a:graphicData></a:graphic></wp:inline>"
        "</w:drawing></w:r></w:p>"
    )
    return append_to_body(data, [drawing])


def build_tracked_changes() -> bytes:
    d = Document()
    d.add_paragraph("Version ")
    data = save(d)

    def fn(root: etree._Element) -> None:
        p = root.find(f".//{qn('w:p')}")
        assert p is not None
        p.append(
            parse_xml(
                f'<w:del {nsdecls("w")} w:id="1" w:author="A" w:date="2026-01-01T00:00:00Z">'
                "<w:r><w:delText>supprimé</w:delText></w:r></w:del>"
            )
        )
        p.append(
            parse_xml(
                f'<w:ins {nsdecls("w")} w:id="2" w:author="A" w:date="2026-01-01T00:00:00Z">'
                "<w:r><w:t>accepté</w:t></w:r></w:ins>"
            )
        )
        p.append(parse_xml(f"<w:r {nsdecls('w')}><w:t>.</w:t></w:r>"))

    return rewrite_part(data, "word/document.xml", fn)


def build_equations() -> bytes:
    d = Document()
    d.add_paragraph("Énergie : ")
    data = save(d)

    def fn(root: etree._Element) -> None:
        p = root.find(f".//{qn('w:p')}")
        assert p is not None
        p.append(parse_xml(f"<m:oMath {nsdecls('m')}><m:r><m:t>E=mc2</m:t></m:r></m:oMath>"))

    return rewrite_part(data, "word/document.xml", fn)


def build_sdt_hidden_comments() -> bytes:
    d = Document()
    data = save(d)
    fragments = [
        f"<w:sdt {nsdecls('w')}><w:sdtContent>"
        "<w:p><w:r><w:t>Dans un contrôle de contenu.</w:t></w:r></w:p>"
        "</w:sdtContent></w:sdt>",
        f"<w:p {nsdecls('w')}>"
        '<w:commentRangeStart w:id="1"/>'
        "<w:r><w:t>Visible.</w:t></w:r>"
        "<w:r><w:rPr><w:vanish/></w:rPr><w:t>Caché.</w:t></w:r>"
        '<w:commentRangeEnd w:id="1"/>'
        '<w:r><w:commentReference w:id="1"/></w:r>'
        "</w:p>",
    ]
    return append_to_body(data, fragments)


BUILDERS: dict[str, Callable[[], bytes]] = {
    "headings": build_headings,
    "nested_lists": build_nested_lists,
    "numbered_restart": build_numbered_restart,
    "runs": build_runs,
    "escaping": build_escaping,
    "hyperlinks": build_hyperlinks,
    "merged_tables": build_merged_tables,
    "nested_tables": build_nested_tables,
    "images": build_images,
    "headers_footers": build_headers_footers,
    "footnotes_endnotes": build_footnotes_endnotes,
    "page_breaks": build_page_breaks,
    "textboxes": build_textboxes,
    "tracked_changes": build_tracked_changes,
    "equations": build_equations,
    "sdt_hidden_comments": build_sdt_hidden_comments,
}


def image_bytes_sized(color: tuple[int, int, int], size: int, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format=fmt)
    return buf.getvalue()


def build_images_for_ocr() -> bytes:
    """OCR candidates: a body image and one inside a table cell (200 px); not candidates:
    a 16 px icon and a GIF (an accepted DOCX image, not an OCR input)."""
    d = Document()
    d.add_paragraph("Avant les images.")
    d.add_picture(io.BytesIO(image_bytes_sized((255, 0, 0), 200)))
    d.add_picture(io.BytesIO(image_bytes_sized((0, 255, 0), 16)))
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).paragraphs[0].add_run().add_picture(
        io.BytesIO(image_bytes_sized((0, 0, 255), 200))
    )
    table.cell(0, 1).paragraphs[0].text = "Légende"
    d.add_picture(io.BytesIO(image_bytes_sized((9, 9, 9), 200, fmt="GIF")))
    d.add_paragraph("Après les images.")
    return save(d)
