"""OOXML list numbering resolution: numPr -> numbering.xml (ARCHITECTURE §5.1).

Word's model, as implemented here:
- A paragraph's `w:numId` names a numbering instance (`w:num`), which points to an
  `w:abstractNum` holding the level definitions (numFmt, start, lvlText).
- Counters belong to the **abstract** list: two instances of the same abstractNum continue
  each other's numbering, unless an instance has `w:lvlOverride/w:startOverride`, which gives
  it its own counters (that is how Word's "Restart numbering" is stored).
- An abstractNum with `w:numStyleLink` has no levels of its own: they come from the numbering
  style it names (style -> numId -> abstractNum with the matching `w:styleLink`).
- Deeper levels restart when a higher level advances.
- numFmt `bullet` -> unordered list; `none` -> no visible marker, so not rendered as a list;
  anything else -> ordered (GFM `1.` markers; letters/roman numerals are a documented
  limitation). `label()` renders the visible number (lvlText) for numbered headings.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class LevelDef:
    num_fmt: str = "decimal"
    start: int = 1
    lvl_text: str = ""


_DEFAULT = LevelDef()


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _roman(number: int) -> str:
    parts = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
             (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]  # fmt: skip
    out = ""
    for value, letters in parts:
        while number >= value:
            out += letters
            number -= value
    return out


def _letters(number: int) -> str:
    # Word: a..z, then aa, bb, ... (the letter repeated)
    if number < 1:
        return str(number)
    return chr(ord("a") + (number - 1) % 26) * ((number - 1) // 26 + 1)


def format_number(number: int, num_fmt: str) -> str:
    if num_fmt in ("bullet", "none"):
        return ""
    if num_fmt == "lowerLetter":
        return _letters(number)
    if num_fmt == "upperLetter":
        return _letters(number).upper()
    if num_fmt == "lowerRoman":
        return _roman(number)
    if num_fmt == "upperRoman":
        return _roman(number).upper()
    if num_fmt == "decimalZero":
        return f"{number:02d}"
    return str(number)  # decimal and anything we don't model


class NumberingResolver:
    def __init__(
        self,
        numbering_element: etree._Element | None,
        style_num_id: Callable[[str], str | None] | None = None,
    ) -> None:
        self._abstract: dict[str, dict[int, LevelDef]] = {}
        self._style_link: dict[str, str] = {}  # abstractNumId -> numStyleLink style id
        self._nums: dict[str, tuple[str, dict[int, int]]] = {}
        self._style_num_id = style_num_id
        if numbering_element is None:
            return
        for abstract in numbering_element.findall(f"{W}abstractNum"):
            abstract_id = abstract.get(f"{W}abstractNumId") or ""
            levels: dict[int, LevelDef] = {}
            for lvl in abstract.findall(f"{W}lvl"):
                ilvl = _int(lvl.get(f"{W}ilvl"), 0)
                fmt_el = lvl.find(f"{W}numFmt")
                start_el = lvl.find(f"{W}start")
                text_el = lvl.find(f"{W}lvlText")
                num_fmt = (fmt_el.get(f"{W}val") if fmt_el is not None else None) or "decimal"
                start = _int(start_el.get(f"{W}val"), 1) if start_el is not None else 1
                lvl_text = (text_el.get(f"{W}val") if text_el is not None else None) or ""
                levels[ilvl] = LevelDef(num_fmt=num_fmt, start=max(0, start), lvl_text=lvl_text)
            self._abstract[abstract_id] = levels
            link = abstract.find(f"{W}numStyleLink")
            if link is not None and link.get(f"{W}val"):
                self._style_link[abstract_id] = link.get(f"{W}val") or ""
        for num in numbering_element.findall(f"{W}num"):
            num_id = num.get(f"{W}numId") or ""
            abstract_el = num.find(f"{W}abstractNumId")
            abstract_id = (abstract_el.get(f"{W}val") if abstract_el is not None else None) or ""
            overrides: dict[int, int] = {}
            for override in num.findall(f"{W}lvlOverride"):
                ilvl = _int(override.get(f"{W}ilvl"), 0)
                start_el = override.find(f"{W}startOverride")
                if start_el is not None:
                    overrides[ilvl] = _int(start_el.get(f"{W}val"), 1)
            self._nums[num_id] = (abstract_id, overrides)

    def _levels(self, abstract_id: str) -> dict[int, LevelDef]:
        """Level definitions, following numStyleLink -> style -> numId -> abstractNum."""
        seen: set[str] = set()
        current = abstract_id
        while current not in seen:
            seen.add(current)
            levels = self._abstract.get(current, {})
            link = self._style_link.get(current)
            if levels or link is None or self._style_num_id is None:
                return levels
            linked_num = self._style_num_id(link)
            if linked_num is None or linked_num not in self._nums:
                return levels
            current = self._nums[linked_num][0]
        return {}

    def abstract_id(self, num_id: str) -> str:
        return self._nums.get(num_id, ("", {}))[0]

    def has_overrides(self, num_id: str) -> bool:
        return bool(self._nums.get(num_id, ("", {}))[1])

    def level_def(self, num_id: str, ilvl: int) -> LevelDef:
        abstract_id, overrides = self._nums.get(num_id, ("", {}))
        base = self._levels(abstract_id).get(ilvl, _DEFAULT)
        if ilvl in overrides:
            return LevelDef(
                num_fmt=base.num_fmt, start=max(0, overrides[ilvl]), lvl_text=base.lvl_text
            )
        return base

    def is_list(self, num_id: str, ilvl: int) -> bool:
        """False for numFmt `none`: no visible marker, so the paragraph is not a list item."""
        return self.level_def(num_id, ilvl).num_fmt != "none"

    def is_ordered(self, num_id: str, ilvl: int) -> bool:
        return self.level_def(num_id, ilvl).num_fmt not in ("bullet", "none")


class NumberingState:
    """Per-document counters; advance() returns the displayed number for a paragraph."""

    def __init__(self, resolver: NumberingResolver) -> None:
        self._resolver = resolver
        self._counters: dict[str, dict[int, int]] = {}
        self._last_level: dict[str, int] = {}

    def _key(self, num_id: str) -> str:
        # Instances of one abstract list share counters; a restarted instance has its own.
        if self._resolver.has_overrides(num_id):
            return f"num:{num_id}"
        return f"abstract:{self._resolver.abstract_id(num_id)}"

    def advance(self, num_id: str, ilvl: int) -> int:
        key = self._key(num_id)
        counters = self._counters.setdefault(key, {})
        last = self._last_level.get(key, -1)
        if ilvl < last:
            for level in list(counters):
                if level > ilvl:
                    del counters[level]
        if ilvl not in counters:
            counters[ilvl] = self._resolver.level_def(num_id, ilvl).start
        else:
            counters[ilvl] += 1
        self._last_level[key] = ilvl
        return counters[ilvl]

    def label(self, num_id: str, ilvl: int) -> str:
        """The visible number of the paragraph just advanced, from lvlText (`%1.%2.`):
        each %N is level N-1's current counter in that level's numFmt."""
        level = self._resolver.level_def(num_id, ilvl)
        if level.num_fmt in ("bullet", "none") or not level.lvl_text:
            return ""
        counters = self._counters.get(self._key(num_id), {})
        text = level.lvl_text
        for n in range(9, 0, -1):
            placeholder = f"%{n}"
            if placeholder in text:
                lvl = n - 1
                lvl_def = self._resolver.level_def(num_id, lvl)
                value = counters.get(lvl, lvl_def.start)
                text = text.replace(placeholder, format_number(value, lvl_def.num_fmt))
        return text.strip()
