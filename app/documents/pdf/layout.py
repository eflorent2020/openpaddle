"""Text-layer layout heuristics: characters -> lines -> columns -> paragraphs.

Simple, deterministic, golden-tested (ARCHITECTURE §5.2). Coordinates are pdfplumber's
(points, top-down). Lines are assembled from characters here, not with pdfplumber's line
extraction, so each run keeps its bold/italic/superscript/link attributes and columns are
decided from vertical evidence before any text is joined.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any, Literal

from app.documents import ir

Char = dict[str, Any]  # a pdfplumber char dict

_BOLD_FONT = re.compile(r"bold|black|heavy|semibold|demi", re.IGNORECASE)
_ITALIC_FONT = re.compile(r"italic|oblique", re.IGNORECASE)

# ---------------------------------------------------------------- runs and lines

UNKNOWN_GLYPH = "\ufffd"  # an unmapped glyph ("(cid:N)" in pdfminer) in the output


@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    sup: bool = False  # superscript (footnote marks, ordinals)
    href: str | None = None

    def same_style(self, other: Run) -> bool:
        return (self.bold, self.italic, self.sup, self.href) == (
            other.bold,
            other.italic,
            other.sup,
            other.href,
        )


@dataclass
class Line:
    runs: list[Run]
    x0: float
    x1: float
    top: float
    bottom: float
    size: float  # dominant font size (superscripts excluded)
    bold: bool  # most non-space characters are bold

    @property
    def text(self) -> str:
        return "".join(run.text for run in self.runs)

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @classmethod
    def simple(
        cls,
        text: str,
        x0: float = 72.0,
        x1: float = 300.0,
        top: float = 100.0,
        bottom: float = 111.0,
        size: float = 11.0,
        bold: bool = False,
    ) -> Line:
        """One plain run: for tests and synthetic lines."""
        return cls([Run(text, bold=bold)], x0, x1, top, bottom, size, bold)


def _font_flags(fontname: str) -> tuple[bool, bool]:
    return bool(_BOLD_FONT.search(fontname)), bool(_ITALIC_FONT.search(fontname))


def _mode(values: Iterable[float]) -> float:
    counts: dict[float, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return max(counts, key=lambda v: (counts[v], v)) if counts else 0.0


def cluster_lines(chars: list[Char]) -> list[list[Char]]:
    """Group characters into visual lines by vertical overlap (>= 50% of the smaller
    height). Superscripts overlap their line, so they join it. Chars at the same height in
    two columns end up in one visual line; columns are separated later."""
    lines: list[tuple[float, float, list[Char]]] = []  # (top, bottom, chars)
    for ch in sorted(chars, key=lambda c: (c["top"], c["x0"])):
        top, bottom = float(ch["top"]), float(ch["bottom"])
        best, best_ratio = -1, 0.0
        for index in range(len(lines) - 1, max(-1, len(lines) - 8), -1):
            ltop, lbottom, _ = lines[index]
            overlap = min(bottom, lbottom) - max(top, ltop)
            smaller = max(1e-6, min(bottom - top, lbottom - ltop))
            ratio = overlap / smaller
            if ratio > best_ratio:
                best, best_ratio = index, ratio
        if best >= 0 and best_ratio >= 0.5:
            ltop, lbottom, members = lines[best]
            members.append(ch)
            lines[best] = (min(ltop, top), max(lbottom, bottom), members)
        else:
            lines.append((top, bottom, [ch]))
    return [sorted(members, key=lambda c: c["x0"]) for _, _, members in lines]


def split_fragments(line_chars: list[Char], page_width: float) -> list[list[Char]]:
    """Split a visual line at horizontal gaps wide enough to be a gutter or a cell gap
    (> 1.2 em and > 1.5% of the page width)."""
    if not line_chars:
        return []
    size = _mode(round(float(c["size"]), 1) for c in line_chars) or 10.0
    limit = max(1.2 * size, 0.015 * page_width)
    fragments = [[line_chars[0]]]
    for prev, ch in pairwise(line_chars):
        if float(ch["x0"]) - float(prev["x1"]) > limit:
            fragments.append([ch])
        else:
            fragments[-1].append(ch)
    return fragments


def make_line(
    chars: list[Char], links: list[tuple[str, tuple[float, float, float, float]]]
) -> Line:
    """Characters (one visual line or fragment) -> Line with styled runs and spaces."""
    chars = sorted(chars, key=lambda c: c["x0"])
    printable = [c for c in chars if str(c["text"]).strip()] or chars
    size = _mode(round(float(c["size"]), 1) for c in printable)
    baseline = max(
        (float(c["bottom"]) for c in printable if round(float(c["size"]), 1) == size),
        default=max(float(c["bottom"]) for c in chars),
    )
    runs: list[Run] = []
    prev: Char | None = None
    bold_count = 0
    for ch in chars:
        text = str(ch["text"])
        if text.startswith("(cid:"):
            # pdfminer's name for a glyph without a Unicode mapping: one unknown character
            text = UNKNOWN_GLYPH
        ch_size = float(ch["size"])
        bold, italic = _font_flags(str(ch.get("fontname", "")))
        sup = ch_size < 0.8 * size and float(ch["bottom"]) < baseline - 0.2 * size
        if bold and text.strip():
            bold_count += 1
        cx, cy = (
            (float(ch["x0"]) + float(ch["x1"])) / 2,
            (float(ch["top"]) + float(ch["bottom"])) / 2,
        )
        href = next(
            (uri for uri, (x0, top, x1, bottom) in links if x0 <= cx <= x1 and top <= cy <= bottom),
            None,
        )
        if prev is not None:
            gap = float(ch["x0"]) - float(prev["x1"])
            already_space = str(prev["text"]).isspace() or text.isspace()
            if gap > 0.18 * max(size, 1.0) and not already_space:
                runs.append(Run(" "))  # merged into the previous run by _merge_runs
        run = Run(text, bold=bold, italic=italic, sup=sup, href=href)
        if runs and runs[-1].same_style(run):
            runs[-1] = replace(runs[-1], text=runs[-1].text + text)
        else:
            runs.append(run)
        prev = ch
    return Line(
        runs=_merge_runs(runs),
        x0=min(float(c["x0"]) for c in chars),
        x1=max(float(c["x1"]) for c in chars),
        top=min(float(c["top"]) for c in printable),
        bottom=max(float(c["bottom"]) for c in printable),
        size=size,
        bold=bold_count * 2 > len([c for c in chars if str(c["text"]).strip()]),
    )


def _merge_runs(runs: list[Run]) -> list[Run]:
    merged: list[Run] = []
    for run in runs:
        # same style, or a bare space (it joins the run it follows: no styled gaps)
        if merged and (merged[-1].same_style(run) or (run.text.isspace() and not run.sup)):
            merged[-1] = replace(merged[-1], text=merged[-1].text + run.text)
        else:
            merged.append(run)
    return merged


# ---------------------------------------------------------------- columns


@dataclass
class Fragment:
    line_index: int
    x0: float
    x1: float
    top: float
    bottom: float


def detect_gutter(fragments: list[Fragment], page_width: float) -> tuple[float | None, bool]:
    """x of a two-column gutter, or None.

    A gutter needs vertical evidence, never one gap in one line: an x band (in the middle
    40% of the text block) that most fragments do not cross, with >= 3 fragments on each
    side, >= 3 left fragments side by side with a right one, and both sides made of real
    text lines (median width >= 15% of the page), not narrow cells or bullet glyphs.
    Spanning fragments (full-width titles, tables) are allowed up to 25% of all fragments:
    they become full-width regions.

    Returns (gutter | None, ambiguous). Full-width lines above or below the columns (title,
    abstract, conclusion) are the normal shape of a paper, not an ambiguity: build_flows
    decides that from the regions it builds; here ambiguous is always False.
    """
    if len(fragments) < 6:
        return None, False
    block_x0 = min(f.x0 for f in fragments)
    block_x1 = max(f.x1 for f in fragments)
    width = block_x1 - block_x0
    if width <= 0:
        return None, False
    best: tuple[int, float] | None = None  # (crossing count, x)
    candidates: list[tuple[float, int]] = []
    x = block_x0 + 0.3 * width
    while x <= block_x0 + 0.7 * width:
        crossing = sum(1 for f in fragments if f.x0 < x < f.x1)
        candidates.append((x, crossing))
        if best is None or crossing < best[0]:
            best = (crossing, x)
        x += 1.0
    assert best is not None
    min_crossing = best[0]
    if min_crossing > 0.25 * len(fragments):
        return None, False
    # centre of the widest run of candidates at the minimal crossing count
    runs: list[list[float]] = []
    for x, crossing in candidates:
        if crossing == min_crossing:
            if runs and x - runs[-1][-1] <= 1.0 + 1e-6:
                runs[-1].append(x)
            else:
                runs.append([x])
    widest = max(runs, key=len)
    gutter = (widest[0] + widest[-1]) / 2
    left = [f for f in fragments if f.x1 <= gutter]
    right = [f for f in fragments if f.x0 >= gutter]
    if len(left) < 3 or len(right) < 3:
        return None, False
    if statistics.median(f.x1 - f.x0 for f in left) < 0.15 * page_width:
        return None, False
    if statistics.median(f.x1 - f.x0 for f in right) < 0.15 * page_width:
        return None, False
    side_by_side = sum(
        1 for lf in left if any(min(lf.bottom, rf.bottom) - max(lf.top, rf.top) > 0 for rf in right)
    )
    if side_by_side < 3:
        return None, False
    return gutter, False


@dataclass
class Flow:
    """Lines read in order as one stream (a full-width region or one column)."""

    kind: Literal["full", "left", "right"]
    lines: list[Line] = field(default_factory=list)

    @property
    def top(self) -> float:
        return self.lines[0].top if self.lines else 0.0


def build_flows(
    chars: list[Char],
    page_width: float,
    links: list[tuple[str, tuple[float, float, float, float]]],
) -> tuple[list[Flow], float | None, bool]:
    """Characters -> reading-order flows: full-width regions and, where a gutter exists,
    left-column then right-column flows for each run of non-spanning lines."""
    visual = cluster_lines(chars)
    frag_chars = [split_fragments(line, page_width) for line in visual]
    fragments = [
        Fragment(
            index,
            min(float(c["x0"]) for c in part),
            max(float(c["x1"]) for c in part),
            min(float(c["top"]) for c in part),
            max(float(c["bottom"]) for c in part),
        )
        for index, parts in enumerate(frag_chars)
        for part in parts
        if any(str(c["text"]).strip() for c in part)
    ]
    gutter, _ = detect_gutter(fragments, page_width)
    if gutter is None:
        lines = [
            make_line(line, links) for line in visual if any(str(c["text"]).strip() for c in line)
        ]
        return ([Flow("full", sorted(lines, key=lambda ln: ln.top))] if lines else []), None, False

    flows: list[Flow] = []
    region_left: list[Line] = []
    region_right: list[Line] = []
    column_regions: list[tuple[int, int]] = []  # (left lines, right lines) per region

    def add_full(lines: list[Line]) -> None:
        if not lines:
            return
        if flows and flows[-1].kind == "full":
            flows[-1].lines.extend(lines)
        else:
            flows.append(Flow("full", list(lines)))

    def close_region() -> None:
        """A column region exists only where both columns have text side by side. Lines
        above the first / below the last line of the other column (a short full-width
        heading, the short last line of a full-width paragraph) belong to the
        full-width flow, and a one-sided region is not a column region at all."""
        if not region_left or not region_right:
            add_full(sorted(region_left + region_right, key=lambda ln: ln.top))
        else:
            span_top = max(min(ln.top for ln in region_left), min(ln.top for ln in region_right))
            span_bottom = min(
                max(ln.bottom for ln in region_left), max(ln.bottom for ln in region_right)
            )
            tolerance = 0.5 * statistics.median(ln.height for ln in region_left + region_right)
            before = [ln for ln in region_left + region_right if ln.bottom < span_top - tolerance]
            after = [ln for ln in region_left + region_right if ln.top > span_bottom + tolerance]
            outside = {id(ln) for ln in before + after}
            add_full(sorted(before, key=lambda ln: ln.top))
            left = [ln for ln in region_left if id(ln) not in outside]
            right = [ln for ln in region_right if id(ln) not in outside]
            if left:
                flows.append(Flow("left", left))
            if right:
                flows.append(Flow("right", right))
            if left and right:
                column_regions.append((len(left), len(right)))
            if after:
                flows.append(Flow("full", sorted(after, key=lambda ln: ln.top)))
        region_left.clear()
        region_right.clear()

    order = sorted(range(len(visual)), key=lambda i: min(float(c["top"]) for c in visual[i]))
    for index in order:
        parts = [p for p in frag_chars[index] if any(str(c["text"]).strip() for c in p)]
        if not parts:
            continue
        spanning = any(
            min(float(c["x0"]) for c in p) < gutter < max(float(c["x1"]) for c in p) for p in parts
        )
        if spanning:
            close_region()
            add_full([make_line([c for p in parts for c in p], links)])
            continue
        left_chars = [c for p in parts if max(float(c["x1"]) for c in p) <= gutter for c in p]
        right_chars = [c for p in parts if min(float(c["x0"]) for c in p) >= gutter for c in p]
        if left_chars:
            region_left.append(make_line(left_chars, links))
        if right_chars:
            region_right.append(make_line(right_chars, links))
    close_region()
    # A guessed reading order: columns interrupted by full-width content mid-page (several
    # column regions), or one column with < 1/3 of the other's lines (likely misdetection).
    ambiguous = len(column_regions) > 1 or any(
        min(left, right) * 3 < max(left, right) for left, right in column_regions
    )
    return flows, gutter, ambiguous


# ---------------------------------------------------------------- list markers

# Bullet glyphs; the non-ASCII ones may be glued to the text ("•Marché": some producers
# put no gap). Includes the Symbol/Wingdings private-use bullets of Word-made PDFs.
BULLET_GLYPHS = "•▪·●○■□◦➢►▶✓✔◆◇–"
_ASCII_BULLETS = "-*"  # only when followed by a space ("-5 %" and "*note" are text)
_ORDERED_DECIMAL = re.compile(r"^(\d{1,3})[.)](?:\s+|(?=[A-ZÀ-ÖØ-Þ]))(?!\d)")
_SECTION_NUMBER = re.compile(r"^\d+(?:\.\d+)+\.?(?:\s|(?=[A-ZÀ-ÖØ-Þ]))")
_ORDERED_LETTER = re.compile(r"^([a-zA-Z])[.)]\s+")
_ORDERED_ROMAN = re.compile(
    r"^(m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3}))[.)]\s+", re.IGNORECASE
)
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}

MarkerKind = Literal["bullet", "decimal", "letter", "roman"]


@dataclass(frozen=True)
class Marker:
    kind: MarkerKind
    value: int  # displayed number (1 for bullets); letters: a=1, b=2 …
    length: int  # characters to strip, including the following spaces
    # A single letter that is also a roman numeral (c, d, i, l, m, v, x) is ambiguous:
    # `roman` holds its roman value and the sequence decides (c, d / i, ii).
    roman: int | None = None

    @property
    def ordered(self) -> bool:
        return self.kind != "bullet"


def _roman_value(text: str) -> int:
    total, prev = 0, 0
    for ch in reversed(text.lower()):
        value = _ROMAN[ch]
        total = total - value if value < prev else total + value
        prev = max(prev, value)
    return total


def list_marker(text: str) -> Marker | None:
    """The list marker a line starts with, if any. Letter and roman markers are only
    *candidates*: they become lists when they form a sequence (see is_marker_sequence),
    so "M. Dupont a signé…" stays a paragraph."""
    lead = len(text) - len(text.lstrip())
    stripped = text.lstrip()
    if not stripped:
        return None
    first = stripped[0]
    if first == UNKNOWN_GLYPH and len(stripped) > 1 and stripped[1] == " ":
        # an unmapped glyph opening a line before a space: a bullet in a font without a
        # Unicode map (typical of Symbol/standard-14 bullets)
        rest = stripped[1:]
        return Marker("bullet", 1, lead + 1 + (len(rest) - len(rest.lstrip())))
    if first in BULLET_GLYPHS and (len(stripped) == 1 or stripped[1] != first):
        rest = stripped[1:]
        return Marker("bullet", 1, lead + 1 + (len(rest) - len(rest.lstrip())))
    if first in _ASCII_BULLETS and len(stripped) > 1 and stripped[1] == " ":
        rest = stripped[1:]
        return Marker("bullet", 1, lead + 1 + (len(rest) - len(rest.lstrip())))
    if _SECTION_NUMBER.match(stripped):
        return None  # "1.2 Titre": a section number, not a list item
    match = _ORDERED_DECIMAL.match(stripped)
    if match:
        return Marker("decimal", int(match.group(1)), lead + match.end())
    letter = _ORDERED_LETTER.match(stripped)
    if letter:
        char = letter.group(1)
        roman_value = _roman_value(char) if char.lower() in _ROMAN else None
        return Marker("letter", ord(char.lower()) - ord("a") + 1, lead + letter.end(), roman_value)
    roman = _ORDERED_ROMAN.match(stripped)
    if roman and roman.group(1):
        value = _roman_value(roman.group(1))
        return Marker("roman", value, lead + roman.end(), value)
    return None


def _consecutive(values: list[int | None]) -> bool:
    return all(a is not None and b is not None and b == a + 1 for a, b in pairwise(values))


def sequence_values(markers: list[Marker]) -> list[int] | None:
    """Displayed numbers when the markers form a list, else None.

    Bullets and decimals are lists on their own. Letter/roman candidates are a list only
    as a run of >= 2 consecutive values, read as letters (a, b, c) or as roman numerals
    (i, ii, iii) — so a lone "M. Dupont …" stays a paragraph, and "c) d)" are letters."""
    if all(m.kind in ("bullet", "decimal") for m in markers):
        return [m.value for m in markers]
    if len(markers) < 2:
        return None
    if all(m.kind == "letter" for m in markers) and _consecutive([m.value for m in markers]):
        return [m.value for m in markers]
    romans = [m.roman for m in markers]
    if _consecutive(romans):
        return [r for r in romans if r is not None]
    return None


def is_marker_sequence(markers: list[Marker]) -> bool:
    return sequence_values(markers) is not None


# ---------------------------------------------------------------- headings / paragraphs


def body_size_mode(lines: list[Line]) -> float:
    """Most common font size weighted by character count."""
    weights: dict[float, int] = {}
    for line in lines:
        weights[line.size] = weights.get(line.size, 0) + max(1, len(line.text))
    if not weights:
        return 0.0
    return max(weights, key=lambda s: (weights[s], -s))


def is_heading(line: Line, mode: float) -> bool:
    """Heading signal: size > 1.15x body mode, or bold and > 1.05x; short lines only.

    Levels are assigned document-wide by app.documents.headings.assign_heading_levels.
    """
    text = line.text.strip()
    if mode <= 0 or not text or len(text) > 120 or text.endswith("."):
        return False
    ratio = line.size / mode
    return ratio > 1.15 or (line.bold and ratio > 1.05)


def indent_depths(x0_values: list[float], tolerance: float = 6.0) -> dict[float, int]:
    """Cluster list-line origins into nesting depths (0 = outermost)."""
    anchors: list[float] = []
    for x0 in sorted(set(x0_values)):
        if not anchors or x0 - anchors[-1] > tolerance:
            anchors.append(x0)
    depths: dict[float, int] = {}
    for x0 in x0_values:
        for depth, anchor in enumerate(anchors):
            if x0 <= anchor + tolerance:
                depths[x0] = depth
                break
    return depths


_HYPHENS = "-­‐"  # noqa: RUF001 - hyphen, soft hyphen U+00AD, U+2010 on purpose
_TERMINAL = ".!?:;…»)\"'”"


def join_runs(lines: list[Line]) -> list[Run]:
    """Concatenate wrapped lines: a space between lines, or no space and no hyphen when a
    line ends with a hyphen (-, soft hyphen U+00AD, U+2010) before a lowercase start."""
    out: list[Run] = []
    for line in lines:
        runs = [replace(r) for r in line.runs]
        while runs and not runs[0].text.strip():
            runs.pop(0)
        if runs:
            runs[0] = replace(runs[0], text=runs[0].text.lstrip())
        if not runs:
            continue
        if out:
            last = out[-1]
            stripped = last.text.rstrip()
            next_first = runs[0].text[:1]
            if stripped and stripped[-1] in _HYPHENS and next_first.islower():
                out[-1] = replace(last, text=stripped[:-1])
            else:
                out[-1] = replace(last, text=stripped)
                out.append(
                    Run(" ", bold=last.bold and runs[0].bold, italic=last.italic and runs[0].italic)
                )
        out.extend(runs)
    if out:
        out[-1] = replace(out[-1], text=out[-1].text.rstrip())
    return _merge_runs([r for r in out if r.text])


def join_lines(lines: list[Line]) -> str:
    return "".join(run.text for run in join_runs(lines))


def _flow_left(lines: list[Line]) -> float:
    xs = [round(ln.x0) for ln in lines]
    return float(min(xs)) if xs else 0.0


def group_paragraphs(lines: list[Line], body_mode: float = 0.0) -> list[list[Line]]:
    """Group a flow's lines into paragraphs.

    Breaks: vertical gap > 1.5x the median line gap (or > 1.5 line heights), font size
    change > 10%, a list marker, a heading-like line (headings wrapping over several lines
    of the same size stay together), a bold/regular switch, and a first-line indent
    (line starts > 0.8 em right of the flow's left edge after a non-indented line).
    """
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (ln.top, ln.x0))
    # Line pitch (top to top) between same-size lines. Box gaps are useless here: glyph
    # boxes are often taller than the line spacing, so consecutive lines overlap and
    # only paragraph gaps come out positive.
    pitches = [
        b.top - a.top
        for a, b in pairwise(ordered)
        if b.top > a.top and a.size > 0 and abs(b.size - a.size) / a.size <= 0.1
    ]
    median_pitch = statistics.median(pitches) if pitches else 0.0
    left = _flow_left(ordered)
    groups: list[list[Line]] = [[ordered[0]]]
    for prev, line in pairwise(ordered):
        gap = line.top - prev.bottom
        pitch = line.top - prev.top
        size_change = prev.size > 0 and abs(line.size - prev.size) / prev.size > 0.1
        prev_heading = is_heading(prev, body_mode)
        heading = is_heading(line, body_mode)
        heading_switch = prev_heading != heading
        heading_wrap = prev_heading and heading and not size_change and gap <= 0.6 * line.height
        bold_switch = prev.bold != line.bold
        indented = line.x0 - left > 0.8 * line.size and prev.x0 - left <= 0.8 * prev.size
        # a paragraph break: the pitch exceeds the usual line pitch by > 25% (space before/
        # after paragraphs), or, with no statistics, the gap exceeds 1.5 line heights
        if median_pitch > 0 and len(pitches) >= 2:
            big_gap = pitch > 1.25 * median_pitch + 0.5
        else:
            big_gap = gap > 0.6 * max(prev.height, line.height)
        new_marker = list_marker(line.text) is not None
        if heading_wrap:
            groups[-1].append(line)
        elif (
            big_gap
            or size_change
            or new_marker
            or heading_switch
            or (heading and prev_heading)
            or bold_switch
            or indented
        ):
            groups.append([line])
        else:
            groups[-1].append(line)
    return groups


def strip_marker(runs: list[Run], marker: Marker) -> list[Run]:
    """Remove a list marker's characters from the start of a run list."""
    remaining = marker.length
    out: list[Run] = []
    for run in runs:
        if remaining <= 0:
            out.append(run)
            continue
        if len(run.text) <= remaining:
            remaining -= len(run.text)
            continue
        out.append(replace(run, text=run.text[remaining:].lstrip()))
        remaining = 0
    return [r for r in out if r.text]


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text)).strip()


def runs_to_inlines(runs: list[Run], footnote_ids: dict[str, str] | None = None) -> list[ir.Inline]:
    """Runs -> IR inlines. Consecutive runs with the same href become one Link.
    Superscript digits found in `footnote_ids` become FootnoteRef; other superscript digit
    marks are kept as `^n` so a footnote mark can never merge into a number ("2026^1",
    not "20261"); other superscripts (ordinals: 1er, XIXe) stay inline text."""
    inlines: list[ir.Inline] = []
    link_href: str | None = None
    link_children: list[ir.Inline] = []

    def flush_link() -> None:
        nonlocal link_href, link_children
        if link_href is not None and link_children:
            inlines.append(ir.Link(href=link_href, children=link_children))
        link_href, link_children = None, []

    for run in runs:
        if run.href != link_href:
            flush_link()
            link_href = run.href
        target = link_children if link_href is not None else inlines
        mark = run.text.strip()
        if run.sup and mark and all(ch.isdigit() or ch in "*†‡," for ch in mark):
            for part in [p for p in re.split(r"[,\s]+", mark) if p]:
                if footnote_ids is not None and part in footnote_ids:
                    target.append(ir.FootnoteRef(id=footnote_ids[part]))
                else:
                    target.append(ir.Text(text=f"^{part}"))
            continue
        target.append(ir.Text(text=run.text, bold=run.bold, italic=run.italic))
    flush_link()
    return inlines


def make_paragraph(
    lines: list[Line], page_number: int, footnote_ids: dict[str, str] | None = None
) -> ir.Paragraph:
    return ir.Paragraph(
        meta=ir.BlockMeta(source="native", page_number=page_number),
        inlines=runs_to_inlines(join_runs(lines), footnote_ids),
    )
