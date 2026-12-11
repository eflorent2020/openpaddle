from __future__ import annotations

import pytest

from app.documents.markdown.escape import escape_text, escape_url, pipe_cell, safe_href


def test_always_escaped() -> None:
    assert escape_text("a*b_c[d]e`f\\g<h") == "a\\*b_c\\[d\\]e\\`f\\\\g\\<h"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("snake_case_word", "snake_case_word"),  # intraword: inert in GFM
        ("_lead", "\\_lead"),
        ("trail_", "trail\\_"),
        ("a _ b", "a \\_ b"),
        ("__init__", "\\_\\_init\\_\\_"),
        ("été_2026", "été_2026"),  # accented letters count as letters
        ("x_ y", "x\\_ y"),
    ],
)
def test_underscore_only_at_word_boundaries(text: str, expected: str) -> None:
    assert escape_text(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("AT&amp;T", "AT\\&amp;T"),  # would display as AT&T otherwise
        ("&#233; et &#xE9;", "\\&#233; et \\&#xE9;"),
        ("R&D, a & b, &", "R&D, a & b, &"),  # not entities: left alone
        ("&nbsp", "&nbsp"),  # no semicolon: not an entity
    ],
)
def test_ampersand_only_before_entities(text: str, expected: str) -> None:
    assert escape_text(text) == expected


def test_line_start_only() -> None:
    assert escape_text("# titre") == "\\# titre"
    assert escape_text("dièse # milieu") == "dièse # milieu"
    assert escape_text("> cite") == "\\> cite"
    assert escape_text("- puce") == "\\- puce"
    assert escape_text("+ puce") == "\\+ puce"
    assert escape_text("1. ordre") == "1\\. ordre"
    assert escape_text("2) ordre") == "2\\) ordre"
    assert escape_text("milieu - tiret") == "milieu - tiret"
    assert escape_text("10.5 %") == "10.5 %"


def test_tilde_and_image() -> None:
    assert escape_text("~~barré~~") == "\\~\\~barré\\~\\~"
    assert escape_text("un ~ tilde") == "un ~ tilde"
    assert escape_text("![img](x)") == "\\!\\[img\\](x)"


def test_pipe_only_in_cells() -> None:
    assert escape_text("a | b") == "a | b"
    # pipe_cell receives already-rendered inline Markdown: it must not escape it again
    assert pipe_cell("a | b", html_allowed=True) == "a \\| b"
    assert pipe_cell("**gras** \\* [lien](https://a.b)", html_allowed=True) == (
        "**gras** \\* [lien](https://a.b)"
    )
    assert pipe_cell("ligne1  \nligne2", html_allowed=True) == "ligne1<br>ligne2"
    assert pipe_cell("ligne1  \nligne2", html_allowed=False) == "ligne1 ligne2"


def test_urls() -> None:
    assert escape_url("https://example.com/a") == "https://example.com/a"
    assert escape_url("https://example.com/a(b)") == "https://example.com/a\\(b\\)"
    assert escape_url("https://example.com/a b") == "<https://example.com/a b>"
    assert escape_url("file<a>") == "<file\\<a\\>>"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("---", "\\---"),  # thematic break
        ("===", "\\==="),  # setext H1 underline
        ("=", "\\="),
        ("-", "\\-"),  # empty bullet item
        ("+", "\\+"),
        ("  ----  ", "  \\----  "),
        ("--- texte", "--- texte"),  # not a rule line
        ("a --- b", "a --- b"),
    ],
)
def test_setext_and_rule_lines(line: str, expected: str) -> None:
    assert escape_text(line) == expected


def test_line_start_rules_only_at_line_start() -> None:
    assert escape_text("# x", at_line_start=False) == "# x"
    assert escape_text("1. x", at_line_start=False) == "1. x"
    assert escape_text("---", at_line_start=False) == "---"
    # always-escaped characters do not depend on the position
    assert escape_text("*x*", at_line_start=False) == "\\*x\\*"
    # a line after an embedded newline starts a line
    assert escape_text("a\n# b", at_line_start=False) == "a\n\\# b"


@pytest.mark.parametrize(
    "href",
    ["https://example.com/a", "http://x.y", "mailto:a@b.c", "HTTPS://EXAMPLE.COM", "#ancre"],
)
def test_safe_href_allows(href: str) -> None:
    assert safe_href(href) == href


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        " javascript:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        "&#106;avascript:alert(1)",
        "&#x6A;avascript:alert(1)",
        "data:text/html;base64,PHNjcmlwdD4=",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "rapport.docx",
        "//evil.example/x",
        "",
    ],
)
def test_safe_href_rejects(href: str) -> None:
    assert safe_href(href) is None
