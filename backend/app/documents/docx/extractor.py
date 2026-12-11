"""Native DOCX extraction: OOXML -> Document IR (PROMPT §3.1 / ARCHITECTURE §5.1).

python-docx opens the package; lxml walks `word/document.xml` in document order
(python-docx does not iterate paragraphs/tables in order nor resolve numbering).
Unsupported structures produce warnings, never failures. Tracked changes use the
accepted view (skip w:del, keep w:ins). OCR of embedded images is wired by the
conversion service in Phase 5 (assets are exposed here).
"""

from __future__ import annotations

import io
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from docx import Document as open_docx
from docx.document import Document as DocxDocument
from docx.opc.part import Part
from lxml import etree

from app.documents import ir
from app.documents.docx.numbering import NumberingResolver, NumberingState
from app.documents.docx.styles import RunFormat, StyleResolver
from app.documents.safety import ZipLimits, check_docx_package, parse_xml, sniff_image_format

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS = {"w": W_NS, "r": R_NS, "a": A_NS, "wp": WP_NS, "m": M_NS, "mc": MC_NS}

# Wrappers whose children are ordinary content (smart tags, custom XML markup, bidi runs):
# walked through transparently, never dropped.
_TRANSPARENT_INLINE = ("smartTag", "customXml", "dir", "bdo")


def w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def _tag(el: etree._Element) -> str:
    """Local name of an element; "" for XML comments and processing instructions (their
    `.tag` is not a string), so every walker skips them instead of crashing."""
    if not isinstance(el.tag, str):
        return ""
    return etree.QName(el).localname


@dataclass
class DocxExtractOptions:
    zip_limits: ZipLimits = field(default_factory=ZipLimits)
    words_per_page: int = 3000


class _Context:
    def __init__(self, doc: DocxDocument, options: DocxExtractOptions) -> None:
        self.doc = doc
        self.options = options
        styles_el = doc.styles.element if doc.styles is not None else None
        self.styles = StyleResolver(styles_el)
        self.numbering = NumberingResolver(
            self._part_element("/word/numbering.xml"), style_num_id=self.styles.style_num_id
        )
        self.state = NumberingState(self.numbering)
        self.warnings: list[ir.ConversionWarning] = []
        self.assets: list[ir.Asset] = []
        self.word_count = 0
        self._warned: set[str] = set()
        self.part: Part = doc.part  # the part whose relationships r:id values refer to

    def _find_part(self, partname: str) -> Part | None:
        for candidate in self.doc.part.package.iter_parts():
            if str(candidate.partname) == partname:
                part: Part = candidate  # python-docx is untyped (mypy override)
                return part
        return None

    def _part_element(self, partname: str) -> etree._Element | None:
        part = self._find_part(partname)
        return parse_xml(part.blob) if part is not None else None

    @contextmanager
    def in_part(self, part: Part) -> Iterator[None]:
        """Relationship ids (images, hyperlinks) are relative to the part being walked: a
        header's r:embed points into the header part's rels, not the document's."""
        saved = self.part
        self.part = part
        try:
            yield
        finally:
            self.part = saved

    def warn(self, code: str, message: str, once: bool = True) -> None:
        if once and code in self._warned:
            return
        self._warned.add(code)
        self.warnings.append(ir.ConversionWarning(code, message))

    def meta(self) -> ir.BlockMeta:
        return ir.BlockMeta(source="native")

    def add_asset(self, data: bytes, page_number: int | None = None) -> ir.Asset | None:
        fmt = sniff_image_format(data)
        if fmt is None:
            self.warn(ir.IMAGE_FORMAT_FALLBACK, "Embedded image format not recognized; skipped.")
            return None
        asset = ir.Asset(
            id=f"img_{len(self.assets) + 1:03d}", format=fmt, data=data, page_number=page_number
        )
        self.assets.append(asset)
        return asset


def extract_docx(
    data: bytes, *, filename: str | None = None, options: DocxExtractOptions | None = None
) -> ir.Document:
    opts = options if options is not None else DocxExtractOptions()
    check_docx_package(data, opts.zip_limits)
    doc = open_docx(io.BytesIO(data))
    ctx = _Context(doc, opts)

    blocks = _walk_blocks(doc.element.body, ctx)
    blocks.extend(_header_footer_blocks(doc, ctx))
    blocks.extend(_footnote_blocks(ctx))
    blocks.extend(_endnote_blocks(ctx))

    title = doc.core_properties.title or None
    page_count = math.ceil(ctx.word_count / opts.words_per_page) if ctx.word_count else 0
    return ir.Document(
        blocks=blocks,
        pages=[],  # DOCX has no fixed pagination
        metadata=ir.DocMetadata(
            format="docx", filename=filename, page_count=page_count, title=title
        ),
        warnings=ctx.warnings,
        assets=ctx.assets,
    )


# ---------------------------------------------------------------- containers


def _walk_blocks(container: etree._Element, ctx: _Context) -> list[ir.Block]:
    out: list[ir.Block] = []
    stack: list[tuple[str, int, ir.ListBlock]] = []
    for child in container:
        tag = _tag(child)
        if tag == "p":
            _paragraph(child, ctx, out, stack)
        elif tag == "tbl":
            stack.clear()
            out.append(_table(child, ctx))
        elif tag == "sdt":
            content = child.find(w("sdtContent"))
            if content is not None:
                out.extend(_walk_blocks(content, ctx))
        elif tag == "customXml":
            out.extend(_walk_blocks(child, ctx))
        elif tag == "AlternateContent":
            branch = _alternate_branch(child)
            if branch is not None:
                out.extend(_walk_blocks(branch, ctx))
        # sectPr and unknown elements: skip
    return out


def _int(value: str | None, default: int) -> int:
    """Lenient integer attribute: a malformed value falls back instead of crashing."""
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _alternate_branch(alt: etree._Element) -> etree._Element | None:
    """The one branch of `mc:AlternateContent` to read: the first `mc:Choice` (Word writes
    DrawingML/wps there, which we understand), else `mc:Fallback` (VML). Never both: they
    hold the same content twice."""
    choice = alt.find(f"{{{MC_NS}}}Choice")
    if choice is not None:
        return choice
    return alt.find(f"{{{MC_NS}}}Fallback")


def _paragraph(
    p: etree._Element,
    ctx: _Context,
    out: list[ir.Block],
    stack: list[tuple[str, int, ir.ListBlock]],
) -> None:
    p_style = p.find(f"{w('pPr')}/{w('pStyle')}")
    style_id = p_style.get(w("val")) if p_style is not None else None
    numpr = ctx.styles.paragraph_numpr(p, style_id)
    num_id: str | None = numpr[0] if numpr else None
    ilvl: int = numpr[1] if numpr else 0

    heading_level = ctx.styles.heading_level(p, style_id)
    label = ""
    number = 0
    if num_id is not None:
        # Advance even when not rendered as a list item, so later numbers stay right.
        number = ctx.state.advance(num_id, ilvl)
        if heading_level is not None:
            label = ctx.state.label(num_id, ilvl)

    blocks = _paragraph_blocks(p, ctx, style_id, heading_level, label)
    if not blocks:
        return

    # Numbered headings (Word's multilevel lists linked to Heading styles) stay headings, with
    # their visible number as text ("# 2.1 Contexte"), not list items. numFmt `none` shows no
    # marker: a plain paragraph.
    if num_id is None or heading_level is not None or not ctx.numbering.is_list(num_id, ilvl):
        stack.clear()
        out.extend(blocks)
        return

    ordered = ctx.numbering.is_ordered(num_id, ilvl)
    while stack and (stack[-1][1] > ilvl or (stack[-1][1] == ilvl and stack[-1][0] != num_id)):
        stack.pop()
    if stack and stack[-1][0] == num_id and stack[-1][1] == ilvl:
        stack[-1][2].items.append(ir.ListItem(blocks=blocks))
        return
    new_list = ir.ListBlock(
        meta=ctx.meta(),
        ordered=ordered,
        start=number,
        items=[ir.ListItem(blocks=blocks)],
    )
    if stack:
        parent = stack[-1][2]
        if parent.items:
            parent.items[-1].blocks.append(new_list)
        else:
            parent.items.append(ir.ListItem(blocks=[new_list]))
    else:
        out.append(new_list)
    stack.append((num_id, ilvl, new_list))


# ---------------------------------------------------------------- paragraphs


def _paragraph_blocks(
    p: etree._Element,
    ctx: _Context,
    style_id: str | None,
    heading_level: int | None = None,
    label: str = "",
) -> list[ir.Block]:
    out: list[ir.Block] = []
    inlines: list[ir.Inline] = []
    # One entry per open complex field (fldChar begin..end): False while reading its
    # instruction, True once past `separate` (its displayed result). Text is shown only when
    # every open field is in its result: a nested field inside an outer result shows its own
    # result, and the outer result continues after the inner field ends.
    fields: list[bool] = []

    def flush() -> None:
        nonlocal inlines
        merged = _merge_runs(inlines)
        if merged:
            out.append(ir.Paragraph(meta=ctx.meta(), inlines=merged))
        inlines = []

    def emit_block(block: ir.Block) -> None:
        flush()
        out.append(block)

    def walk_run(r: etree._Element) -> None:
        rpr = r.find(w("rPr"))
        r_style = rpr.find(w("rStyle")) if rpr is not None else None
        r_style_id = r_style.get(w("val")) if r_style is not None else None
        fmt = ctx.styles.run_format(style_id, r_style_id, rpr)
        for child in r:
            run_child(child, fmt)

    def run_child(child: etree._Element, fmt: RunFormat) -> None:
        tag = _tag(child)
        if tag == "AlternateContent":
            branch = _alternate_branch(child)
            if branch is not None:
                for sub_child in branch:
                    run_child(sub_child, fmt)
            return
        if tag == "fldChar":
            kind = child.get(w("fldCharType"))
            if kind == "begin":
                fields.append(False)
            elif kind == "separate" and fields:
                fields[-1] = True
            elif kind == "end" and fields:
                fields.pop()
            return
        if tag == "instrText":
            return
        if not all(fields):
            return  # field instruction, not display text
        if fmt.hidden:
            return
        if tag == "t":
            text = child.text or ""
            ctx.word_count += len(text.split())
            inlines.append(
                ir.Text(
                    text=text,
                    bold=fmt.bold,
                    italic=fmt.italic,
                    underline=fmt.underline,
                    strike=fmt.strike,
                )
            )
        elif tag == "br":
            if child.get(w("type")) == "page":
                emit_block(ir.PageBreak(meta=ctx.meta()))
            else:
                inlines.append(ir.LineBreak())
        elif tag == "cr":
            inlines.append(ir.LineBreak())
        elif tag == "tab":
            inlines.append(ir.Text(text=" "))
        elif tag == "noBreakHyphen":
            inlines.append(ir.Text(text="-"))
        elif tag == "softHyphen":
            return
        elif tag == "footnoteReference":
            ref_id = child.get(w("id"))
            if ref_id is not None:
                inlines.append(ir.FootnoteRef(id=ref_id))
        elif tag == "endnoteReference":
            ctx.warn(ir.ENDNOTES_APPENDED, "Endnotes appended at the end of the document.")
        elif tag in ("drawing", "pict", "object"):
            for block in _drawing_blocks(child, ctx):
                emit_block(block)
        # sym, ruby, etc.: skipped

    def walk(container: etree._Element) -> None:
        for child in container:
            tag = _tag(child)
            if tag == "r":
                walk_run(child)
            elif tag == "hyperlink":
                rid = child.get(f"{{{R_NS}}}id")
                children: list[ir.Inline] = []
                saved = inlines.copy()
                inlines.clear()
                # The whole subtree, not only direct runs: links can hold tracked changes,
                # fields, content controls, smart tags.
                walk(child)
                children = _merge_runs(inlines)
                inlines.clear()
                inlines.extend(saved)
                href = _hyperlink_target(rid, child.get(w("anchor")), ctx)
                if href is not None and children:
                    inlines.append(ir.Link(href=href, children=children))
                else:
                    # Internal (bookmark) links become plain text: drop the underline the
                    # Hyperlink character style gives them, as the renderer does for links.
                    inlines.extend(_without_underline(children))
            elif tag in ("ins", "moveTo"):
                ctx.warn(
                    ir.TRACKED_CHANGES_ACCEPTED,
                    "Tracked changes resolved to the accepted view.",
                )
                walk(child)
            elif tag in ("del", "moveFrom"):
                ctx.warn(
                    ir.TRACKED_CHANGES_ACCEPTED,
                    "Tracked changes resolved to the accepted view.",
                )
            elif tag == "fldSimple" or tag in _TRANSPARENT_INLINE:
                walk(child)
            elif tag == "AlternateContent":
                branch = _alternate_branch(child)
                if branch is not None:
                    walk(branch)
            elif tag == "sdt":
                content = child.find(w("sdtContent"))
                if content is not None:
                    walk(content)
            elif tag in ("oMath", "oMathPara"):
                text = "".join(t.text or "" for t in child.iter(f"{{{M_NS}}}t"))
                if text:
                    ctx.warn(ir.EQUATION_FLATTENED, "Equations converted to plain text.")
                    inlines.append(ir.Text(text=text))
            elif tag in ("commentRangeStart", "commentRangeEnd", "commentReference"):
                ctx.warn(ir.COMMENTS_IGNORED, "Comments ignored.")
            elif tag in ("bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd"):
                continue
            elif tag in ("drawing", "pict", "object"):
                for block in _drawing_blocks(child, ctx):
                    emit_block(block)

    walk(p)
    flush()
    if heading_level is not None and out and isinstance(out[0], ir.Paragraph):
        first = out[0]
        inlines = _strip_bold(first.inlines)
        if label:
            inlines = [ir.Text(text=label + " "), *inlines]
        out[0] = ir.Heading(meta=first.meta, level=heading_level, inlines=_merge_runs(inlines))
    return out


def _strip_bold(inlines: list[ir.Inline]) -> list[ir.Inline]:
    """Heading levels already convey emphasis; drop style-inherited bold."""
    out: list[ir.Inline] = []
    for node in inlines:
        if isinstance(node, ir.Text):
            out.append(
                ir.Text(
                    text=node.text,
                    bold=False,
                    italic=node.italic,
                    underline=node.underline,
                    strike=node.strike,
                    code=node.code,
                )
            )
        elif isinstance(node, ir.Link):
            out.append(ir.Link(href=node.href, children=_strip_bold(node.children)))
        else:
            out.append(node)
    return out


def _hyperlink_target(rid: str | None, anchor: str | None, ctx: _Context) -> str | None:
    """External target, with Word's separate `w:anchor` appended as the URL fragment
    (`r:id` -> http://foo.com/ + `w:anchor="intro"` -> http://foo.com/#intro). Internal
    (bookmark-only) links -> None: rendered as plain text."""
    if rid is None:
        return None
    rel = ctx.part.rels.get(rid)
    if rel is None or not rel.is_external:
        return None
    target = str(rel.target_ref)
    if anchor and "#" not in target:
        target = f"{target}#{anchor}"
    return target


def _without_underline(inlines: list[ir.Inline]) -> list[ir.Inline]:
    return [
        ir.Text(
            text=node.text,
            bold=node.bold,
            italic=node.italic,
            underline=False,
            strike=node.strike,
            code=node.code,
        )
        if isinstance(node, ir.Text)
        else node
        for node in inlines
    ]


def _merge_runs(inlines: list[ir.Inline]) -> list[ir.Inline]:
    merged: list[ir.Inline] = []
    for node in inlines:
        if (
            isinstance(node, ir.Text)
            and merged
            and isinstance(merged[-1], ir.Text)
            and (node.bold, node.italic, node.underline, node.strike, node.code)
            == (
                merged[-1].bold,
                merged[-1].italic,
                merged[-1].underline,
                merged[-1].strike,
                merged[-1].code,
            )
        ):
            merged[-1] = ir.Text(
                text=merged[-1].text + node.text,
                bold=node.bold,
                italic=node.italic,
                underline=node.underline,
                strike=node.strike,
                code=node.code,
            )
        else:
            merged.append(node)
    return merged


# ---------------------------------------------------------------- drawings


def _drawing_blocks(el: etree._Element, ctx: _Context) -> list[ir.Block]:
    out: list[ir.Block] = []
    uri = ""
    graphic_data = el.find(f".//{{{A_NS}}}graphicData")
    if graphic_data is not None:
        uri = graphic_data.get("uri") or ""
    if "chart" in uri:
        ctx.warn(ir.CHART_IGNORED, "Charts ignored.")
        return out
    if "diagram" in uri:
        ctx.warn(ir.SMARTART_IGNORED, "SmartArt ignored.")
        return out
    if _tag(el) == "object":
        ctx.warn(ir.OLE_IGNORED, "OLE objects ignored.")
        return out

    for blip in el.iter(f"{{{A_NS}}}blip"):
        rid = blip.get(f"{{{R_NS}}}embed")
        if rid is None:
            if blip.get(f"{{{R_NS}}}link") is not None:
                ctx.warn(ir.IMAGE_FORMAT_FALLBACK, "External linked images are not fetched.")
            continue
        part = ctx.part.related_parts.get(rid)
        if part is None:
            continue
        asset = ctx.add_asset(part.blob)
        if asset is None:
            continue
        alt = ""
        doc_pr = el.find(f".//{{{WP_NS}}}docPr")
        if doc_pr is not None:
            alt = doc_pr.get("descr") or doc_pr.get("title") or ""
        out.append(ir.Image(meta=ctx.meta(), asset_id=asset.id, alt=alt))

    for txbx in el.iter(w("txbxContent")):
        ctx.warn(ir.TEXTBOX_FLATTENED, "Text box content flattened in anchor order.")
        out.extend(_walk_blocks(txbx, ctx))
    return out


# ---------------------------------------------------------------- tables


def _wrapped_children(container: etree._Element, tag: str) -> list[etree._Element]:
    """Direct `tag` children, also those wrapped in content controls (`w:sdt/w:sdtContent`)
    or custom XML (`w:customXml`): table rows and cells can be wrapped like paragraphs."""
    found: list[etree._Element] = []
    for child in container:
        name = _tag(child)
        if name == tag:
            found.append(child)
        elif name == "sdt":
            content = child.find(w("sdtContent"))
            if content is not None:
                found.extend(_wrapped_children(content, tag))
        elif name == "customXml":
            found.extend(_wrapped_children(child, tag))
    return found


def _first_row_is_header(tbl: etree._Element) -> bool:
    """`w:tblLook`: the `w:firstRow` attribute (Word 2010+) or, when absent, the legacy
    `w:val` hex bitmask (Word 2007), where 0x0020 = first-row formatting."""
    look = tbl.find(f"{w('tblPr')}/{w('tblLook')}")
    if look is None:
        return False
    first_row = look.get(w("firstRow"))
    if first_row is not None:
        return first_row.lower() in ("1", "true", "on")
    try:
        return bool(int(look.get(w("val")) or "0", 16) & 0x0020)
    except ValueError:
        return False


def _table(tbl: etree._Element, ctx: _Context) -> ir.Table:
    first_row_header = _first_row_is_header(tbl)
    rows: list[list[ir.Cell]] = []
    anchors: dict[int, ir.Cell] = {}
    for row_index, tr in enumerate(_wrapped_children(tbl, "tr")):
        header_prop = tr.find(f"{w('trPr')}/{w('tblHeader')}") is not None
        is_header = header_prop or (first_row_header and row_index == 0)
        cells: list[ir.Cell] = []
        col = 0
        # w:gridBefore / w:gridAfter: grid columns the row skips before/after its cells.
        # Kept as empty spanning cells so the real cells stay in their columns.
        tr_pr = tr.find(w("trPr"))
        grid_before = grid_after = 0
        if tr_pr is not None:
            before_el, after_el = tr_pr.find(w("gridBefore")), tr_pr.find(w("gridAfter"))
            grid_before = _int(before_el.get(w("val")), 0) if before_el is not None else 0
            grid_after = _int(after_el.get(w("val")), 0) if after_el is not None else 0
        if grid_before > 0:
            cells.append(ir.Cell(blocks=[], colspan=grid_before, is_header=is_header))
            col += grid_before
        for tc in _wrapped_children(tr, "tc"):
            tc_pr = tc.find(w("tcPr"))
            grid_span = 1
            v_merge: str | None = None
            if tc_pr is not None:
                span_el = tc_pr.find(w("gridSpan"))
                if span_el is not None:
                    grid_span = max(1, _int(span_el.get(w("val")), 1))
                merge_el = tc_pr.find(w("vMerge"))
                if merge_el is not None:
                    v_merge = merge_el.get(w("val")) or "continue"
            if v_merge == "continue":
                anchor = anchors.get(col)
                if anchor is not None:
                    anchor.rowspan += 1
                col += grid_span
                continue
            cell_blocks = _walk_blocks(tc, ctx)
            cell = ir.Cell(blocks=cell_blocks, colspan=grid_span, is_header=is_header)
            cells.append(cell)
            if v_merge == "restart":
                anchors[col] = cell
            else:
                anchors.pop(col, None)
            col += grid_span
        if grid_after > 0:
            cells.append(ir.Cell(blocks=[], colspan=grid_after, is_header=is_header))
        rows.append(cells)
    return ir.Table(meta=ctx.meta(), rows=rows)


# ---------------------------------------------------------------- headers / notes


def _header_footer_blocks(doc: DocxDocument, ctx: _Context) -> list[ir.Block]:
    out: list[ir.Block] = []
    if not doc.sections:
        return out
    section = doc.sections[0]
    for container, cls in ((section.header, ir.Header), (section.footer, ir.Footer)):
        if container.is_linked_to_previous:
            continue
        element = getattr(container, "_element", None)
        if element is None:
            continue
        with ctx.in_part(container.part):
            blocks = _walk_blocks(element, ctx)
        if blocks:
            out.append(cls(meta=ctx.meta(), blocks=blocks))
    return out


def _note_blocks(ctx: _Context, partname: str, tag: str) -> list[tuple[str, list[ir.Block]]]:
    part = ctx._find_part(partname)
    if part is None:
        return []
    element = parse_xml(part.blob)
    notes: list[tuple[str, list[ir.Block]]] = []
    for note in element.findall(w(tag)):
        note_type = note.get(w("type"))
        if note_type in ("separator", "continuationSeparator", "continuationNotice"):
            continue
        note_id = note.get(w("id"))
        if note_id is None:
            continue
        with ctx.in_part(part):
            blocks = _walk_blocks(note, ctx)
        if blocks:
            notes.append((note_id, blocks))
    return notes


def _footnote_blocks(ctx: _Context) -> list[ir.Block]:
    return [
        ir.Footnote(meta=ctx.meta(), id=note_id, blocks=blocks)
        for note_id, blocks in _note_blocks(ctx, "/word/footnotes.xml", "footnote")
    ]


def _endnote_blocks(ctx: _Context) -> list[ir.Block]:
    notes = _note_blocks(ctx, "/word/endnotes.xml", "endnote")
    if not notes:
        return []
    ctx.warn(ir.ENDNOTES_APPENDED, "Endnotes appended at the end of the document.")
    out: list[ir.Block] = [ir.Heading(meta=ctx.meta(), level=2, inlines=[ir.Text(text="Endnotes")])]
    for note_id, blocks in notes:
        out.append(
            ir.Paragraph(meta=ctx.meta(), inlines=[ir.Text(text=f"[{note_id}] ", bold=True)])
        )
        out.extend(blocks)
    return out
