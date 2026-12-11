"""Deterministic Markdown escaping (ARCHITECTURE §4).

Rules (fixed + golden-tested):
- Always escaped in text: ``\\ ` * [ ] <`` and ``~~`` runs (strikethrough),
  ``!`` immediately before ``[``.
- ``_`` only where it could open or close emphasis: not between two letters/digits, so
  ``snake_case`` stays as is (GFM ignores intraword ``_``).
- ``&`` only where it would start an entity (``&amp;``, ``&#233;``, ``&#xE9;``): ``AT&amp;T``
  must display literally, not as ``AT&T``.
- Line-start only (when the text really starts a rendered line, see ``escape_text``):
  ``#`` (ATX), ``>`` (quote), ``-``/``+`` followed by a space or alone (bullet),
  ``.``/``)`` after leading digits (ordered marker), and lines made only of ``-`` or ``=``
  (setext underline / thematic break).
- ``|`` is escaped only in pipe-table cells (``pipe_cell``, applied to already-rendered
  Markdown); line breaks in cells become ``<br>`` (html allowed) or spaces. Code spans and
  fences are never escaped.
- Link destinations: only allowlisted schemes survive (``safe_href``); then pointy-bracket
  form when they contain spaces/angle brackets, otherwise parentheses/backslashes escaped.
"""

from __future__ import annotations

import html
import re

_ALWAYS = str.maketrans(
    {
        "\\": "\\\\",
        "`": "\\`",
        "*": "\\*",
        "[": "\\[",
        "]": "\\]",
        "<": "\\<",
    }
)
_TILDE_RUN = re.compile(r"~~+")
_LINE_START_HASH = re.compile(r"^( {0,3})(#+)(\s|$)")
_LINE_START_QUOTE = re.compile(r"^( {0,3})>")
_LINE_START_BULLET = re.compile(r"^( {0,3})([-+])(\s|$)")
_LINE_START_ORDERED = re.compile(r"^( {0,3})(\d{1,9})([.)])(\s|$)")
# A line of only '-' or '=' (setext underline under the previous line, or `---` thematic
# break). `***`/`___` are already safe: '*' and '_' are always escaped.
_LINE_START_RULE = re.compile(r"^( {0,3})(-{2,}|=+)(\s*)$")
_WS_RUN = re.compile(r"\s+")
_ENTITY_START = re.compile(r"&(?=#[0-9]+;|#[xX][0-9a-fA-F]+;|[A-Za-z][A-Za-z0-9]*;)")

# Link schemes allowed in output (document hyperlinks are untrusted input): ARCHITECTURE §4.
_ALLOWED_SCHEMES = ("http", "https", "mailto")
_SCHEME = re.compile(r"^([a-z][a-z0-9+.\-]*):", re.IGNORECASE)
_STRIP_FOR_SCHEME = re.compile(r"[\x00-\x20\x7f]")


def collapse_whitespace(text: str) -> str:
    """Collapse whitespace runs to single spaces (never applied to code)."""
    return _WS_RUN.sub(" ", text)


def _escape_underscores(line: str) -> str:
    """Escape `_` unless it sits between two alphanumerics (intraword: inert in GFM).
    Run edges count as non-alphanumeric: escaping there is the safe side."""
    if "_" not in line:
        return line
    out: list[str] = []
    last = len(line) - 1
    for i, ch in enumerate(line):
        if ch == "_" and not (0 < i < last and line[i - 1].isalnum() and line[i + 1].isalnum()):
            out.append("\\_")
        else:
            out.append(ch)
    return "".join(out)


def _escape_line_start(line: str) -> str:
    rule = _LINE_START_RULE.match(line)
    if rule:
        return rule.group(1) + "\\" + rule.group(2) + rule.group(3)
    line = _LINE_START_HASH.sub(lambda m: m.group(1) + "\\" + m.group(2) + m.group(3), line)
    line = _LINE_START_QUOTE.sub(lambda m: m.group(1) + "\\>", line)
    line = _LINE_START_BULLET.sub(lambda m: m.group(1) + "\\" + m.group(2) + m.group(3), line)
    return _LINE_START_ORDERED.sub(
        lambda m: m.group(1) + m.group(2) + "\\" + m.group(3) + m.group(4), line
    )


def escape_text(text: str, *, at_line_start: bool = True) -> str:
    """Escape a plain-text run (whitespace already collapsed by the renderer).

    ``at_line_start``: whether the run's first character starts a rendered line (paragraph
    start, after a hard break, list item / quote content). Inside a line (after other inline
    content, or after ``# `` of a heading) line-start constructs cannot form, so they are not
    escaped. Lines after an embedded newline always start a line.
    """
    out: list[str] = []
    for index, line in enumerate(text.split("\n")):
        # global char escapes first; line-start rules insert backslashes afterwards
        line = _ENTITY_START.sub("\\\\&", line.translate(_ALWAYS))
        line = _escape_underscores(line)
        if at_line_start or index > 0:
            line = _escape_line_start(line)
        line = _TILDE_RUN.sub(lambda m: "\\" + "\\".join(m.group(0)), line)
        line = line.replace("!\\[", "\\!\\[")
        out.append(line)
    return "\n".join(out)


def pipe_cell(markdown: str, html_allowed: bool) -> str:
    """Make already-rendered inline Markdown safe inside a GFM pipe-table cell.

    The input is the output of the inline renderer (its text is escaped once already), so
    only table syntax is handled here: ``|`` -> ``\\|`` (GFM requires it even inside code
    spans) and hard line breaks -> ``<br>`` or a space.
    """
    cell = markdown.replace("|", "\\|").replace("  \n", "\n")
    return cell.replace("\n", "<br>" if html_allowed else " ")


def safe_href(href: str) -> str | None:
    """The href if its scheme is allowlisted (http, https, mailto) or it is a fragment.

    The scheme is read the way browsers do: entities decoded, ASCII whitespace and control
    characters removed, case-insensitive, so ``java\\tscript:`` and ``&#106;avascript:`` are
    caught. Anything else (javascript:, data:, vbscript:, file:, relative paths) -> None.
    """
    probe = _STRIP_FOR_SCHEME.sub("", html.unescape(href))
    if probe.startswith("#"):
        return href
    match = _SCHEME.match(probe)
    if match and match.group(1).lower() in _ALLOWED_SCHEMES:
        return href
    return None


def escape_url(href: str) -> str:
    if any(ch in href for ch in " <>\t\n") or any(ord(ch) < 32 for ch in href):
        inner = href.replace("\\", "\\\\").replace("<", "\\<").replace(">", "\\>")
        return f"<{inner}>"
    return href.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def html_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )
