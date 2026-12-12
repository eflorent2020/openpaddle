"""Document IR — format-agnostic intermediate representation (ARCHITECTURE §3).

Internal dataclasses: picklable for worker IPC, never exposed raw at the API boundary.
Every extractor produces these blocks; only `markdown.renderer` emits Markdown.
Confidence values must come from real engine scores — never invented (PROMPT rule 6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Source = Literal["native", "ocr"]

# --- warning codes (initial catalog, ARCHITECTURE §3) ---
TEXTBOX_FLATTENED = "TEXTBOX_FLATTENED"
EQUATION_FLATTENED = "EQUATION_FLATTENED"
TRACKED_CHANGES_ACCEPTED = "TRACKED_CHANGES_ACCEPTED"
COMMENTS_IGNORED = "COMMENTS_IGNORED"
SMARTART_IGNORED = "SMARTART_IGNORED"
CHART_IGNORED = "CHART_IGNORED"
OLE_IGNORED = "OLE_IGNORED"
LAYOUT_AMBIGUOUS = "LAYOUT_AMBIGUOUS"
TABLE_FLATTENED = "TABLE_FLATTENED"
TABLE_HEADER_ASSUMED = "TABLE_HEADER_ASSUMED"
OCR_LOW_CONFIDENCE = "OCR_LOW_CONFIDENCE"
IMAGE_FORMAT_FALLBACK = "IMAGE_FORMAT_FALLBACK"
UNSUPPORTED_REGION = "UNSUPPORTED_REGION"
ENDNOTES_APPENDED = "ENDNOTES_APPENDED"
HEADER_FOOTER_REMOVED = "HEADER_FOOTER_REMOVED"
LINK_SCHEME_REMOVED = "LINK_SCHEME_REMOVED"
TEXT_LAYER_GARBLED = "TEXT_LAYER_GARBLED"
LEGACY_DOC_CONVERTED = "LEGACY_DOC_CONVERTED"
ODT_CONVERTED = "ODT_CONVERTED"
MACROS_REMOVED = "MACROS_REMOVED"


# --- inlines ---
@dataclass
class Text:
    """A formatting run; extractors merge adjacent runs with equal formatting."""

    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    code: bool = False


@dataclass
class Link:
    href: str
    children: list[Inline] = field(default_factory=list)


@dataclass
class LineBreak:
    pass


@dataclass
class FootnoteRef:
    id: str


Inline = Text | Link | LineBreak | FootnoteRef


# --- blocks ---
@dataclass
class BlockMeta:
    source: Source
    page_number: int | None = None
    confidence: float | None = None  # OCR only; aggregated real scores; never invented


@dataclass
class Heading:
    meta: BlockMeta
    level: int  # 1..6
    inlines: list[Inline] = field(default_factory=list)
    # Estimated font size in points (PDF: font size; OCR: box height / OCR_BOX_TO_FONT_RATIO
    # x 72 / DPI). Used to rank PDF/OCR heading levels document-wide; None for DOCX.
    size_hint: float | None = None


@dataclass
class Paragraph:
    meta: BlockMeta
    inlines: list[Inline] = field(default_factory=list)


@dataclass
class ListItem:
    # Nesting is structural: a nested ListBlock sits among the item's blocks. Depth is never
    # stored separately (it could disagree with the structure).
    blocks: list[Block] = field(default_factory=list)


@dataclass
class ListBlock:
    meta: BlockMeta
    ordered: bool = False
    start: int = 1
    items: list[ListItem] = field(default_factory=list)


@dataclass
class Cell:
    blocks: list[Block] = field(default_factory=list)
    colspan: int = 1
    rowspan: int = 1
    is_header: bool = False


@dataclass
class Table:
    meta: BlockMeta
    rows: list[list[Cell]] = field(default_factory=list)


def lines_to_inlines(text: str) -> list[Inline]:
    """Multi-line text (OCR lines of a picture region) -> Text runs joined by hard breaks."""
    out: list[Inline] = []
    for line in (ln.strip() for ln in text.split("\n")):
        if not line:
            continue
        if out:
            out.append(LineBreak())
        out.append(Text(text=line))
    return out


@dataclass
class Image:
    meta: BlockMeta
    asset_id: str
    alt: str = ""
    ocr_text: str | None = None


@dataclass
class CodeBlock:
    meta: BlockMeta
    text: str
    language: str | None = None


@dataclass
class Formula:
    """One content field + a discriminator, so "exactly one of latex/text" holds by type."""

    meta: BlockMeta
    kind: Literal["latex", "text"]
    content: str


@dataclass
class Quote:
    meta: BlockMeta
    blocks: list[Block] = field(default_factory=list)


@dataclass
class PageBreak:
    meta: BlockMeta


@dataclass
class Header:
    meta: BlockMeta
    blocks: list[Block] = field(default_factory=list)


@dataclass
class Footer:
    meta: BlockMeta
    blocks: list[Block] = field(default_factory=list)


@dataclass
class Footnote:
    meta: BlockMeta
    id: str
    blocks: list[Block] = field(default_factory=list)


Block = (
    Heading
    | Paragraph
    | ListBlock
    | Table
    | Image
    | CodeBlock
    | Formula
    | Quote
    | PageBreak
    | Header
    | Footer
    | Footnote
)


# --- document level ---
@dataclass
class PageInfo:
    page_number: int
    method: Literal["text", "ocr"]
    width: int
    height: int
    mean_confidence: float | None = None


@dataclass
class ConversionWarning:  # not `Warning`: that would shadow the Python builtin
    code: str
    message: str
    page_number: int | None = None


@dataclass
class DocMetadata:
    format: Literal["docx", "doc", "docm", "odt", "pdf", "image"]
    filename: str | None = None
    page_count: int = 0
    language: str | None = None
    title: str | None = None  # only from source metadata; never invented


@dataclass
class Asset:
    id: str  # "img_001"... stable document order
    format: str  # sniffed real format: png | jpeg | ...
    data: bytes
    page_number: int | None = None


@dataclass
class Document:
    blocks: list[Block] = field(default_factory=list)
    pages: list[PageInfo] = field(default_factory=list)
    metadata: DocMetadata = field(default_factory=lambda: DocMetadata(format="docx"))
    warnings: list[ConversionWarning] = field(default_factory=list)
    assets: list[Asset] = field(default_factory=list)
