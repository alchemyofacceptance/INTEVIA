"""What changed in INTEVIA, release by release: core/WHAT_CHANGED.md, newest first. The version comes from it."""
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).with_name("WHAT_CHANGED.md")
BEFORE = "Before the Beta"
PARTS = ("New", "Better", "Mended")
NUMBERED = re.compile(r"v1\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?: · (\S.*))?")
LINE = re.compile(r"- \*\*([^*]+)\*\* (\S.*)")


class Unreadable(ValueError):
    pass


@dataclass(frozen=True)
class Release:
    name: str
    slug: str
    order: tuple
    note: str
    words: tuple
    parts: tuple

    @property
    def number(self):
        return self.name if self.order else ""


def _release(block):
    heading, *lines = block.split("\n")
    found = NUMBERED.fullmatch(heading)
    if not found and heading != BEFORE:
        raise Unreadable(f"Name the release v1.x.y or {BEFORE}, not {heading}.")
    words, parts = [], []
    for line in filter(None, map(str.strip, lines)):
        item = LINE.fullmatch(line)
        if line.startswith("### "):
            parts.append((line[4:], []))
        elif item and parts:
            parts[-1][1].append(item.groups())
        elif not item and not parts and line[0] not in "#-*":
            words.append(line)
        else:
            raise Unreadable(f"{heading} holds a line that the page cannot show: {line}")
    names = [name for name, _ in parts]
    if names != [name for name in PARTS if name in names] or not all(items for _, items in parts) or not (words or parts):
        raise Unreadable(f"{heading} needs its words, under New, Better and Mended in that order.")
    name = heading.split(" · ")[0]
    return Release(name, name.lower().replace(" ", "-"), tuple(map(int, found.groups()[:2])) if found else (),
                   (found[3] or "") if found else "", tuple(words), tuple((part, tuple(items)) for part, items in parts))


def read(text):
    before, *blocks = re.split(r"^## ", text, flags=re.MULTILINE)
    found = tuple(_release(block) for block in blocks)
    # Before the Beta has the smallest order and stands last. Two releases never share a number.
    if before.strip() or not found or any(a.order <= b.order for a, b in zip(found, found[1:])):
        raise Unreadable("The releases stand newest first, each once.")
    return found


@lru_cache(maxsize=1)
def releases():
    return read(FILE.read_text(encoding="utf-8"))


def version(found):
    return found[0].number or "v1.0"
