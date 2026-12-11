"""OOXML style resolution: heading detection + run formatting inheritance.

Headings rely on `w:outlineLvl` and style IDs (never localized display names).
Run formatting: toggle properties (b/i/strike/vanish) combine via XOR across the
style chain unless direct formatting overrides; non-toggle (underline) is nearest-wins
(direct > character style > paragraph style chain > docDefaults).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

_HEADING_ID = re.compile(r"^heading ?(\d)$", re.IGNORECASE)
_TOGGLE_TAGS = ("b", "i", "strike", "vanish")


def _on_off(element: etree._Element | None) -> bool | None:
    """OOXML on/off value: absent element -> None; absent val -> True."""
    if element is None:
        return None
    val = element.get(f"{W}val")
    if val is None:
        return True
    return val.lower() not in ("0", "false", "off")


@dataclass(frozen=True)
class RunFormat:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    hidden: bool = False


class StyleResolver:
    def __init__(self, styles_element: etree._Element | None) -> None:
        self._styles: dict[str, etree._Element] = {}
        self._doc_defaults_rpr: etree._Element | None = None
        if styles_element is not None:
            for style in styles_element.findall(f"{W}style"):
                style_id = style.get(f"{W}styleId")
                if style_id:
                    self._styles[style_id] = style
            defaults = styles_element.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
            self._doc_defaults_rpr = defaults

    def _chain(self, style_id: str | None) -> list[etree._Element]:
        """Style chain root -> leaf, cycle-safe."""
        chain: list[etree._Element] = []
        seen: set[str] = set()
        current = style_id
        while current and current in self._styles and current not in seen:
            seen.add(current)
            style = self._styles[current]
            chain.append(style)
            based_on = style.find(f"{W}basedOn")
            current = based_on.get(f"{W}val") if based_on is not None else None
        chain.reverse()
        return chain

    def heading_level(self, p: etree._Element, style_id: str | None) -> int | None:
        """Heading level 1..6, or None for body text.

        The nearest `w:outlineLvl` (direct, then the style chain leaf -> root) decides:
        0..8 = outline levels 1..9 (clamped to 6); **9 = body text** (OOXML §17.3.1.20), which
        also overrides a heading style. Without any outlineLvl: style id `HeadingN`/`Title`.
        """
        candidates = [p.find(f"{W}pPr/{W}outlineLvl")] + [
            style.find(f"{W}pPr/{W}outlineLvl") for style in reversed(self._chain(style_id))
        ]
        for outline in candidates:
            if outline is None:
                continue
            val = outline.get(f"{W}val")
            if val is not None and val.isdigit():
                level = int(val)
                return None if level >= 9 else max(1, min(6, level + 1))
        # No outline level anywhere: built-in heading styles by id or by name. Style ids are
        # localized by Word ("Titre1", "Titre"), but built-in style *names* are always stored in
        # English ("heading 1", "Title"), so both are checked.
        if style_id:
            names = [style_id]
            style = self._styles.get(style_id)
            name_el = style.find(f"{W}name") if style is not None else None
            if name_el is not None and name_el.get(f"{W}val"):
                names.append(name_el.get(f"{W}val") or "")
            for name in names:
                match = _HEADING_ID.match(name)
                if match:
                    return max(1, min(6, int(match.group(1))))
                if name.lower() == "title":
                    return 1
        return None

    def style_num_id(self, style_id: str) -> str | None:
        """numId of a numbering style (target of an abstractNum's `w:numStyleLink`)."""
        style = self._styles.get(style_id)
        if style is None:
            return None
        num_el = style.find(f"{W}pPr/{W}numPr/{W}numId")
        return num_el.get(f"{W}val") if num_el is not None else None

    def paragraph_numpr(self, p: etree._Element, style_id: str | None) -> tuple[str, int] | None:
        """Resolve numPr: direct numId wins (0 disables); ilvl merges; style chain fallback."""
        direct = p.find(f"{W}pPr/{W}numPr")
        style_numpr: etree._Element | None = None
        for style in reversed(self._chain(style_id)):
            found = style.find(f"{W}pPr/{W}numPr")
            if found is not None:
                style_numpr = found
                break

        def pick(tag: str) -> etree._Element | None:
            if direct is not None:
                el = direct.find(f"{W}{tag}")
                if el is not None:
                    return el
            if style_numpr is not None:
                return style_numpr.find(f"{W}{tag}")
            return None

        num_el = pick("numId")
        num_id = num_el.get(f"{W}val") if num_el is not None else None
        if not num_id or num_id == "0":
            return None
        ilvl_el = pick("ilvl")
        ilvl_val = ilvl_el.get(f"{W}val") if ilvl_el is not None else None
        ilvl = int(ilvl_val) if ilvl_val is not None and ilvl_val.isdigit() else 0
        return num_id, ilvl

    def run_format(
        self,
        p_style_id: str | None,
        r_style_id: str | None,
        direct_rpr: etree._Element | None,
    ) -> RunFormat:
        rprs: list[etree._Element] = []
        if self._doc_defaults_rpr is not None:
            rprs.append(self._doc_defaults_rpr)
        for style in self._chain(p_style_id):
            rpr = style.find(f"{W}rPr")
            if rpr is not None:
                rprs.append(rpr)
        for style in self._chain(r_style_id):
            rpr = style.find(f"{W}rPr")
            if rpr is not None:
                rprs.append(rpr)

        def toggle(tag: str) -> bool:
            if direct_rpr is not None and direct_rpr.find(f"{W}{tag}") is not None:
                return bool(_on_off(direct_rpr.find(f"{W}{tag}")))
            value = False
            for rpr in rprs:
                element = rpr.find(f"{W}{tag}")
                if element is not None:
                    value ^= bool(_on_off(element))
            return value

        def nearest(tag: str) -> etree._Element | None:
            if direct_rpr is not None:
                found = direct_rpr.find(f"{W}{tag}")
                if found is not None:
                    return found
            for rpr in reversed(rprs):
                found = rpr.find(f"{W}{tag}")
                if found is not None:
                    return found
            return None

        underline_el = nearest("u")
        underline = False
        if underline_el is not None:
            underline = (underline_el.get(f"{W}val") or "single") != "none"

        return RunFormat(
            bold=toggle("b"),
            italic=toggle("i"),
            underline=underline,
            strike=toggle("strike"),
            hidden=toggle("vanish"),
        )
