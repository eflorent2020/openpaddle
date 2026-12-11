"""Single deterministic GFM renderer for every source (ARCHITECTURE §4).

Same IR + same options -> byte-identical Markdown. NFC normalization, collapsed
whitespace, exactly one blank line between blocks, trailing newline.
"""

from __future__ import annotations

import base64
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Literal

from app.documents import ir
from app.documents.markdown.escape import (
    collapse_whitespace,
    escape_text,
    escape_url,
    html_escape,
    pipe_cell,
    safe_href,
)

ImagesMode = Literal["none", "reference", "embed"]


@dataclass
class RenderOptions:
    images: ImagesMode = "reference"
    html_allowed: bool = True
    page_markers: bool = False
    include_headers_footers: bool = False


@dataclass
class RenderResult:
    markdown: str
    warnings: list[ir.ConversionWarning] = field(default_factory=list)
    # Assets the Markdown references (`asset:<id>`, images="reference"), in first-use order.
    # The response's assets[] carries only these: an image that is not rendered (e.g. a
    # header logo with include_headers_footers=false) is not shipped.
    asset_ids: list[str] = field(default_factory=list)


def render(doc: ir.Document, options: RenderOptions | None = None) -> RenderResult:
    opts = options if options is not None else RenderOptions()
    ctx = _Context(doc, opts)

    body: list[str] = []
    footnotes: list[ir.Footnote] = []
    headers: list[ir.Header] = []
    footers: list[ir.Footer] = []
    last_page: int | None = None

    blocks = doc.blocks if opts.page_markers else _join_across_pages(doc.blocks)
    for block in blocks:
        if isinstance(block, ir.Footnote):
            footnotes.append(block)
            continue
        if isinstance(block, ir.Header):
            headers.append(block)
            continue
        if isinstance(block, ir.Footer):
            footers.append(block)
            continue
        page = block.meta.page_number
        if opts.page_markers and page is not None and page != last_page:
            body.append(f"<!-- page: {page} -->")
            last_page = page
        rendered = ctx.block(block)
        if rendered:
            body.append(rendered)

    if footnotes:
        body.append(ctx.footnote_definitions(footnotes))

    if opts.include_headers_footers:
        for title, furniture in (("Headers", headers), ("Footers", footers)):
            texts = _dedupe(ctx.block(b) for b in furniture)
            if texts:
                body.append(f"## {title}\n\n" + "\n\n".join(texts))
    elif any(h.blocks for h in headers) or any(f.blocks for f in footers):
        ctx.warn(ir.HEADER_FOOTER_REMOVED, "Headers/footers removed from the body.")

    markdown = _finalize("\n\n".join(part for part in body if part))
    return RenderResult(markdown=markdown, warnings=ctx.warnings, asset_ids=ctx.asset_ids)


_FENCE = re.compile(r"^ *(`{3,}|~{3,})")


def _finalize(text: str) -> str:
    """NFC; at most one blank line in a row; trailing spaces stripped except hard breaks.
    Lines inside fenced code blocks are left exactly as they are (blank lines, spaces)."""
    text = unicodedata.normalize("NFC", text)
    lines: list[str] = []
    fence: str | None = None  # the opening fence while inside a code block
    for line in text.split("\n"):
        match = _FENCE.match(line)
        if fence is not None:
            lines.append(line)
            closing = (
                match is not None
                and match.group(1)[0] == fence[0]
                and len(match.group(1)) >= len(fence)
                and not line.strip().strip(fence[0])  # a closing fence has nothing after it
            )
            if closing:
                fence = None
            continue
        if match:
            fence = match.group(1)
        stripped = line.rstrip(" \t")
        if not stripped and lines and not lines[-1].strip():
            continue  # collapse blank-line runs outside code
        if line.endswith("  ") and stripped and fence is None:
            lines.append(stripped + "  ")
        else:
            lines.append(stripped)
    text = "\n".join(lines).strip("\n")
    return text + "\n" if text else ""


def _dedupe(rendered: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for text in rendered:
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


_TERMINAL = '.!?:;…»"”)'


def _plain_text(inlines: list[ir.Inline]) -> str:
    out: list[str] = []
    for node in inlines:
        if isinstance(node, ir.Text):
            out.append(node.text)
        elif isinstance(node, ir.Link):
            out.append(_plain_text(node.children))
    return "".join(out)


def _join_across_pages(blocks: list[ir.Block]) -> list[ir.Block]:
    """ARCHITECTURE §4: a native paragraph cut by a page break is one paragraph again.
    Joined when the paragraph ending page N has no terminal punctuation and the next
    block — the first of page N+1 — is a paragraph starting lowercase. De-hyphenated like
    line joins. OCR pages are never joined (their text order is the engine's). Not applied
    with page markers: the marker must sit between the two parts."""
    out: list[ir.Block] = []
    for block in blocks:
        prev = out[-1] if out else None
        if (
            isinstance(block, ir.Paragraph)
            and isinstance(prev, ir.Paragraph)
            and prev.meta.source == block.meta.source == "native"
            and prev.meta.page_number is not None
            and block.meta.page_number == prev.meta.page_number + 1
        ):
            tail = _plain_text(prev.inlines).rstrip()
            head = _plain_text(block.inlines).lstrip()
            if tail and head and tail[-1] not in _TERMINAL and head[0].islower():
                inlines = list(prev.inlines)
                last = inlines[-1] if inlines else None
                if isinstance(last, ir.Text) and last.text.rstrip().endswith(
                    ("-", "\u00ad", "\u2010")
                ):
                    inlines[-1] = replace(last, text=last.text.rstrip()[:-1])
                else:
                    inlines.append(ir.Text(text=" "))
                out[-1] = replace(prev, inlines=inlines + list(block.inlines))
                continue
        out.append(block)
    return out


def _first_char(node: ir.Inline) -> str:
    """First character the inline renders, as far as word boundaries are concerned."""
    if isinstance(node, ir.Text):
        return node.text[:1] if not node.code else "`"
    if isinstance(node, ir.Link):
        return "["
    return " "  # line break / footnote ref: a boundary


def _without_underline(inlines: list[ir.Inline]) -> list[ir.Inline]:
    """Links are already marked up as links; Word's "Hyperlink" character style underlines
    them, which would otherwise come out as `[<u>text</u>](url)`."""
    out: list[ir.Inline] = []
    for node in inlines:
        if isinstance(node, ir.Text) and node.underline:
            out.append(replace(node, underline=False))
        elif isinstance(node, ir.Link):
            out.append(replace(node, children=_without_underline(node.children)))
        else:
            out.append(node)
    return out


class _Context:
    def __init__(self, doc: ir.Document, opts: RenderOptions) -> None:
        self.doc = doc
        self.opts = opts
        self.warnings: list[ir.ConversionWarning] = []
        self._warned: set[str] = set()
        self.assets = {asset.id: asset for asset in doc.assets}
        self.asset_ids: list[str] = []

    def warn(self, code: str, message: str) -> None:
        if code not in self._warned:
            self._warned.add(code)
            self.warnings.append(ir.ConversionWarning(code, message))

    # ---- blocks ----
    def block(self, block: ir.Block) -> str:
        if isinstance(block, ir.Heading):
            level = max(1, min(6, block.level))
            # after "# " nothing can start a block: no line-start escaping
            text = self.inlines(block.inlines, at_line_start=False).lstrip(" ")
            return "#" * level + " " + text
        if isinstance(block, ir.Paragraph):
            # leading spaces carry no meaning (e.g. the space LibreOffice puts after a
            # footnote mark) and up to 3 would be swallowed by Markdown anyway
            return self.inlines(block.inlines).lstrip(" ")
        if isinstance(block, ir.ListBlock):
            return self.list_block(block, indent=0)
        if isinstance(block, ir.Table):
            return self.table(block)
        if isinstance(block, ir.Image):
            return self.image(block)
        if isinstance(block, ir.CodeBlock):
            return self.code(block)
        if isinstance(block, ir.Formula):
            if block.kind == "latex":
                return f"$${block.content}$$" if block.content else ""
            return escape_text(collapse_whitespace(block.content))
        if isinstance(block, ir.Quote):
            inner = "\n\n".join(part for part in (self.block(b) for b in block.blocks) if part)
            return "\n".join("> " + line if line else ">" for line in inner.split("\n"))
        if isinstance(block, ir.PageBreak):
            # ARCHITECTURE §4: page breaks render nothing; `page_markers` is the only page
            # separator (a `---` per break clutters the text and splits paragraphs).
            return ""
        if isinstance(block, (ir.Header, ir.Footer)):
            return "\n\n".join(part for part in (self.block(b) for b in block.blocks) if part)
        if isinstance(block, ir.Footnote):
            return self.footnote_definitions([block])
        return ""

    def inlines(
        self,
        inlines: list[ir.Inline],
        *,
        at_line_start: bool = True,
        line_breaks_start_lines: bool = True,
    ) -> str:
        """Render inlines; ``at_line_start`` = the first inline starts a rendered line.
        ``line_breaks_start_lines=False`` in table cells, where hard breaks become ``<br>``."""
        out: list[str] = []
        start = at_line_start
        prev_char = ""
        for index, node in enumerate(inlines):
            next_char = _first_char(inlines[index + 1]) if index + 1 < len(inlines) else ""
            rendered = self.inline(
                node, at_line_start=start, prev_char=prev_char, next_char=next_char
            )
            out.append(rendered)
            if rendered:
                start = line_breaks_start_lines and rendered.endswith("\n")
                prev_char = rendered[-1]
        return "".join(out)

    def inline(
        self,
        node: ir.Inline,
        *,
        at_line_start: bool = False,
        prev_char: str = "",
        next_char: str = "",
    ) -> str:
        if isinstance(node, ir.Text):
            return self.text_run(
                node, at_line_start=at_line_start, prev_char=prev_char, next_char=next_char
            )
        if isinstance(node, ir.Link):
            href = safe_href(node.href)
            children = _without_underline(node.children)
            if href is None:
                self.warn(
                    ir.LINK_SCHEME_REMOVED,
                    "Links with a disallowed scheme were rendered as plain text.",
                )
                return self.inlines(children, at_line_start=at_line_start)
            return f"[{self.inlines(children, at_line_start=False)}]({escape_url(href)})"
        if isinstance(node, ir.LineBreak):
            return "  \n"
        if isinstance(node, ir.FootnoteRef):
            return f"[^{node.id}]"
        return ""

    def text_run(
        self,
        run: ir.Text,
        *,
        at_line_start: bool = False,
        prev_char: str = "",
        next_char: str = "",
    ) -> str:
        if run.code:
            core = self.code_span(run.text)
        else:
            core = escape_text(collapse_whitespace(run.text), at_line_start=at_line_start)
        if not core.strip():
            return core
        # move surrounding whitespace outside emphasis markers so they parse
        lead = core[: len(core) - len(core.lstrip())]
        trail = core[len(core.rstrip()) :]
        core = core.strip()
        if run.strike:
            core = f"~~{core}~~"
        if run.italic:
            # `_` cannot open/close emphasis inside a word (un_believ_able stays literal);
            # `*` can, so use it when the run touches a letter or digit on either side.
            intraword = (not lead and prev_char.isalnum()) or (not trail and next_char.isalnum())
            mark = "*" if intraword else "_"
            core = f"{mark}{core}{mark}"
        if run.bold:
            core = f"**{core}**"
        if run.underline and self.opts.html_allowed:
            core = f"<u>{core}</u>"
        return lead + core + trail

    @staticmethod
    def code_span(text: str) -> str:
        longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
        fence = "`" * (longest + 1)
        if text.startswith("`") or text.endswith("`") or (text.strip() and text[0] == " "):
            return f"{fence} {text} {fence}"
        return f"{fence}{text}{fence}"

    # ---- lists ----
    def list_block(self, block: ir.ListBlock, indent: int) -> str:
        # Loose only when an item holds 2+ non-list blocks that actually render (nested lists
        # stay tight; a page break at the end of an item renders nothing and doesn't count).
        rendered = [
            [(b, text) for b in item.blocks if (text := self.block(b))] for item in block.items
        ]
        loose = any(
            sum(1 for b, _ in parts if not isinstance(b, ir.ListBlock)) > 1 for parts in rendered
        )
        rendered_items: list[str] = []
        for index, item_parts in enumerate(rendered):
            number = block.start + index
            marker = f"{number}. " if block.ordered else "- "
            pad = " " * len(marker)
            parts = [text for _, text in item_parts]
            if not parts:
                rendered_items.append(" " * indent + marker.rstrip())
                continue
            item_lines: list[str] = []
            for i, part in enumerate(parts):
                lines = part.split("\n")
                if i == 0:
                    item_lines.append(" " * indent + marker + lines[0])
                else:
                    if loose:
                        item_lines.append("")
                    item_lines.append(" " * (indent + len(pad)) + lines[0])
                item_lines.extend(" " * (indent + len(pad)) + line for line in lines[1:])
            rendered_items.append("\n".join(item_lines))
        return ("\n\n" if loose else "\n").join(rendered_items)

    # ---- tables ----
    def table(self, block: ir.Table) -> str:
        rows = block.rows
        if not rows:
            return ""
        if self._gfm_capable(rows):
            return self._gfm_table(rows)
        if self.opts.html_allowed:
            return self._html_table(rows)
        return self._flattened_table(block)

    @staticmethod
    def _inline_only(cell: ir.Cell) -> bool:
        return all(isinstance(b, ir.Paragraph) for b in cell.blocks)

    def _gfm_capable(self, rows: list[list[ir.Cell]]) -> bool:
        width = len(rows[0])
        if width == 0:
            return False
        if not all(cell.is_header for cell in rows[0]):
            return False
        for row in rows:
            if len(row) != width:
                return False
            for cell in row:
                if cell.colspan != 1 or cell.rowspan != 1 or not self._inline_only(cell):
                    return False
        return True

    def _cell_markdown(self, cell: ir.Cell) -> str:
        """The cell's paragraphs rendered ONCE (escaped inline Markdown), joined by spaces.
        Inside a cell nothing starts a block, so no line-start escaping."""
        return " ".join(
            self.inlines(b.inlines, at_line_start=False, line_breaks_start_lines=False)
            for b in cell.blocks
            if isinstance(b, ir.Paragraph)
        )

    def _gfm_table(self, rows: list[list[ir.Cell]]) -> str:
        def row_text(row: list[ir.Cell]) -> str:
            cells = [pipe_cell(self._cell_markdown(c), self.opts.html_allowed) for c in row]
            return "| " + " | ".join(cells) + " |"

        lines = [row_text(rows[0]), "| " + " | ".join("---" for _ in rows[0]) + " |"]
        lines.extend(row_text(row) for row in rows[1:])
        return "\n".join(lines)

    def _html_cell(self, cell: ir.Cell) -> str:
        tag = "th" if cell.is_header else "td"
        attrs = ""
        if cell.colspan > 1:
            attrs += f' colspan="{cell.colspan}"'
        if cell.rowspan > 1:
            attrs += f' rowspan="{cell.rowspan}"'
        parts: list[str] = []
        for b in cell.blocks:
            if isinstance(b, ir.Paragraph):
                parts.append(self._html_inlines(b.inlines))
            elif isinstance(b, ir.Table):
                parts.append(self._html_table(b.rows))
            elif isinstance(b, ir.Image):
                # Markdown is not parsed inside an HTML block: images must be <img> here.
                img = self._html_image(b)
                if img:
                    parts.append(img)
            else:
                rendered = self.block(b)
                if rendered:
                    parts.append(html_escape(rendered))
        return f"<{tag}{attrs}>" + "<br>".join(parts) + f"</{tag}>"

    def _html_inlines(self, inlines: list[ir.Inline], *, in_link: bool = False) -> str:
        out: list[str] = []
        for node in inlines:
            if isinstance(node, ir.Text):
                text = html_escape(collapse_whitespace(node.text))
                if node.code:
                    text = f"<code>{text}</code>"
                if node.strike:
                    text = f"<del>{text}</del>"
                if node.italic:
                    text = f"<em>{text}</em>"
                if node.bold:
                    text = f"<strong>{text}</strong>"
                if node.underline and not in_link:
                    text = f"<u>{text}</u>"
                out.append(text)
            elif isinstance(node, ir.Link):
                children = self._html_inlines(node.children, in_link=True)
                href = safe_href(node.href)
                if href is None:
                    self.warn(
                        ir.LINK_SCHEME_REMOVED,
                        "Links with a disallowed scheme were rendered as plain text.",
                    )
                    out.append(children)
                else:
                    out.append(f'<a href="{html_escape(href)}">{children}</a>')
            elif isinstance(node, ir.LineBreak):
                out.append("<br>")
            elif isinstance(node, ir.FootnoteRef):
                out.append(html_escape(f"[^{node.id}]"))
        return "".join(out)

    def _html_table(self, rows: list[list[ir.Cell]]) -> str:
        lines = ["<table>"]
        for row in rows:
            lines.append("<tr>" + "".join(self._html_cell(c) for c in row) + "</tr>")
        lines.append("</table>")
        return "\n".join(lines)

    def _flattened_table(self, block: ir.Table) -> str:
        self.warn(ir.TABLE_FLATTENED, "Table flattened to a pipe table (HTML disabled).")
        grid = _expand_grid(block.rows)
        if not grid:
            return ""
        has_header = any(cell.is_header for cell in block.rows[0])
        if not has_header:
            self.warn(ir.TABLE_HEADER_ASSUMED, "First table row used as header (no header known).")
        texts = [
            [pipe_cell(self._cell_markdown(c), html_allowed=False) for c in row] for row in grid
        ]
        lines = ["| " + " | ".join(texts[0]) + " |"]
        lines.append("| " + " | ".join("---" for _ in texts[0]) + " |")
        lines.extend("| " + " | ".join(row) + " |" for row in texts[1:])
        return "\n".join(lines)

    # ---- other blocks ----
    def _image_src(self, block: ir.Image) -> str:
        if self.opts.images == "embed":
            asset = self.assets.get(block.asset_id)
            if asset is not None:
                data = base64.b64encode(asset.data).decode("ascii")
                return f"data:image/{asset.format};base64,{data}"
        if block.asset_id not in self.asset_ids:
            self.asset_ids.append(block.asset_id)
        return f"asset:{block.asset_id}"

    def image(self, block: ir.Image) -> str:
        if self.opts.images == "none":
            if block.ocr_text:  # one recognized line per line (hard breaks)
                return self.inlines(ir.lines_to_inlines(block.ocr_text)).lstrip(" ")
            return ""
        alt = escape_text(collapse_whitespace(block.alt), at_line_start=False)
        image = f"![{alt}]({self._image_src(block)})"
        if block.ocr_text:  # recognized text is never dropped: it follows the image
            return image + "\n\n" + self.inlines(ir.lines_to_inlines(block.ocr_text)).lstrip(" ")
        return image

    def _html_image(self, block: ir.Image) -> str:
        text = ""
        if block.ocr_text:
            lines = (collapse_whitespace(ln).strip() for ln in block.ocr_text.split("\n"))
            text = "<br>".join(html_escape(ln) for ln in lines if ln)
        if self.opts.images == "none":
            return text
        alt = html_escape(collapse_whitespace(block.alt))
        image = f'<img src="{html_escape(self._image_src(block))}" alt="{alt}">'
        return f"{image}<br>{text}" if text else image

    def code(self, block: ir.CodeBlock) -> str:
        longest = max((len(m) for m in re.findall(r"`+", block.text)), default=0)
        fence = "`" * max(3, longest + 1)
        language = block.language or ""
        return f"{fence}{language}\n{block.text}\n{fence}"

    def footnote_definitions(self, footnotes: list[ir.Footnote]) -> str:
        parts: list[str] = []
        for note in footnotes:
            inner = "\n\n".join(p for p in (self.block(b) for b in note.blocks) if p)
            lines = inner.split("\n")
            rendered = [f"[^{note.id}]: " + lines[0]]
            rendered.extend("    " + line if line else "" for line in lines[1:])
            parts.append("\n".join(rendered))
        return "\n\n".join(parts)


def _expand_grid(rows: list[list[ir.Cell]]) -> list[list[ir.Cell]]:
    """Expand colspan/rowspan into a rectangular grid; spanned slots get empty cells."""
    grid: list[list[ir.Cell | None]] = []
    pending: dict[int, tuple[ir.Cell, int]] = {}  # column -> (anchor cell, remaining rows)
    for row in rows:
        out: list[ir.Cell | None] = []
        col = 0
        cells = iter(row)
        current = next(cells, None)
        while current is not None or col in pending:
            if col in pending:
                anchor, remaining = pending[col]
                out.append(ir.Cell(blocks=[], colspan=1, rowspan=1, is_header=anchor.is_header))
                if remaining <= 1:
                    del pending[col]
                else:
                    pending[col] = (anchor, remaining - 1)
                col += 1
                continue
            assert current is not None
            out.append(current)
            if current.rowspan > 1:
                for span_col in range(col, col + current.colspan):
                    pending[span_col] = (current, current.rowspan - 1)
            for _ in range(current.colspan - 1):
                col += 1
                out.append(ir.Cell(blocks=[], colspan=1, rowspan=1))
            col += 1
            current = next(cells, None)
        grid.append(out)
    width = max((len(r) for r in grid), default=0)
    return [
        [c if c is not None else ir.Cell(blocks=[]) for c in row]
        + [ir.Cell(blocks=[]) for _ in range(width - len(row))]
        for row in grid
    ]
