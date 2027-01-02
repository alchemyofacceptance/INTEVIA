"""Read a constitution's clauses and plain facts from the bytes of a PDF or Word file. No page, no database."""

import faulthandler
import functools
import io
import json
import os
import re
import select
import subprocess
import sys
import threading
import time
import unicodedata
import zipfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace

# Which edition of this reader read a copy. Change it whenever what is read, offered or asked changes: a copy that is still
# open is then compared with the new reading before it is approved (direction 266).
EDITION = "2026-12-27.431"
MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 200
MAX_SECONDS = 20
# The whole reading, in its own process. When this passes, the process is ended and the file is refused.
HARD_STOP_SECONDS = 30
# The most memory the reading process may take, where the system can set such a limit.
MAX_MEMORY = 1024 * 1024 * 1024
# A Word file is a ZIP. These stop one that unpacks to far more than it weighs.
MAX_UNPACKED = 60 * 1024 * 1024
MAX_MEMBERS = 2000
# Words that a person saves on a clause's page are read by the same rules, in a process of their own (direction 274). The site answers
# with four threads. Two readings go on at once, of a file or of saved words, and one more waits for a little. So reading never takes the last thread.
MOST_WORDS = 1_000_000  # Letters in the whole copy: 200 pages hold fewer.
AGAIN_SECONDS = MAX_SECONDS
WAIT_SECONDS = 3
_READING, _WAITING = threading.BoundedSemaphore(2), threading.BoundedSemaphore(1)
# Whose reading goes on or waits now. One person has one, so nobody keeps the others out (direction 294).
_READERS, _ASKING = set(), threading.Lock()
TRY_AGAIN = ("BUSY", "YOURS")  # The words were not read at all, and the same press may do it a little later.

REFUSALS = {
    "TOO_MANY_WORDS": "These words are too long for INTEVIA to read. Nothing was saved. What you typed is still here: make it shorter, then save again.",
    "SLOW_WORDS": "These words took INTEVIA too long to read. Nothing was saved. What you typed is still here: make it shorter, or split the clause, then save again.",
    "BUSY": "INTEVIA is reading other documents at this moment. Nothing was saved. Please try again in a minute.",
    "YOURS": "INTEVIA is still reading what you sent before. Nothing more was saved. Wait until that is done, then try again.",
    "TOO_LARGE": "This file is larger than 10 MB. INTEVIA did not read it. You can paste the text instead.",
    "TOO_LONG": "This file has more than 200 pages. INTEVIA did not read it. You can paste the text instead.",
    "TOO_SLOW": "This file took too long to read. INTEVIA stopped. You can paste the text instead.",
    "PASSWORD": "This file is locked with a password. INTEVIA cannot open it. "
                "Save a copy without the password, or paste the text instead.",
    "SCAN": "This file is a picture of the page, so INTEVIA cannot read its words.",
    "DAMAGED": "This file is damaged and INTEVIA cannot open it. Try another copy, or paste the text instead.",
    "NOT_A_DOCUMENT": "This is not a PDF or a Word file. Choose a PDF or a .docx file, or paste the text instead.",
}


class Refused(Exception):
    def __init__(self, code):
        super().__init__(REFUSALS[code])
        self.code = code
        self.sentence = REFUSALS[code]


@dataclass
class Clause:
    number: str
    heading: str
    page: int | None
    words: str
    unsure: list = field(default_factory=list)
    # Which of the jurisdiction's usual clauses this is, by its heading. Empty where none matches.
    kind: str = ""
    last_page: int | None = None
    # Why this may be no clause at all. Empty where INTEVIA has no such doubt. No rule is read from a doubted clause.
    doubted: str = ""
    # The lines of a clause that stands before clause 1, as they stand: the document's title can be among them.
    before: list = field(default_factory=list)
    # Where clauses have no headings: the small heading this one stands under, which may be some clauses above it. It
    # says whose meeting a rule is about, and is never given to the clause as its own heading.
    section: str = ""
    # Whether a small heading may stand between this clause and that one, which INTEVIA could not be sure of.
    section_unsure: bool = False


@dataclass
class Fact:
    key: str
    label: str
    value: str
    clause: str
    page: int | None
    quote: str
    # What was read and cannot be right ("1215"). It is shown and never offered: "value" is then empty.
    read_as: str = ""
    # Why it is not offered, in one sentence. Empty where the number itself cannot be right.
    why: str = ""
    # Which clause of the reading, from 0. Two clauses can carry one number; none for the title and the date.
    at: int | None = None


@dataclass
class Reading:
    kind: str
    title: str
    pages: int | None
    clauses: list
    facts: list
    before_the_first_clause: str
    could_not: list


_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
_KEYWORDS = "Article|Clause|Section|Part|Rule|Schedule"
# "Article 4 - Trustees", "CLAUSE IV", "Section 2: Meetings". The heading may be on the next line.
_NAMED = re.compile(rf"^({_KEYWORDS})\s+(\d{{1,3}}|[IVXLC]{{1,7}})\b\s*[-–—:.]?\s*(.{{0,110}})$", re.IGNORECASE)
# "12 Charity trustees", "12. Charity trustees", "IV. Meetings". A heading, never a sentence.
_PLAIN = re.compile(r"^(\d{1,3}|[IVXLC]{1,7})\.?\s+([A-Z][^\n]{1,110})$")
_LEADER = re.compile(r"(?:\.{3,}|…+|\s{2,}|\t)\s*\d{1,3}$|\s\d{1,3}$")
_PAGE_MARK = re.compile(r"^(?:page\s+)?-?\s*\d{1,3}\s*-?(?:\s*(?:of|/)\s*\d{1,3})?$", re.IGNORECASE)
_SUBCLAUSE = re.compile(r"^(?:\(\w{1,4}\)|(?:Section|Clause|Rule)\s+\d{1,3}\b|\d{1,3}[A-Z]?\.(?=\s|[A-Z(])|\d{1,3}\.\d{1,3}(?:\.\d{1,3})*\b"
                        r"|(?:\d{1,3}|[a-z]|[ivx]{2,4})\)|(?:[a-z]|[ivx]{2,4})\.\s|[•▪●]\s)")
_JOINERS = {"and", "of", "the", "to", "for", "or", "in", "on", "by", "with", "a", "an"}


def _number_value(text):
    if text.isdigit():
        return int(text)
    total, last = 0, 0
    for letter in reversed(text.upper()):
        value = _ROMAN.get(letter)
        if value is None:
            return None
        total += value if value >= last else -value
        last = max(last, value)
    return total or None


def _heading(line):
    named = _NAMED.match(line)
    if named:
        value = _number_value(named[2])
        if value is None:
            return None
        if named[3].strip() and not named[3].strip()[0].isupper():
            return None
        return named[1].title() + " " + named[2], named[3].strip(), value, True
    plain = _PLAIN.match(line)
    if not plain:
        return None
    words = plain[2].strip()
    value = _number_value(plain[1])
    # A numbered sentence in a list ends like a sentence, or runs long. A heading does neither.
    # A Roman numeral needs its full stop ("IV. Meetings"), or "I am" and "C of E" would be headings.
    roman_without_stop = not plain[1].isdigit() and not line.startswith(plain[1] + ".")
    if value is None or words[-1] in ".;,:?" or len(words.split()) > 18 or roman_without_stop:
        return None
    return plain[1], words, value, False


def _without_running_lines(pages):
    # Drop a line only at the top or foot of a page, and only where it is a page mark or repeats down the file.
    def shapes(line, page):
        # A line that begins with a number repeats only where that number is the same, or climbs with the pages. "3. Members"
        # and "7. Members" are two headings, and not a header.
        first, bare = re.match(r"\d+", line), re.sub(r"\d+", "#", line)
        if not first:
            return [(bare, "")]
        if len(pages) < 3 and re.match(r"\d{1,3}[.)]?\s+[A-Z]", line):
            return []  # Two pages are too few to tell: "1 Name" may open the constitution, and its schedule on page 2.
        return [(bare, first[0])] + ([(bare, int(first[0][:9]) - page)] if len(pages) >= 3 else [])

    edges = Counter()
    for number, lines in enumerate(pages):
        for line in set(lines[:2] + lines[-2:]):
            edges.update(shapes(line, number))
    needed = len(pages) if len(pages) < 5 else (len(pages) * 3 + 4) // 5
    kept, removed = [], 0
    for number, lines in enumerate(pages):
        page = []
        for index, line in enumerate(lines):
            at_edge = index < 2 or index >= len(lines) - 2
            if at_edge and (_PAGE_MARK.match(line) or (len(pages) >= 2 and any(edges[one] >= needed for one in shapes(line, number)))):
                removed += 1
                continue
            page.append(line)
        kept.append(page)
    return kept, removed


def _pdf_lines(data, deadline):
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                opened = reader.decrypt("")
            except Exception:
                opened = 0
            if not opened:
                raise Refused("PASSWORD")
        count = len(reader.pages)
        if count > MAX_PAGES:
            raise Refused("TOO_LONG")
        if count == 0:
            raise Refused("DAMAGED")
        pages = []
        for page in reader.pages:
            if time.monotonic() > deadline:
                raise Refused("TOO_SLOW")
            # One shape that stands for two letters ("ﬁ") is read as its letters.
            text = re.sub(r"[ﬀ-ﬆ]", lambda shape: unicodedata.normalize("NFKC", shape[0]), _readable(page.extract_text() or ""))
            pages.append([line.strip() for line in text.splitlines() if line.strip()])
    except Refused:
        raise
    except (PyPdfError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError,
            OverflowError, MemoryError, AssertionError):
        raise Refused("DAMAGED") from None
    letters = sum(len(re.findall(r"[A-Za-z]", line)) for lines in pages for line in lines)
    if letters < 20 * count:
        raise Refused("SCAN")
    pages, removed = _without_running_lines(pages)
    lines = [(line, number, False) for number, page in enumerate(pages, 1) for line in page]
    silent = [number for number, page in enumerate(pages, 1) if not any(re.search(r"[A-Za-z]", line) for line in page)]
    return lines, count, removed, silent


def _readable(text):
    # A sign that is no letter (a NUL, half a pair) cannot be kept in the database. It is shown as "\ufffd", never dropped.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", "\ufffd", text)


def _listed(items):
    items = [str(item) for item in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _docx_lines(data, deadline):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if "word/document.xml" not in archive.namelist():
                raise Refused("NOT_A_DOCUMENT")
            if len(members) > MAX_MEMBERS or sum(member.file_size for member in members) > MAX_UNPACKED:
                raise Refused("TOO_LARGE")
            if any(member.flag_bits & 0x1 for member in members):
                raise Refused("PASSWORD")
    except zipfile.BadZipFile:
        raise Refused("DAMAGED") from None
    import docx
    from docx.text.paragraph import Paragraph

    try:
        document = docx.Document(io.BytesIO(data))
        lines, unread = [], Counter()
        shown = _Shown(document, unread)
        for element in _word_blocks(document.element.body, unread):
            if time.monotonic() > deadline:
                raise Refused("TOO_SLOW")
            text = _readable(_word_text(element, unread, shown)).strip()
            if text:
                style = Paragraph(element, document).style
                heading = bool(re.fullmatch(r"Heading [12]", (style.name or "") if style is not None else ""))
                lines.append((text, None, heading))
                if not heading and not _MARKER.match(text) and _numbered_by_word(element, style, document):
                    unread["numbered"] += 1
        _count_beside(document, unread)
    except Refused:
        raise
    except Exception:
        # python-docx raises many kinds for a broken package. None of them is the reader's to explain.
        raise Refused("DAMAGED") from None
    if sum(len(re.findall(r"[A-Za-z]", text)) for text, _, _ in lines) < 20:
        raise Refused("SCAN")
    return lines, unread


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _numbered_by_word(element, style, document):
    # Whether Word makes this paragraph's number itself, from its list or its style. Such a number is not in the text. A bullet is none.
    holders = [element]
    while style is not None and len(holders) < 12:
        holders.append(style.element)
        style = style.base_style
    for holder in holders:
        about = holder.find(_W + "pPr")
        listed = about.find(_W + "numPr") if about is not None else None
        which = listed.find(_W + "numId") if listed is not None else None
        if which is None:
            continue
        which, level = which.get(_W + "val"), listed.find(_W + "ilvl")
        if which == "0":
            return False  # The list is taken off here.
        level = level.get(_W + "val") if level is not None else "0"
        lists = next((part.target_part.element for part in document.part.rels.values()
                      if part.reltype.endswith("/numbering") and not part.is_external), None)
        if lists is None:
            return False
        kept = next((one.find(_W + "abstractNumId").get(_W + "val") for one in lists.iter(_W + "num") if one.get(_W + "numId") == which), None)
        shape = next((one.find(_W + "numFmt") for many in lists.iter(_W + "abstractNum") if many.get(_W + "abstractNumId") == kept
                      for one in many.iter(_W + "lvl") if one.get(_W + "ilvl") == level), None)
        return shape is not None and shape.get(_W + "val") not in ("bullet", "none")
    return False


_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _control(element, unread):
    # What a Word content control holds, or nothing where it holds no words of the document: a contents list Word
    # makes itself, or a prompt nobody filled in. Each is counted, so that it is said.
    about = element.find(_W + "sdtPr")
    if about is not None and any(row.get(_W + "val") == "Table of Contents" for row in about.iter(_W + "docPartGallery")):
        unread["contents"] += 1
        return ()
    prompt = about.find(_W + "showingPlcHdr") if about is not None else None
    if prompt is not None and prompt.get(_W + "val") not in ("0", "false", "off"):
        unread["prompts"] += 1
        return ()
    held = element.find(_W + "sdtContent")
    return () if held is None else held


# What Word wraps around words that are in the text: words added or moved here under tracked changes, a smart tag, a
# field and a link. Words struck out, or moved away, under tracked changes stand in "del" and "moveFrom", and are not read.
_ADDED = (_W + "ins", _W + "moveTo")
_STRUCK_OUT = (_W + "del", _W + "moveFrom")
_WRAPPERS = _ADDED + (_W + "smartTag", _W + "fldSimple", _W + "hyperlink", _W + "customXml")


def _word_blocks(parent, unread):
    # A Word file's paragraphs in order, with those inside a content control, or added under tracked changes, in their
    # place. Tables are counted.
    for element in parent:
        if element.tag == _W + "p":
            yield element
        elif element.tag == _W + "tbl":
            unread["tables"] += 1
        elif element.tag == _W + "sdt":
            yield from _word_blocks(_control(element, unread), unread)
        elif element.tag in (*_ADDED, _W + "customXml"):
            yield from _word_blocks(element, unread)


class _Shown:
    """Which words of a Word file its reader sees. Not the inside of a field's code, whose own fields keep words there;
    not words with a line through them; not hidden words. Left in, a 3 struck out before a 4 is read as 34."""

    _LINES = ("strike", "dstrike")

    def __init__(self, document, unread):
        self.unread, self.code, self.notes, open_ = unread, set(), 0, []
        for element in document.element.body.iter(_W + "fldChar", _W + "t"):
            if element.tag == _W + "t":
                for field in open_:
                    if not field["result"]:
                        field["code"].append(element)
                continue
            kind = element.get(_W + "fldCharType")
            if kind == "begin":
                open_.append({"result": False, "code": []})
            elif kind == "separate" and open_:
                open_[-1]["result"] = True
            elif kind == "end" and open_:
                self.code.update(open_.pop()["code"])
        # A field with no end is damaged. Its words are read, and it is said, so that nothing after it is lost.
        unread["fields"] += len(open_)
        styles = document.styles.element
        self.styles = {style.get(_W + "styleId"): style for style in styles.iter(_W + "style")}
        self.usual = next((style.get(_W + "styleId") for style in styles.iter(_W + "style")
                           if style.get(_W + "type") == "paragraph" and style.get(_W + "default") in ("1", "true", "on")), None)
        self.always = {mark: self._said(next(iter(styles.iter(_W + "rPrDefault")), None), mark) for mark in (*self._LINES, "vanish")}

    @staticmethod
    def _said(holder, mark):
        # What these properties say of one mark: True, False, or None where they do not name it.
        about = holder.find(_W + "rPr") if holder is not None else None
        found = about.find(_W + mark) if about is not None else None
        return None if found is None else found.get(_W + "val") not in ("0", "false", "off")

    def _by_style(self, name, mark):
        seen = set()
        while name in self.styles and name not in seen:
            seen.add(name)
            said = self._said(self.styles[name], mark)
            if said is not None:
                return said
            above = self.styles[name].find(_W + "basedOn")
            name = above.get(_W + "val") if above is not None else None
        return None

    def _marked(self, run, mark):
        """True or False, or None where the styles give two answers and it cannot be told which one Word shows."""
        said = self._said(run, mark)
        if said is not None:
            return said
        paragraph = next(run.iterancestors(_W + "p"), None)
        own = paragraph.find(f"{_W}pPr/{_W}pStyle") if paragraph is not None else None
        letters = run.find(f"{_W}rPr/{_W}rStyle")
        by_paragraph = self._by_style(own.get(_W + "val") if own is not None else self.usual, mark)
        by_letters = self._by_style(letters.get(_W + "val"), mark) if letters is not None else None
        nearest = next((said for said in (by_letters, by_paragraph, self.always[mark]) if said is not None), False)
        if mark == "dstrike":
            return nearest
        # Word's own rule for the others: the same mark in both styles turns it off again, and the default stays on.
        # Other programs take the nearest. Where the two differ, nothing is left out on a guess (commission 215).
        in_word = bool(self.always[mark]) or bool(by_paragraph) != bool(by_letters)
        return nearest if in_word == nearest else None

    def _raised(self, run):
        # Whether these letters stand small above the line, by the run itself or by a style it carries.
        def said(holder):
            about = holder.find(_W + "rPr") if holder is not None else None
            found = about.find(_W + "vertAlign") if about is not None else None
            return None if found is None else found.get(_W + "val") == "superscript"

        own = said(run)
        letters = run.find(f"{_W}rPr/{_W}rStyle")
        name, seen = letters.get(_W + "val") if letters is not None else None, set()
        while own is None and name in self.styles and name not in seen:
            seen.add(name)
            own = said(self.styles[name])
            above = self.styles[name].find(_W + "basedOn")
            name = above.get(_W + "val") if above is not None else None
        return bool(own)

    def words(self, run):
        notes = run.findall(_W + "footnoteReference") + run.findall(_W + "endnoteReference")
        if notes:
            # Word draws this figure itself. It is shown as Word shows it, so that a note beside a rule is not passed over.
            self.notes += len(notes)
            return " " + str(self.notes).translate(_RAISED)
        text = "".join(str(part) for part in run.xpath("w:br | w:cr | w:noBreakHyphen | w:ptab | w:t | w:tab")
                       if part not in self.code)
        if re.fullmatch(r"\s*\d+(?:\s*,\s*\d+)*\s*", text) and self._raised(run):
            text = " " + text.strip().translate(_RAISED)  # "3²" is a three with a note, and not thirty-two.
        if not text.strip():
            return text
        for key, marks in (("lines", self._LINES), ("hidden", ("vanish",))):
            if any(self._marked(run, mark) for mark in marks):
                self.unread[key] += 1
                return ""
        if any(self._marked(run, mark) is None for mark in (*self._LINES, "vanish")):
            self.unread["unsure"] += 1
        return text


def _word_text(parent, unread, shown):
    # A paragraph's words in order, with those inside a content control, a tracked insertion, a smart tag, a field or
    # a link or custom XML element in their place.
    words = ""
    for element in parent:
        if element.tag == _W + "r":
            words += shown.words(element)
        elif element.tag in _WRAPPERS:
            words += _word_text(element, unread, shown)
        elif element.tag == _W + "sdt":
            words += _word_text(_control(element, unread), unread, shown)
    return words


def _count_beside(document, unread):
    # Words that stand beside the text and not in it. They are not read, because their place in it is not known.
    def has_words(element):
        return any(re.search(r"\w", row.text or "") for row in element.iter(_W + "t"))

    from docx.oxml import parse_xml
    unread["changes"] = sum(1 for change in document.element.body.iter(*_ADDED, *_STRUCK_OUT)
                            if any(re.search(r"\w", row.text or "") for row in change.iter(_W + "t", _W + "delText")))
    for box in document.element.body.iter(_W + "txbxContent"):
        # Word keeps an older copy of the same box beside it for older programs. It is counted once.
        if has_words(box) and not any(above.tag == _FALLBACK for above in box.iterancestors()):
            unread["boxes"] += 1
    for link in document.part.rels.values():
        kind = link.reltype.rsplit("/", 1)[-1]
        if kind in ("footnotes", "endnotes") and not link.is_external:
            unread[kind] += sum(1 for note in parse_xml(link.target_part.blob) if has_words(note))


_FILLED_IN = re.compile(r"\b(?:minimum|maximum|smallest|largest|least|most|how many)\b.*\d$", re.IGNORECASE)


def _told(line):
    # A line's words without its number, its dots and its page number, to be looked for elsewhere.
    said = re.sub(r"^(?:(?:%s)\s+)?(?:\d{1,3}[A-Z]?|[IVXLC]{1,7})\b[-–—:.)]*\s*" % _KEYWORDS, "", line[:600], flags=re.IGNORECASE)
    if _FILLED_IN.search(said):
        return (_plain(said),) * 2  # "Minimum number of trustees ..... 5" may be a form filled in. Its 5 is no page number.
    line = _without_dots(said)
    return _plain(line), _plain(re.sub(r"\s+\d{1,3}$", "", line))


class _Again:
    """Whether a line's words begin another line too. A contents list says what stands again below it; a line that
    stands nowhere else is the document's own words, and is never left out (direction 237)."""

    def __init__(self, lines):
        self.told = [_told(text)[0] for text, _, _ in lines]
        self.firsts = {}
        for index, text in enumerate(self.told):
            self.firsts.setdefault(text.split(" ")[0], []).append(index)
        self.looked = 0

    def __call__(self, index, text):
        # ``index`` is the line's own place, which does not count; None where it is not known, and two are looked for.
        whole, bare = _told(text)
        found = set()
        for said in {whole, bare} - {""}:
            for at in self.firsts.get(said.split(" ")[0], ()):
                self.looked += 1
                if self.looked > 2_000_000:
                    return False  # A file made to be slow: nothing more is left out of it.
                if at != index and (" ".join(self.told[at:at + 2]) + " ").startswith(said + " "):
                    found.add(at)
                    if index is not None or len(found) > 1:
                        return True
        return False


def _by_name(lines):
    # For clauses that are named ("Article IV"), have Roman numerals, or are numbered by Word itself.
    # Headings climb. Numbers that start again begin a new run; a run with no words under it is a contents list.
    runs, before, last = [[]], [], 0
    body, contents_rows, top, at_line = {}, set(), None, {}
    index = 0
    while index < len(lines):
        text, page, styled = lines[index]
        here = index
        index += 1
        found = _heading(text)
        if found and found[3]:
            # The first of "Article", "Clause", "Section" or "Rule" met is this document's top level.
            # Any other is a part of a clause and stays in its words. "Part" and "Schedule" stand above clauses.
            word = found[0].split()[0]
            if word in ("Part", "Schedule"):
                found = None
                if runs[-1]:
                    runs[-1][-1].unsure.append(f"“{text[:60]}” follows this clause. It may be a heading that stands above clauses.")
            elif top is None and len(runs[-1]) >= 3:
                # This document numbers its clauses plainly. "Section 185 to 188 of the Act" is a sentence, not a heading.
                found = None
            elif top is None:
                top = word
            elif word != top:
                found = None
        elif found and top:
            found = None
        if found is None and styled:
            # Word numbers such a heading itself, so its number is not in the text.
            found = ("", text, last + 1, True)
        clause = None
        if found:
            number, heading, value, named = found
            restart = value <= last and value <= 2
            if restart and runs[-1]:
                runs.append([])
                last = 0
            if value > last:
                clause = Clause(number or str(value), heading, page, "")
                if not number:
                    clause.unsure.append("Word numbers this heading itself. INTEVIA counted it; check the number.")
                if value > last + 1 and last:
                    clause.unsure.append(f"The number jumps from {last} to {value}. A clause may be missing before this one.")
                if named and not heading and index < len(lines) and _heading(lines[index][0]) is None \
                        and len(lines[index][0].split()) <= 12 and lines[index][0][-1] not in ".;,:":
                    clause.heading = lines[index][0]
                    index += 1
                elif heading and heading.split()[-1].lower() in _JOINERS and index < len(lines):
                    clause.heading = heading + " " + lines[index][0]
                    clause.unsure.append("The heading ran onto a second line. Check where it ends.")
                    index += 1
                if _LEADER.search(clause.heading):
                    contents_rows.add(id(clause))
                last = value
                runs[-1].append(clause)
                body[id(clause)], at_line[id(clause)] = [], here
        if clause is None:
            if runs[-1]:
                body[id(runs[-1][-1])].append(text)
            else:
                before.append(text)
    kept, dropped, stands_again = [], 0, _Again(lines)
    for run in runs:
        again = bool(kept)
        size = sum(len(line) for clause in run for line in body[id(clause)])
        rows = sum(1 for clause in run if id(clause) in contents_rows)
        if run and (size < 40 * len(run) or rows * 2 > len(run)) and len(runs) > 1:
            twice = {id(clause) for clause in run if stands_again(at_line[id(clause)], lines[at_line[id(clause)]][0])}
            if 2 * len(twice) >= len(run):
                # Only what stands again is left out. The rest is kept, before the first clause.
                dropped += len(twice)
                for clause in run:
                    before += ([] if id(clause) in twice else [lines[at_line[id(clause)]][0]]) + [
                        line for line in body[id(clause)] if not stands_again(None, line)]
                continue
        if again and run:
            run[0].unsure.append(STARTS_AGAIN)
        kept.extend(run)
    for clause in kept:
        clause.words = _joined(clause, body[id(clause)])
        if not clause.words:
            clause.unsure.append("INTEVIA found this heading and no words under it.")
    return kept, before, dropped


# "57. The quorum is", "57 Quorum", "120A.": a number at the start of a line, and what follows it. Never "57.1" or "57)".
_MARKER = re.compile(r"^(\d{1,3}[A-Z]?)(\.(?!\d)|(?=\s))\s*(.*)$")
_ENDS = (".", ";", ":", "?", "!", ".”", ";”", ".)")
_VERB = re.compile(r"\b(?:is|are|shall|must|may|will|has|have|can|cannot|be)\b", re.IGNORECASE)
BEFORE_ONE = "This stands before clause 1, so it may not be a clause."
CONTENTS = "This looks like a contents list."
IN_A_LIST = "This may be a line of a list in the clause before it."
RUNS_ON = "The heading ran onto a second line. Check where it ends."


@dataclass
class _Mark:
    # One line that could begin a clause, and how much it looks as if it does.
    line: int
    number: str
    words: str
    order: tuple
    stop: bool
    heading: bool
    row: bool
    worth: float


def _without_dots(line):
    # The line without the row of dots, and the page number after it, that a contents list has at its end.
    ahead = re.sub(r"\d{1,3}$", "", line.rstrip())
    bare = ahead.rstrip(" .…·_\t")
    dots = ahead[len(bare):]
    return bare if len(re.sub(r"\s", "", dots.replace("…", "..."))) >= 4 else line


def _marks(lines):
    # A row of a contents list, with dots or a page number at its end, is worth least, so that the clause itself is
    # chosen before it.
    found = []
    for index, (text, _, _) in enumerate(lines):
        bare = _without_dots(text)
        match = _MARKER.match(bare)
        if not match:
            continue
        words = match[3].strip()
        after = lines[index + 1][0] if index + 1 < len(lines) else ""
        heading = 0 < len(words) <= 110 and words[0].isupper() and len(words.split()) <= 18 and words[-1] not in ".;:?"
        row = bare != text or bool(heading and _LEADER.search(words))
        worth = (0.5 if row else 3.0) + 0.5 * bool(after and not _MARKER.match(after)) + 0.5 * (
            words[:1].isupper() or not words) + 0.5 * (not index or lines[index - 1][0].endswith(_ENDS))
        if not match[2] and _may_count(words):
            worth -= 2.0  # "4 Board members form a quorum" gives way to a true clause 4.
        letter = match[1][-1] if match[1][-1].isalpha() else ""
        found.append(_Mark(index, match[1], words, (int(match[1].rstrip(letter) if letter else match[1]), letter),
                           bool(match[2]), heading, row, worth))
    return found


def _chain(marks):
    # The run of climbing numbers that is worth most. A number passed over costs, so a stray number is not in it.
    best, back, reach = [], [], 150 if len(marks) <= 3000 else 25  # No constitution has three thousand numbered lines.
    for index, mark in enumerate(marks):
        total, came = mark.worth - min(2.0, 0.5 * (mark.order[0] - 1)), None
        for earlier in range(max(0, index - reach), index):
            if marks[earlier].order < mark.order:
                gap = max(0, mark.order[0] - marks[earlier].order[0] - 1)
                step = best[earlier] + mark.worth - min(6.0, 0.75 * gap)
                if step > total:
                    total, came = step, earlier
        best.append(total)
        back.append(came)
    chain, at = [], max(range(len(best)), key=best.__getitem__) if best else None
    while at is not None:
        chain.append(marks[at])
        at = back[at]
    return chain[::-1]


def _is_sentence(mark, lines):
    # The clause's own first words, and no heading: they end as a sentence does, run on in small letters, or say something.
    after = lines[mark.line + 1][0] if mark.line + 1 < len(lines) else ""
    return not mark.heading or after[:1].islower() or (len(mark.words) >= 45 and bool(_VERB.search(mark.words)))


_BODY_WORD = re.compile(r"\b(?:members?|membership|trustees?|directors?|boards?|committees?|council|executive|governors?|officers?|agm|general meetings?)\b", re.IGNORECASE)
_MEETING_WORD = re.compile(r"\b(?:meetings?|proceedings?|decisions?|quorum|voting|votes)\b", re.IGNORECASE)


_TITLE_WORDS = set("the of and a an for at by to in on this our its their charity charity's trust society club organisation general annual special extraordinary ordinary & – - '".split())
_DOES = re.compile(r"\b(?:holds?|calls?|meets?|attends?|keeps?|makes?|elects?|appoints?|decides?|chooses?|agrees?|sends?|gives?|takes?|needs?|requires?|forms?|votes on)\b", re.IGNORECASE)


def _body_title(line):
    """Whether these words stand as a title that names a body, whatever mark ends them: "MEETINGS OF THE BOARD." """
    bare = _LIST_LINE.sub("", line).rstrip(" .:")
    # Words a title of a body is not made of. "The trustees meet monthly." has two, and is a sentence.
    others = [] if bare.isupper() else [word for word in _MEETING_WORD.sub("", _BODY_WORD.sub("", bare.lower())).split() if word not in _TITLE_WORDS]
    if len(others) > (2 if _MEETING_WORD.search(bare) else 0) or _DOES.search(bare):
        return False
    return (bare[:1].isupper() and len(bare.split()) <= 10 and not re.search(r"[.;,:?!\d]", bare) and bool(_BODY_WORD.search(bare)) and not (
        _VERB.search(bare) or re.match(r"(?:by|to|with|from|for|and|or|not|only|none|nobody|if|when|where|yes|no)\b", bare, re.IGNORECASE)))


def _title_says(line):
    """Whose rules stand under such a title, or nothing where that is not certain."""
    bare = _LIST_LINE.sub("", line).rstrip(" .:")
    return whose(bare, "") if bare.isupper() or _MEETING_WORD.search(bare) else ""


def _heading_unsure(under):
    """Whether these lines may hold a small heading that INTEVIA cannot be sure of: a line with no stop that speaks of a
    body or a meeting, and is neither a sentence broken over two lines nor plainly a heading right above the clause."""
    for at, line in enumerate(under):
        if line.endswith((".", ":")) and (_body_title(line) or re.fullmatch(r"[A-Z][A-Z '’&-]{3,60}[.:]", line)):
            return True
        if line.endswith((".", ";", ",", "?", "!", ".”", ";”", ".)")) or not re.search(
                r"member|trustee|director|board|committee|meeting|general|agm", line, re.IGNORECASE):
            continue
        after = under[at + 1] if at + 1 < len(under) else ""
        if len(line.split()) <= 25 and not after[:1].islower():
            return True
    return False


def _heading_above(under, most=2):
    # In a document whose clauses have no headings, a short line of its own above a clause: "Number of trustees". It is
    # taken from the end of the clause before, and stands over the clause it is above. Two such lines are kept together.
    def alone(line):
        stopped = line.endswith(".") and _body_title(line) and bool(_title_says(line))
        bare = line[:-1].rstrip() if line.endswith(":") or stopped else line
        return bare[:1].isupper() and (len(bare.split()) <= 10 or (len(bare.split()) <= 14 and not _VERB.search(bare))) and not bare.endswith((*_ENDS, ",")) and not _SUBCLAUSE.match(bare) and not (
            line.endswith(":") and _VERB.search(bare))

    for size in range(most, 0, -1):
        if len(under) >= size and all(alone(line) for line, _ in under[-size:]) and (
                most == 1 or len(under) == size or under[-size - 1][0].endswith(_ENDS)):
            taken = [line for line, _ in under[-size:]]
            del under[-size:]
            return " – ".join(line.rstrip(": .") if _body_title(line) else line.rstrip(": ") for line in taken)
    return ""


def _heading_goes_on(clause, under):
    # A heading that runs onto a second line: it breaks off at a comma or a small word, or its line is full and the next
    # is a few small words with no stop.
    if not under or _SUBCLAUSE.match(under[0][0]):
        return
    line, after = under[0][0], under[1][0] if len(under) > 1 else ""
    small = line[:1].islower() and len(line.split()) <= 8 and not line.endswith((*_ENDS, ",")) and not after[:1].islower()
    if clause.heading.split()[-1].lower() in _JOINERS or (small and (len(clause.heading) >= 45 or clause.heading.endswith(","))):
        clause.heading += " " + line
        clause.unsure.append(RUNS_ON)
        del under[0]


_PART_TITLE = re.compile(r"^(?:part|schedule|appendix|annex|section|chapter|standing orders|rules)\b", re.IGNORECASE)
STARTS_AGAIN = "The numbering starts again here. Check that this belongs to the constitution."


def _title_line(line):
    return bool(line) and line[:1].isupper() and len(line.split()) <= 18 and line[-1] not in ".;,?!" and not _MARKER.match(line) and not _SUBCLAUSE.match(line)


def _new_parts(lines, marks, unheaded):
    """The lines where a second set of clauses begins, whose numbers start again at 1: "Part Two", and then "1. Members".

    A list inside a clause starts at 1 too. Its lines have no words of their own under them, or it follows a colon."""
    found = []
    ones = [at for at, mark in enumerate(marks) if mark.order == (1, "")]
    for at in ones[1:] if ones and ones[0] == 0 else ones:
        mark = marks[at]
        # The next numbers, sought first among the lines that have words under them: "2. Treasurer" in a list has none.
        for among in ([later for later in marks[at + 1:at + 200] if _words_under(lines, later)], marks[at + 1:at + 200]):
            run, want = [mark], 2
            for later in among:
                if later.order == (1, "") and want > 2 or want > 4:
                    break
                if later.order == (want, "") and later.stop == mark.stop:
                    run.append(later)
                    want += 1
            if len(run) > 1:
                break
        if len(run) < 2 and _part_above(lines, mark.line) and any(earlier.order == (1, "") for earlier in marks[:at]):
            # One clause alone, right under "Part Two". It is kept as a clause to check (direction 252).
            found.append(mark.line)
            continue
        if len(run) < 2 or not (at and any(earlier.order == (1, "") for earlier in marks[:at]) and any(earlier.order[0] == 2 for earlier in marks[:at])):
            continue
        if _is_a_part(lines, run, unheaded):
            found.append(mark.line)
    return found


_PART_ALONE = re.compile(r"^(?:(?:part|schedule|appendix|annex|chapter|section)\s+(?:\d{1,3}|[a-z]|[ivxlc]{1,7}|one|two|three|four|five|six|seven|eight|nine|ten)\b"
                         r"|(?:the\s+)?(?:schedule|appendix|annex)\W*$)", re.IGNORECASE)


def _part_above(lines, line):
    """Whether "Part Two", or "Part Two" and its title on a second line, stands right above this line."""
    above = [lines[one][0].rstrip(" .:") for one in (line - 1, line - 2) if one >= 0]
    return bool(above) and (bool(_PART_ALONE.match(above[0])) and _title_line(above[0]) or (
        len(above) > 1 and bool(_PART_ALONE.match(above[1])) and _title_line(above[1]) and _title_line(above[0])))


def _words_under(lines, mark):
    text = lines[mark.line + 1][0] if mark.line + 1 < len(lines) else ""
    return bool(text) and not _MARKER.match(text) and not text[:1].islower()


def _is_a_part(lines, run, unheaded):
    # Whether numbers that start again at this line are clauses of another part, and not a list in the clause above.
    line = run[0].line
    above, over = lines[line - 1][0] if line else "", lines[line - 2][0] if line > 1 else ""
    if _PART_TITLE.match(above) and _title_line(above.rstrip(":")):
        return True
    with_words = sum(_words_under(lines, one) for one in run)
    titled = _title_line(above) and not above.endswith(":") and bool(over) and (
        over.endswith(_ENDS) or _title_line(over) or bool(_MARKER.match(over)))
    return (with_words * 2 > len(run) and not above.endswith((":", ","))) or (titled and bool(unheaded or with_words))


def _by_run(lines):
    """The clauses of a document that numbers them plainly, found by the run of the numbers through the whole of it.

    A "1." inside clause 3 is no part of a run that goes on to 4, and a house number is no part of any. Returns the
    clauses, the lines before the first, and how many rows of a contents list were left out.
    """
    marks = _marks(lines)
    headed = _chain([mark for mark in marks if mark.heading])
    # Clauses with no headings: any line may begin one, and their numbers have one shape, "57." or "57".
    whole = max((_chain([mark for mark in marks if mark.stop is stop]) for stop in (True, False)), key=len)
    if whole:
        # Except one written the other way, "140" after "139.", where it is the very next number and a sentence ends
        # above it. It is worth less than a number passed over costs, so it never leaps.
        whole = _chain([mark if mark.stop is whole[0].stop else replace(mark, worth=0.7) for mark in marks
                        if mark.stop is whole[0].stop or (mark.words[:1].isupper() and mark.line and lines[mark.line - 1][0].endswith(_ENDS))])
    unheaded = 4 <= len(whole) >= len(headed) and 2 * sum(_is_sentence(mark, lines) for mark in whole) >= len(whole)
    main = whole if unheaded else headed
    if not main:
        return [], [text for text, _, _ in lines], 0
    # A document in parts, each with its own clause 1: the run is sought in each part, so that none is swallowed.
    able = [mark for mark in marks if (mark.stop is main[0].stop if unheaded else mark.heading)]
    parts, starts_at = [], _new_parts(lines, able, unheaded)
    if starts_at:
        for begin, end in zip([0, *starts_at], [*starts_at, len(lines)]):
            run = _chain([mark for mark in able if begin <= mark.line < end])
            if run:
                parts.append(run)
        main = parts[0]
    stands_again, left_out = _Again(lines), set()

    def twice(run):
        # The lines of this run that stand again elsewhere, where they are half of it or more: it is a contents list. Any
        # other line of it is kept, with a row of dots or without one (direction 252).
        same = [mark for mark in run if stands_again(mark.line, lines[mark.line][0])]
        return same if len(run) >= 3 and 2 * len(same) >= len(run) else []

    if len(parts) > 1:
        kept = []
        for run in parts:
            bare = sum(not mark.line + 1 < len(lines) or bool(_MARKER.match(lines[mark.line + 1][0])) or mark.row for mark in run)
            same = twice(run) if 2 * bare >= len(run) else []
            left_out.update(mark.line for mark in same)
            if not same:
                kept.append(run)
        parts = kept or parts
        main = parts[0]
    first = main[0].line
    # Before the first clause: a contents list, which is left out and said; and what only looks like a clause.
    rows = twice(_chain([mark for mark in marks if mark.row and mark.line < first and mark.line not in left_out]))
    left_out.update(mark.line for mark in rows)
    # A row that stands nowhere else is kept among the lines before the first clause, and is no clause.
    early = _chain([mark for mark in marks if mark.heading and mark.line < first and mark.line not in left_out and not (left_out and mark.row)])
    if len(early) >= 3 and len(lines[early[0].line:first]) <= 2 * len(early) and twice(early):
        # Headings with no words under them are a contents list too, with no dots.
        left_out.update(mark.line for mark in twice(early))
        early = []
    if left_out:
        # What stands among the rows of a contents list, or right beside them, has their dots and stands again, is a row too.
        near = [line for line in left_out if line < first]
        for line in range(max(0, min(near, default=0) - 3), min(first, max(near, default=-4) + 4)):
            if _without_dots(lines[line][0]) != lines[line][0] and stands_again(line, lines[line][0]):
                left_out.add(line)
    after_list = max((line for line in left_out if line < first), default=None)
    # After the last clause: a schedule that starts its own numbers again.
    runs = [early, main, *parts[1:]]
    rest = [mark for mark in marks if mark.line > runs[-1][-1].line and (unheaded or mark.heading)]
    while rest and len(runs) < 7:  # Five schedules. What comes after them stays in the words of the last clause.
        begin = next((at for at, mark in enumerate(rest) if mark.order[0] <= 2), None)
        more = _chain(rest[begin:]) if begin is not None else []
        if len(more) < 2 or more[0].order[0] > 2:
            break
        if sum(mark.row for mark in more) * 2 > len(more) and twice(more):
            left_out.update(mark.line for mark in twice(more))
        elif _is_a_part(lines, more, unheaded):
            runs.append(more)
        rest = [mark for mark in rest if mark.line > more[-1].line]
    starts = [mark for run in runs for mark in run]
    under = {id(mark): [] for mark in starts}
    before, owner, following = [], None, {mark.line: mark for mark in starts}
    for index, (text, page, _) in enumerate(lines):
        if index in following:
            owner = following[index]
        elif index not in left_out:
            (under[id(owner)] if owner and not (index < first and after_list is not None and index > after_list) else before).append((text, page))
    clauses, last, numbered = [], None, {mark.line: mark for mark in marks}
    held_before = {id(mark): under[id(prior)] for prior, mark in zip(starts, starts[1:])}
    for run in runs:
        for place, mark in enumerate(run):
            clause, held = Clause(mark.number, "", lines[mark.line][1], ""), under[id(mark)]
            if unheaded and run is not early:
                clause.section_unsure = _heading_unsure([line for line, _ in held_before.get(id(mark), ())])
                # The line above clause 1 may be the document's title, which is no heading of the clause.
                above = held_before.get(id(mark), before)
                if above is not before or not _LAW_NAME.search(above[-1][0] if above else ""):
                    clause.heading = _heading_above(above, 2 if above is not before else 1)
            if unheaded and run is not early and (_is_sentence(mark, lines) or len(mark.words) >= 45):
                if mark.words:
                    held.insert(0, (mark.words, clause.page))
            else:
                # The line as it stands. Without its dots and its last number it was only compared.
                own = _MARKER.match(lines[mark.line][0])
                clause.heading = " – ".join(filter(None, (clause.heading, own[3].strip() if own else mark.words)))
                if clause.heading:
                    _heading_goes_on(clause, held)
            if not mark.stop and _may_count(mark.words):
                clause.unsure.append(COUNT_NOTE.format(number=mark.number))
            row = numbered.get(mark.line - 1)
            own_words = bool(held) and held[0][0][:1].isupper() and place and run[place - 1].order[0] == mark.order[0] - 1
            if row and row.heading and mark.line - 1 not in following and row.order[0] == mark.order[0] - 1 and not own_words:
                # "2 Treasurer", which is no clause, stands on the line above "3 Secretary", which has no words under it.
                clause.doubted = IN_A_LIST
            if run is early:
                clause.doubted, clause.before = BEFORE_ONE, [line for line, _ in held]
            elif run is not main and not place:
                clause.unsure.append(STARTS_AGAIN)
            elif last and mark.order[0] > last.order[0] + 1 and place:
                clause.unsure.append(f"The number jumps from {last.number} to {mark.number}. A clause may be missing before this one.")
            last = mark
            clauses.append((clause, held))
    section = ""
    for place, (clause, held) in enumerate(clauses):
        # A small heading rules until the next. Where there may have been another since, none does, and Step 3 asks.
        section = clause.heading or ("" if clause.section_unsure else section)
        clause.section = section if unheaded else ""
        inner = _chain([mark for mark in _marks([(line, None, False) for line, _ in held]) if mark.stop is main[0].stop])
        if len(inner) >= 2 and inner[0].order == (1, "") and place + 1 < len(clauses) and clauses[place + 1][0].number == str(inner[-1].order[0] + 1):
            clause.unsure.append(f"Lines inside this clause are numbered from 1 to {inner[-1].number}, and the next clause is "
                                 f"{clauses[place + 1][0].number}. If they are clauses of their own, split them from this one.")
        for line, _ in held:
            named = _NAMED.match(line)
            if named and named[1].title() in ("Part", "Schedule") and (not named[3].strip() or named[3].strip()[0].isupper()):
                clause.unsure.append(f"“{line[:60]}” follows this clause. It may be a heading that stands above clauses.")
        dotted = [line for line, _ in held if _without_dots(line) != line]
        if len(dotted) >= 3 and len({_told(line)[1] for line in dotted}) == len(dotted) and (
                2 * sum(stands_again(None, line) for line in dotted) >= len(dotted)):
            # Lines with dots that stand again elsewhere. A row of dots to sign on, or to fill in, stands nowhere else.
            clause.doubted = CONTENTS
        clause.last_page = held[-1][1] if held else clause.page
        clause.words = _joined(clause, [line for line, _ in held])
        if not clause.words:
            clause.unsure.append("INTEVIA found this heading and no words under it.")
    return [clause for clause, _ in clauses], [line for line, _ in before], len(left_out)


def _clauses(lines):
    named, before, dropped = _by_name(lines)
    other = sum(not clause.number.isdigit() for clause in named)
    plain = _by_run(lines)
    if any(styled for _, _, styled in lines) or other >= 3 or other > len(plain[0]):
        # "Article IV", Roman numerals, or a heading that Word numbers itself.
        return named, before, dropped
    return plain


# Letters that begin an English word before another consonant. "tmheeting" begins with none of them.
_BEGINS = set("bl br by ch cl cr cy cz dr dw dy fj fl fr fy gh gl gn gr gy hy kh kn kr ky ll ly my mn ny ph pl pn pr ps pt py "
              "rh ry sc sh sk sl sm sn sp sq st sv sw sy sz th tr ts tw ty tz vy wh wr xy yt zy".split())


def _scrambled(words):
    # The first word whose letters cannot stand in this order, as when a PDF lays two lines of letters over each other.
    for word in re.findall(r"(?<![\w@./:-])[a-z]{6,}(?![\w@/:])", words):
        if not re.match(r"[a-z]?[aeiou]|http", word) and word[:2] not in _BEGINS or re.search(r"[^aeiouy]{7}", word):
            return word
    return ""


def _roman(value):
    words = ""
    for size, letters in ((100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        words += letters * (value // size)
        value %= size
    return words


def _skipped(clauses):
    # The numbers the clauses pass over, named as this document names its clauses. One gap is told with the clauses on
    # each side of it; several are one sentence, not a sentence for each.
    gaps, last = [], None
    for clause in clauses:
        if clause.doubted:
            continue
        *kind, printed = clause.number.split()
        value = _number_value(re.sub(r"(?<=\d)[A-Z]$", "", printed))
        if value is None:
            continue
        missing = [str(one) if printed[0].isdigit() else _roman(one) for one in range((last[0] if last else 0) + 1, value)]
        if missing:
            gaps.append((last, printed, kind[0] if kind else "clause", missing))
        last = value, printed
    if not gaps:
        return []
    if len(gaps) > 1:
        numbers = [number for *_, missing in gaps for number in (
            missing if len(missing) < 3 else [f"{missing[0]} to {missing[-1]}"])]
        return [f"INTEVIA did not find {sum(len(missing) for *_, missing in gaps)} of the clause numbers: {_listed(numbers)}."]
    last, printed, one, missing = gaps[0]
    named = (f"{one} {missing[0]}" if len(missing) == 1 else f"{one}s {_listed(missing)}" if len(missing) < 4 else
             f"{one}s {missing[0]} to {missing[-1]}")
    start = f"The clause numbers go from {last[1]} to {printed}" if last else f"The clause numbers start at {printed}"
    return [f"{start}, and INTEVIA did not find {named}."]


def own_number(line, clause=""):
    """The number a line of a clause begins with, as a clause of its own would carry it, and the line without it:
    "3.1 to teach" gives 3.1, and "(2) to teach" inside clause 3 gives 3(2). Two empty strings where it has none."""
    match = _OWN_NUMBER.match(line)
    if not match or match["whole"] and not _opens_a_clause(match, line[match.end():].strip(), clause, True):
        return "", ""
    return match["whole"] or f"{clause}({match['part']})", line[match.end():].strip()


_OWN_NUMBER = re.compile(r"^(?P<whole>\d{1,3}(?:\.\d{1,3})+|\d{1,3}[A-Z]?)(?P<stop>\.(?!\d)|(?=\s))\s*|^\(?(?P<part>\d{1,3}|[a-z]|[ivx]{1,4})\)\s*")
_COUNTED = re.compile(r"(?:charity |serving )?(?:trustees?|directors?|members?|people|persons?|governors?|officers?|votes?|days?|weeks?|months?|years?|hours?"
                      r"|per ?cent|january|february|march|april|may|june|july|august|september|october|november|december)\b", re.IGNORECASE)


def _may_count(rest):
    """Whether a number with no stop after it may count the words that follow: "4 Board members shall form a quorum". A
    word such as "The" or "If" is never counted, and a line that says nothing is a heading (direction 252)."""
    if re.match(r"[“\"‘']?(?:the|a|an|any|all|each|every|no|if|where|when|in|at|on|subject|this|these|that|it|they|nothing|nobody|there|unless|except|for|to)\b",
                rest, re.IGNORECASE):
        return False
    verb = _VERB.search(rest) or re.search(r"\b(?:forms?|constitutes?|makes?|suffices?|needs?|requires?)\b", rest, re.IGNORECASE)
    if not verb and not rest.endswith((".", ";")):
        return False
    return any(re.fullmatch(r"\w+s['’]?|people|persons?|women|men", word, re.IGNORECASE) for word in re.split(
        r"\W+(?=(?:the|a|an|any|all|each|every|no|of|in|at|for)\b)", rest[:verb.start()] if verb else rest, maxsplit=1, flags=re.IGNORECASE)[0].split()[:6])


COUNT_NOTE = "The number {number} here may be a count and not the number of a clause. Check it against your document."


def _opens_a_clause(match, rest, clause, on_its_own_line):
    """Whether a number at the start of a line or a sentence is a clause's number, and not one the sentence counts with:
    "5 trustees form a quorum" (direction 237). Where that is not sure, no number is given and the page asks for one."""
    number, capital = match["whole"], bool(re.match(r"[“\"‘']?[A-Z]", rest))
    root = re.match(r"\d*", clause)[0]
    if "." in number:
        return capital or not _COUNTED.match(rest) and bool(root) and number.startswith((clause + ".", root + "."))
    after = int(re.match(r"\d+", number)[0]) - int(root) if root else None
    if match["stop"]:
        return capital or on_its_own_line and after == 1 and not _COUNTED.match(rest)
    if not capital or _may_count(rest) or _COUNTED.match(rest) and (len(rest.split()) > 5 or rest.endswith((".", ";", ","))):
        return False
    return after is None or after == 1 or on_its_own_line and after > 0 or after == 0 and number[-1:].isalpha()


def own_numbers(parts, clause):
    """The number and the words of each part of a clause, in order. "(a)" under 3.1 is 3.1(a), and "(i)" under that is
    3.1(a)(i). Each part is (words, whether it begins a line)."""
    base, held = re.fullmatch(r"(.*?)((?:\(\w{1,4}\))*)", clause).groups()
    under, said = [(_kind_of_part(label, ""), label) for label in re.findall(r"\((\w+)\)", held)], []
    for words, on_its_own_line in parts:
        match = _OWN_NUMBER.match(words)
        rest = words[match.end():].strip() if match else ""
        if not match or match["whole"] and not _opens_a_clause(match, rest, base, on_its_own_line):
            said.append(("", ""))
            continue
        if match["whole"]:
            base, under = match["whole"], []
            said.append((base, rest))
            continue
        label = match["part"]
        kind = _kind_of_part(label, next((one for sort, one in reversed(under) if sort == "letter"), ""))
        at = next((place for place, (sort, _) in enumerate(under) if sort == kind), len(under))
        under = [*under[:at], (kind, label)]
        said.append((base + "".join(f"({one})" for _, one in under), rest))
    return said


def _kind_of_part(label, letter):
    # Which kind of part a mark is: (1), (a) or (i). The letter i after h is a letter, and so are v after u and x after w.
    if label.isdigit():
        return "digit"
    return "letter" if not re.fullmatch(r"[ivx]+", label) or len(label) == 1 and letter and ord(label) == ord(letter) + 1 else "roman"


def read_again(title, before, clauses, template=None):
    """The rules in clauses that a person has changed, split or added, read like every other (direction 237). Each
    clause's "unsure" then holds only what its rules made INTEVIA say."""
    for clause in clauses:
        clause.unsure = []
    return _facts(title, before, clauses, template)[0]


def read_again_apart(title, before, clauses, template=None, person=None):
    """What read_again gives, read in a process of its own with limits of length, time and memory, as a file is (direction
    274). The clauses' "unsure" are filled in. Raises Refused where the words are too long or take too long."""
    if sum(len(clause.words) + len(clause.heading) for clause in clauses) > MOST_WORDS:
        raise Refused("TOO_MANY_WORDS")
    with _a_turn(person):
        answer = _asked_apart(json.dumps({"again": [title, before, [asdict(clause) for clause in clauses], template]}).encode("utf-8"), AGAIN_SECONDS)
    if "refused" in answer:
        raise Refused("TOO_MANY_WORDS" if answer["refused"] == "TOO_LARGE" else "SLOW_WORDS")
    for clause, unsure in zip(clauses, answer["unsure"]):
        clause.unsure = unsure
    return [Fact(**fact) for fact in answer["facts"]]


@contextmanager
def _a_turn(person):
    """One of the two readings that go on at once, and never a second one for the same person."""
    if person is not None:
        with _ASKING:
            if person in _READERS:
                raise Refused("YOURS")
            _READERS.add(person)
    try:
        _take_a_turn()
        try:
            yield
        finally:
            _READING.release()
    finally:
        _READERS.discard(person)


def _take_a_turn():
    if _READING.acquire(blocking=False):
        return
    if not _WAITING.acquire(blocking=False):
        raise Refused("BUSY")
    try:
        if not _READING.acquire(timeout=WAIT_SECONDS):
            raise Refused("BUSY")
    finally:
        _WAITING.release()


def _asked_apart(given, seconds):
    # The way in stays open while the reading goes on. When the site is gone the system closes it, and the reading process
    # ends (direction 294). It is told its limit too, and ends itself a little after it.
    done = subprocess.Popen([sys.executable, "-I", __file__, str(seconds + 2)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    late = threading.Event()

    def stop():
        late.set()
        done.kill()
    limit = threading.Timer(seconds, stop)
    limit.daemon = True
    limit.start()
    try:
        try:
            done.stdin.write(b"%d\n" % len(given) + given)
            done.stdin.flush()
        except OSError:
            pass  # It ended before it had read everything. What it answered, if anything, is read below.
        answer = done.stdout.read()
    finally:
        limit.cancel()
        done.kill()
        for way in (done.stdin, done.stdout):
            try:
                way.close()
            except OSError:
                pass
        done.wait()
    try:
        return json.loads(answer.decode("utf-8"))
    except ValueError:
        # The process ended without an answer: stopped at its limit, out of memory, or stopped by the system.
        return {"refused": "TOO_SLOW" if late.is_set() else "DAMAGED"}

def _joined(clause, lines):
    # Mend line breaks only. A new paragraph starts where a numbered or lettered part starts.
    paragraphs = []
    for line in lines:
        if not paragraphs or _SUBCLAUSE.match(line) or clause.page is None:
            paragraphs.append(line)
        elif paragraphs[-1].endswith("-") and line[:1].islower():
            paragraphs[-1] += line
            note = "A word was split across two lines. Check the hyphen."
            if note not in clause.unsure:
                clause.unsure.append(note)
        else:
            paragraphs[-1] += " " + line
    return "\n".join(paragraphs)


_NUMBER_WORDS = {word: value for value, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen".split(), 1)}
_TENS = {word: value * 10 for value, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
# A number in words is read whole or not at all (direction 237): "twenty-five", "one hundred", "one hundred and five".
_UNIT = "one|two|three|four|five|six|seven|eight|nine"
_GAP = r"(?:\s?[-‐‑–]\s?|\s)"  # Between two words of a number: a space, or any of the marks a file uses for a hyphen.
_BELOW_100 = rf"(?:{'|'.join(_TENS)})(?:{_GAP}(?:{_UNIT}))?|{'|'.join(sorted(_NUMBER_WORDS, key=len, reverse=True))}"
WORD_NUMBER = rf"(?:(?:a|{_UNIT}){_GAP}hundred(?:(?:{_GAP}and{_GAP}|{_GAP})(?:{_BELOW_100}))?|{_BELOW_100})"
# What after a number says that it was only partly read: "one-half", "twenty odd", "1,215", "3.5", "1/3", "one or two", or a
# letter the file could not give. Before it: "two thousand and five", "and a half", "minus one".
_NUMBER_GOES_ON = (r"(?![-‐‑–\s]+(?:hundred|thousand|million|dozen|score|odd|half|halves|third|quarter|fifth|sixth|seventh|eighth|ninth|"
                   rf"tenth|twelfth|twentieth|hundredth|and (?:{'|'.join(_TENS)})|{'|'.join(_TENS)}|{'|'.join(_NUMBER_WORDS)}|and a half|(?:or|to) (?:\d|{_BELOW_100}))s?\b)"
                   r"(?!\s*[/½⅓⅔¼¾\ufffd]|[-–—]\s?\d|\s[–—]\s?\d|\.\d|,\d{3}\b)")
_NUMBER_BEGINS = r"(?<![\w/.,\ufffd\ue000‐‑–-])(?<!hundred )(?<!hundred and )(?<!thousand )(?<!thousand and )(?<!dozen and )"
# A number may stand in square brackets, left from a template: "at least [three] trustees". Up to six digits are read,
# so that "1215" is seen and asked about, and not passed over in silence.
_N = _NUMBER_BEGINS + rf"\[?(\d{{1,6}}|{WORD_NUMBER})\b{_NUMBER_GOES_ON}\]?(?:\s*\((?:\d{{1,6}}|{WORD_NUMBER})\))?"
# A number of people is never followed by a measure of time. "Not more than 15 months" is not a Board.
_PEOPLE = _N + r"(?!\s*(?:(?:clear|calendar|working)\s+)?(?:minutes?|months?|years?|days?|weeks?|terms?|hours?|per\b|%))"
_BOARD_FACTS = ("board_min", "board_max")
_BOARD_HEADING = re.compile(r"trustee|director|board|committee|governor", re.IGNORECASE)
_NOT_BOARD_HEADING = re.compile(
    r"meeting|appoint|retire|remov|decision|delegat|benefit|conflict|information|proceeding", re.IGNORECASE)
_MEETING_HEADING = re.compile(r"meeting|proceeding|decision|quorum|\bvot(?:e|es|ing)\b", re.IGNORECASE)
_DATE = re.compile(
    r"\b(\d{1,2}(?:st|nd|rd|th)?\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}"
    r"|(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}"
    r"|\d{1,2}/\d{1,2}/\d{4})\b")
_NAME = re.compile(r"\bname of the [\w \t’'“”\"()-]{0,70}?\bis\s+[“\"‘']?([^“”\"\n]{2,200}?)[”\"’']?\s*(?:\(|\.\s|\.$|$)",
                   re.IGNORECASE)


def _who(template):
    # The jurisdiction's own words for a trustee come first; the common ones are always understood.
    words = list((template or {}).get("words", {}).get("trustee", ())) + [
        "charity trustees", "trustees", "directors", "board members", "members of the board"]
    return "(?:" + "|".join(sorted({re.escape(word.lower()) for word in words if word}, key=len, reverse=True)) + ")"


# A majority is kept with what it is counted from: "a two-thirds majority of all the trustees" is one rule, and
# the share alone is another (direction 166). The words after "majority of" are kept to the next comma or stop.
MAJORITY = (r"(\d{1,3}\s?%|two[- ]thirds|three[- ]quarters|simple)\s+"
            r"(?:majority(?:\s+of\s+[^.,;]{0,80})?"
            # With or without the word "majority": "two-thirds of all the trustees" (direction 174).
            r"|of\s+(?:all\s+)?(?:of\s+)?(?:the|those)\s+(?:charity\s+)?(?:trustees|directors|members)\b[^.,;]{0,60}"
            r"|of (?:the|those)[^.]{0,40}(?:voting|votes(?:\s+cast)?))"
            # "By a majority of those eligible to vote", "of the votes cast": more than half, with what it is counted from.
            r"|\b(?:a|the)\s+majority\s+of\s+(?:all\s+)?(?:of\s+)?(?:the|those)\s+[^.,;]{0,80}|\bmajority\s+vote\b"
            r"|\bmore than half\b[^.,;]{0,80}")


def _patterns(template):
    # "At least one of the trustees must be 18" counts nobody: "of" and "the" never stand between number and noun. A word
    # that does stand there ("two co-opted trustees") is read, and _whole_board says whose number it is.
    who = r"(?:(?!of\b|the\b)[a-z-]+\s+){0,2}" + _who(template)
    # "The number of trustees shall not be less than four": the noun first, and the number after it.
    many = rf"number of {who} (?:shall|must|should|will|may|is|are|can)"
    never = r"(?: not be| be not| not| never be)"
    return (
        ("board_both", "", rf"{many}{never} (?:less|fewer) than\s+{_PEOPLE}\s+(?:nor|and not|or|and no|but not)\s+more than\s+{_PEOPLE}"
                           rf"|{many} be between\s+{_PEOPLE}\s+and\s+{_PEOPLE}"
                           rf"|not (?:less|fewer) than\s+{_PEOPLE}\s+(?:nor|and not|or|and no|but not)\s+more than\s+{_PEOPLE}\s+{who}"
                           rf"|\bbetween\s+{_PEOPLE}\s+and\s+{_PEOPLE}\s+{who}"),
        ("board_min", "Smallest Board", rf"minimum number of {who} (?:is|shall be)\s+{_PEOPLE}|{many}(?:{never} (?:less|fewer) than| be at least)\s+{_PEOPLE}|(?:at least|not (?:fewer|less) than|minimum of|no fewer than)\s+{_PEOPLE}\s+{who}"),
        ("board_max", "Largest Board", rf"maximum number of {who} (?:is|shall be)\s+{_PEOPLE}|{many}(?:{never} (?:more than|exceed)| be (?:at most|no more than))\s+{_PEOPLE}|(?:(?:not|no) more than|at most|maximum of)\s+{_PEOPLE}\s+{who}"),
        ("term", "How long a term lasts", rf"(?:term of(?: office of)?|serves? for|hold office for|elected for|appointed for)\s+(?:a (?:term|period) of\s+)?{_N}\s+(years?|months?)"),
        ("rotation", "Retirement by rotation", r"(one[- ]third|one[- ]half|half) of the (?:charity\s+)?(?:trustees|directors)[^.]{0,60}\bretire"),
        ("officers", "Who chooses officers", r"\b(?:chair|treasurer|secretary|officers)\b[^.]{0,80}\b(?:elected|appointed|chosen)\b[^.]{0,40}\bby\b[^.]{0,40}"),
        ("meeting_notice", "Notice of meetings", rf"{_N}\s+(clear\s+)?days[’']?\s+notice|notice of (?:at least\s+)?{_N}\s+(clear\s+)?days"),
        ("resignation_notice", "Notice of a resignation", rf"resign(?:s|ation)?\b[^.]{{0,80}}?{_N}\s+(days?|weeks?|months?)"),
        ("amendment", "How the constitution is changed", r"\b(?:amend(?:ed|ment)?|alter(?:ed|ation)?|chang(?:e|ed))\b[^.]{0,60}\b(?:constitution|articles|bylaws|by-laws|rules)\b|\b(?:constitution|articles|bylaws|by-laws|rules)\b[^.]{0,60}\b(?:amended|altered|changed)\b"),
    )


SOME_TRUSTEES = "INTEVIA is not sure that this number is for the whole Board."
MORE_SAID = "Your document says more about this number, and INTEVIA cannot hold all of it."
MAY_GO_ON = "INTEVIA is not sure where this number ends."
NEXT_CLAUSE = "The next clause seems to say more about this."
TWO_NUMBERS = "Your document gives more than one number for this."
_THE_BOARD = (r"(?:the |this |its |a |our )?(?:board(?: of (?:charity )?trustees)?|(?:management |executive )?committee|charity|s?cio|trust"
              r"|organisation|society|club|association)")
_CONDITION = r"(?:if|unless|except|where|when|until|save|provided|other than|excluding|not counting|for (?:each|every))"


def _whole_board(sentence, match, template):
    """Whether a number of trustees is the size of the whole Board. A rule about it opens like one, and after its noun
    says no more than where or when. With any other word it may be about the co-opted trustees, a committee or those
    present, and INTEVIA asks (direction 237)."""
    noun = r"(?:charity |serving )?" + _who(template)
    small = r"(?:shall |must |should |will |may )?(?:always |at all times )?"
    opens = (r"(?:\W*(?:\(?\w{1,4}\)|\d+(?:\.\d+)*\.?)\s*)*[\[(•\s]*(?:(?:subject to [^,;.]{0,80}|at (?:all|any) times?),? )?"
             r"(?:there (?:shall|must|should|will|may|can)(?: always| at all times)?(?: not)? be |there (?:is|are) "
             rf"|(?:the )?(?:number of )?{noun} {small}(?:number |be |is |consist of |comprise |total )?"
             rf"|{_THE_BOARD} {small}(?:have |has |consists? of |comprises? |(?:be |is )?(?:made up|composed) of )(?:a )?|(?:the |a )?)")
    before, after = sentence[:match.start()], sentence[match.end():]
    first = re.match(opens + rf"(?:not |no |at |between |(?:the |a )?(?:min|max)imum |{_PEOPLE})", before, re.IGNORECASE)
    if not re.fullmatch(opens, before, re.IGNORECASE) and not (first and re.fullmatch(
            rf".*?{_PEOPLE}(?:\s+{noun})?,?\s+(?:and|but|nor|or)?\s*(?:a |the )?", before, re.IGNORECASE)):
        return False
    between = re.search(rf"((?:[a-z-]+\s+){{0,2}}){_who(template)}", match[0], re.IGNORECASE)
    others = set(between[1].lower().split()) - {"charity", "serving", "number", "of", "than", "more", "least", "is", "be", "shall", "minimum", "maximum",
                                                "most", "fewer", "less", "the", "a", "and", "nor", "or", "between"} if between else set()
    if any(not re.fullmatch(rf"\d+|{WORD_NUMBER}", word) for word in others):
        return False
    closes = (r"(?:\s*[\])])*(?:\s+(?:in total|in all|in number|at (?:all times|any (?:one )?time|one time)|on the (?:board|committee)"
              r"|(?:holding|in) office|(?:may|shall|can|must) (?:serve|hold office|be in office|sit|act)(?: on the board)?))*"
              r"(?:\s*[\])])*\s*(?:$|[.;,:]|(?:and|nor|or|but)\s+(?:not|no|a|the|at|must|shall|may)\b)")
    if re.search(rf"\b(?:plus|besides|in addition|together with|as well as|apart from|subject to|not including|consent|approv\w*|first year|initially|at first|added|another|further|extra|additional|or such)\b|^\s*[,;:(]\s*(?:or|and)\s+{_PEOPLE}(?!\s+of\s+whom)", after, re.IGNORECASE):
        return False
    return bool(re.match(closes, after, re.IGNORECASE)) and not re.search(rf"\b{_CONDITION}\b", before + after, re.IGNORECASE)


def _plain(heading):
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", unicodedata.normalize("NFKC", heading).lower().replace("’", "").replace("'", "")).split())


# Words that do not change what a heading is about, and words that say one thing in several ways.
_LIGHT = set("the of and a an to for by in on this that its our their charity charitable cio scio organisation".split())
_SAME = {word: one for one, words in {
    "amend": "amendment amendments amending amended change changes changing changed alter alters altering alteration alterations",
    "meeting": "meetings proceedings proceeding", "trustee": "trustees director directors board committee governors",
    "member": "members membership general", "decision": "decisions", "retire": "retirement retiring",
    "remove": "removal removing", "appoint": "appointment appointments appointing", "take": "taking",
}.items() for word in words.split()}
_LAW = {"constitution", "constitutions", "rules", "rule", "articles", "article", "bylaws", "laws", "governing", "document"}


def _meaning(heading):
    # "Meetings of the charity trustees" and "Meetings of charity trustees" are one heading, and so are "Changing this
    # constitution" and "Amendment of constitution".
    words = {_SAME.get(word, word) for word in _plain(heading).split()} - _LIGHT
    return frozenset({"amend", "constitution"} if "amend" in words and words <= _LAW | {"amend"} else words)


def _kinds(clauses, template):
    # Name each clause by the jurisdiction's usual heading it carries. Return where each fact may be sought.
    homes = {}
    known = []
    for usual in (template or {}).get("clauses", ()):
        for key in usual.get("tells", ()):
            for told in (key, *_TOLD_WITH.get(key, ())):
                homes.setdefault(told, set()).add(usual["key"])
        known += [(_plain(heading), usual["key"]) for heading in usual.get("headings", ())]
    known.sort(key=lambda pair: len(pair[0]), reverse=True)
    meanings = {_meaning(usual): key for usual, key in known if _meaning(usual)}
    for clause in clauses:
        heading = _plain(clause.heading)
        clause.kind = next((key for usual, key in known if heading and heading == usual), "") or meanings.get(
            _meaning(clause.heading), "") or next((key for usual, key in known if usual and (
            heading == usual or heading.startswith(usual + " ") or (len(heading) > 12 and usual.startswith(heading)))), "")
    return homes


# A clause that sets a quorum is about how a meeting decides, so what carries a vote and what happens when votes are
# equal are sought there too. A vacancy is sought where the choosing of trustees is.
_TOLD_WITH = {"quorum": ("majority", "casting_vote"), "chosen_by_trustees": ("vacancy",)}
_AT_MEETINGS = ("quorum", "majority", "casting_vote")


def _sought_here(key, clause, template, homes, kinds):
    if key in _AT_MEETINGS and not clause.kind and _MEETING_HEADING.search(clause.heading):
        return True
    if template is None or not clause.heading:
        # With no template, the Board's size is never sought under a heading about something else the trustees do.
        return key not in _BOARD_FACTS or not _NOT_BOARD_HEADING.search(clause.heading)
    if key not in homes or clause.kind in homes[key]:
        return True
    # A document with no clause of its own for this says it in the clause about the trustees, if anywhere.
    return clause.kind == "trustees" and key not in _AT_MEETINGS and not homes[key] & kinds


def _sentences(words):
    return [part.strip() for part in re.split(r"(?<=[.;])\s+|\n", words) if part.strip()]


MOST_LETTERS = 600  # Of one rule. A longer sentence is shown as far as this, and Step 3 cannot then read it whole.
# A line that a rule runs on from: it stops at no stop, at a joining word, or at the colon of a list that gives the rule.
_RUNS_ON = re.compile(r"(?:[,–—]|\b(?:or|but|unless|except|if|where|than|of|be|is|and either))$|\b(?:quorum|number of (?:charity )?(?:trustees|directors)|major\w+)\b[^.;]*:$",
                      re.IGNORECASE)
_LIST_LINE = re.compile(r"^(?:\(\w{1,4}\)|\w{1,4}\)|\d{1,3}(?:\.\d{1,3})+|[a-z]\.|[•▪●])\s*", re.IGNORECASE)
# A sentence that goes on with the rule before it: "If there are more than nine trustees, it is one third."
_GOES_ON = re.compile(r"^\W*(?:if|where|when|but|however|unless|except|otherwise|in any other case|after that|this|that)\b[^.]*?"
                      r"\b(?:it|this|that|(?:the |this |that )?(?:number|quorum|figure|minimum|maximum))\s+(?:is|are|shall be|must be|will be|becomes?|rises?|falls?|goes)\b",
                      re.IGNORECASE)


# Between two words that may be one number, or two: "twenty" at the end of a paragraph and "Five" at the start of the
# next. No pattern reads across it, and a number beside it is asked about. It is never shown and never kept.
_CUT = "\ue000"
_SAID_AS_NUMBER = rf"(?:{'|'.join(_TENS)}|{'|'.join(_NUMBER_WORDS)}|hundred|thousand|dozen|half)"
_ENDS_IN_NUMBER = re.compile(rf"(?:\d|\b{_SAID_AS_NUMBER})\W{{0,2}}$", re.IGNORECASE)
_STARTS_WITH_NUMBER = re.compile(rf"\W{{0,2}}(?:\d|{_SAID_AS_NUMBER}\b)", re.IGNORECASE)
_TWO_NUMBERS_MEET = re.compile(rf"(\d|\b(?i:{_SAID_AS_NUMBER}))\s+(?=\d|(?-i:[A-Z])(?i:[a-z]+)\b)")
_LINKED = re.compile(r"(?:but|and|or|nor|if|except|unless|where|when|provided|save|however|otherwise|whichever|subject|until|while|in any other)\b")


def _carries_on(line, after):
    """Whether the next line goes on with this one: "YES", "PERHAPS" where only a number might, or nothing."""
    bare = _LIST_LINE.sub("", after)
    if line.endswith((";", ",")) and _LINKED.match(bare):
        return "YES"
    if re.search(r"[.;:?!][\"”’')\]]*$", line) or _LIST_LINE.match(after):
        return ""
    if after[:1].islower():
        return "YES"
    return "PERHAPS" if _ENDS_IN_NUMBER.search(line) and _STARTS_WITH_NUMBER.match(after) else ""


def _marked(text):
    # In a PDF the lines are joined already: "twenty Five trustees may ask" and "2 5" are marked where the two meet.
    def cut(match):
        after = re.match(r"\w+", text[match.end():])
        first = re.search(r"[A-Za-z]+$|\d$", match[1])
        if after and (after[0].isdigit() and first[0].isdigit() or re.fullmatch(_SAID_AS_NUMBER, after[0], re.IGNORECASE) and not first[0][:1].isupper()):
            return match[1] + _CUT
        return match[0]
    return _TWO_NUMBERS_MEET.sub(cut, text)


def _numbers_joined(words):
    """The words with each number whole, where it runs from one line or paragraph into the next."""
    lines = []
    for line in words.split("\n"):
        on = _carries_on(lines[-1], line) if lines and _ENDS_IN_NUMBER.search(lines[-1][-40:]) else ""
        if on and len(lines[-1]) < MOST_LETTERS:
            lines[-1] += (" " if on == "YES" else _CUT) + line
        else:
            lines.append(line)
    return _marked("\n".join(lines))


def _whole_sentences(words):
    """The sentences of a clause, each to its full stop and not to a semicolon, with the lines of a list that gives one rule."""
    lines, open_list = [], False
    for line in (line.strip() for line in _marked(words).split("\n")):
        if not line:
            continue
        on = _carries_on(lines[-1][-200:], line) if lines else ""
        if lines and len(lines[-1]) < MOST_LETTERS and (on or _RUNS_ON.search(lines[-1][-200:]) or (open_list and _LIST_LINE.match(line))):
            open_list = open_list or lines[-1].endswith(":")
            lines[-1] += (_CUT if on == "PERHAPS" else " ") + line
            open_list = open_list and not line.endswith(".")
        else:
            lines.append(line)
            open_list = False
    # A file that never ends a sentence costs no more: what comes after so many letters of one is not read as a rule.
    return [[part.strip()[:MOST_LETTERS] for part in re.split(r"(?<=\.)\s+", line) if part.strip()] for line in lines]


def _part_kind(part):
    if _CASTING.search(part) or re.search(r"\bequality of votes\b|\bvotes are equal\b", part, re.IGNORECASE):
        return "casting_vote"
    if any(form.search(part) for form in (*_SETS_QUORUM, _MUST_BE_PRESENT, _NONE_UNLESS)) and not _NOT_THE_QUORUM.search(part):
        return "quorum"
    return "majority" if majority_in(part) else ""


# A count that stands for people: before a noun for them, or with none, as in "three shall suffice".
_A_COUNT = re.compile(
    rf"(?:{_PEOPLE}(?=\s*(?:$|[.;,:)\ue000]|(?:(?:charity|serving|more|other|additional|co-opted|elected|remaining|voting|board)\s+)*"
    r"(?:trustees?|directors?|members?|people|persons?|governors?|of\s+(?:them|these|those|the|its|their|all))\b"
    r"|(?:shall|will|may|must|should|can|is|are|only|or|and|suffices?|do|does|if|unless|when|where|instead|whichever|in|at|on|for|during|until|after|before|while)\b))"
    r"|\[?\d{1,3}\s?(?:%|per\s?cent)|(?:one|two|three)[- ](?:third|half|quarter|fifth|tenth|twentieth)s?\b|\bhalf\b)", re.IGNORECASE)
_ENOUGH = re.compile(r"\b(?:suffices?|sufficient|enough|instead|needed|required|necessary|reduced|lowered|increased|raised|halved|doubled|trebled)\b", re.IGNORECASE)
_STANDS_ALONE = re.compile(r"^\s*(?:of\s+(?:them|these|those)\s+)?(?:shall|will|may|must|should|can|are|is|do|suffices?)\b", re.IGNORECASE)
_BACK = re.compile(r"\b(?:(?:it|this|that)(?=\s+(?:shall|must|will|may|can|is|does|applies|becomes|rises|falls|goes|drops))"
                   r"|(?:the|this|that|which|these)\s+(?:clause|paragraph|article|section|number|quorum|figure|minimum|maximum|limit|rule|requirement|majority|provision)(?!\s+(?:number\s+)?of\b))\b", re.IGNORECASE)
_APPLIES = re.compile(r"\b(?:not\s+apply|not\s+extend|appl(?:y|ies)\s+only|only\s+appl(?:y|ies)|(?:holds?|stands?)\s+only)\b", re.IGNORECASE)
_FOR_NOW = re.compile(r"\b(?:first\s+(?:\w+\s+)?(?:years?|months?|meetings?)|initial(?:ly)?|at first|until|during|while|to begin with|reconvened|resumed|adjourned|second meeting"
                      r"|emergency|urgent|temporar\w+|in winter|in summer)\b", re.IGNORECASE)
_OPENS_ON = re.compile(r"^\W*(?:but|however|except|unless|provided|save|otherwise|notwithstanding|despite|although|if|where|when|whenever|for|in|on|at(?! (?:least|most|any time|all times))|after|before|once|until|during|while)\b",
                       re.IGNORECASE)
_TURNS = re.compile(r"^\W*(?:but|however|except|unless|provided|save|otherwise|notwithstanding|despite|although)\b", re.IGNORECASE)
_ALL_COME = re.compile(r"\b(?:all|every)\b[^.;]{0,40}\b(?:trustees?|directors?|members?|of them)\b[^.;]{0,40}\b(?:present|attend)", re.IGNORECASE)
# Another matter: who is chosen or leaves, notice, asking for a meeting, money, papers, and what too few trustees may still do.
_OTHER_MATTER = re.compile(r"\b(?:elect|appoint|co-opt|choos|chosen|retir|resign|remov|notice|request|requisition|call(?:s|ed)?\s+(?:a|the)|cheques?|sign(?:s|ed|atur\w*)?\b|accounts?\b|serve[sd]?\b"
                           r"|term\b|age\b|aged\b|(?:over|under)\s+\d|counted\b|act\s+only|only\s+act|may\s+act|fill|vacanc)", re.IGNORECASE)

_ASKS_FOR = re.compile(r"\b(?:signed|request|requisition|call\s+(?:a|the)\s+meeting|notice)", re.IGNORECASE)


def _leans(sentence, next_to_it):
    """Whether a sentence says nothing whole by itself and leans on a rule beside it: another count for it ("for the first
    year three shall suffice"), a time or a matter it does not hold for, or a turn against it (direction 252)."""
    sentence = _LIST_LINE.sub("", sentence)  # The "(2)" a paragraph begins with counts nobody.
    counts = [match for match in _A_COUNT.finditer(sentence)]
    many = [match for match in counts if _count(match[0].strip("[]")) != "1"]
    enough = bool(_ENOUGH.search(sentence))
    if enough and not _ASKS_FOR.search(sentence) and (counts or re.search(r"\b(?:halved|doubled|trebled)\b", sentence, re.IGNORECASE)):
        return True
    if _BACK.search(sentence) and _APPLIES.search(sentence):
        return True
    if _FOR_NOW.search(sentence) and re.search(_PEOPLE, sentence, re.IGNORECASE) and re.search(r"\b(?:may|can)\s+(?:act|decide|meet)\b", sentence, re.IGNORECASE):
        return True
    if any(re.match(r"\s*of\s+(?:them|these|those|whom)\s+(?:shall|must|will|should)\b", sentence[match.end():], re.IGNORECASE) for match in counts):
        return True  # "Two of them must be elected members."
    if _OTHER_MATTER.search(sentence):
        return False
    if any(re.match(r"\s*(?:more|others?|extra)\b", sentence[match.end():], re.IGNORECASE) for match in re.finditer(_PEOPLE, sentence, re.IGNORECASE)):
        return True
    if many and not sentence[:many[0].start()].strip("( ") and not re.match(r"\s*(?:\w+\s+)?(?:trustee|director|member|people|person|governor)", sentence[many[0].end():], re.IGNORECASE):
        return True  # "Five where the charity holds land."
    if any(_STANDS_ALONE.match(sentence[match.end():]) for match in many) or _ALL_COME.search(sentence):
        return True
    if many and (_BACK.search(sentence) or _FOR_NOW.search(sentence)):
        return True
    if many and _OPENS_ON.match(sentence) and any(match.start() > sentence.find(",") for match in many):
        return True
    return next_to_it and bool(_TURNS.match(sentence))


def _sets_board(sentence):
    return bool(_BOARD_NUMBER.search(sentence))


_BOARD_NUMBER = re.compile(rf"\bnumber of [\w -]{{0,30}}(?:trustees|directors|members)\b[^.;]{{0,60}}?{_PEOPLE}"
                           rf"|(?:at least|at most|not? (?:fewer|less|more) than|(?:min|max)imum of|between)\s+{_PEOPLE}\s+(?:[a-z-]+\s+){{0,2}}(?:trustees|directors|members|governors)\b"
                           rf"|\b(?:board|committee)\b[^.;]{{0,40}}\b(?:consists?|comprises?|made up|composed)\b[^.;]{{0,20}}{_PEOPLE}", re.IGNORECASE)


def _leaning(words):
    """The sentences that lean on a rule, by that rule's own first words: {("quorum", sentence): [the leaning ones]}. The
    nearest rule before one is taken, or the nearest after it; one that speaks of coming to a meeting is the quorum's."""
    told = [" ".join(sentence.split()) for line in _whole_sentences(words) for sentence in line]
    kinds = [kind if (kind := _part_kind(sentence)) in ("quorum", "majority") else "" if kind else
             "board" if _sets_board(sentence) and not _leans(sentence, False) else "" for sentence in told]
    held = {}
    if not any(kinds):
        return held
    for at, sentence in enumerate(told):
        if kinds[at] or _part_kind(sentence) or not _leans(sentence, bool(at and kinds[at - 1])):
            continue
        if re.search(r"\badjourn|\bquorum\b[^.;]{0,30}\bnot (?:present|reached)", sentence, re.IGNORECASE) and not any(
                _count(match[0].strip("[]")) != "1" for match in _A_COUNT.finditer(sentence)):
            continue  # What happens when too few come to one meeting, with no number: "those present are the quorum".
        wanted = "quorum" if re.search(r"\bpresent\b|\battend|\bmeeting|\bquorum", sentence, re.IGNORECASE) else "majority" if re.search(
            r"\bmajority|\bagree|\bvote", sentence, re.IGNORECASE) else ""
        places = [place for place, kind in enumerate(kinds) if kind and (not wanted or kind == wanted or wanted not in kinds)]
        before, after = [place for place in places if place < at], [place for place in places if place > at]
        owner = before[-1] if before else after[0]
        held.setdefault((kinds[owner], told[owner]), []).append(sentence)
    return held


def _flat_words(words):
    return " ".join(" ".join(sentence for line in _whole_sentences(words) for sentence in line).split())


def _with_what_leans(rule, kind, leaning, flat):
    """A rule with the sentences that lean on it, as they stand in the document: with what is between them, so that a
    correction can still find the rule there by its own words."""
    said = " ".join(rule.split())
    more = [one for (sort, owner), held in leaning.items() if sort == kind and (owner in said or said in owner) for one in held if one not in said]
    places = [(flat.find(one), len(one)) for one in (said, *more)]
    if min(place for place, _ in places) < 0:
        return " ".join([said, *more])
    return flat[min(place for place, _ in places):max(place + size for place, size in places)] if more else said


def rules(words, kind):
    """Every rule of one kind, whole, with what leans on it anywhere in the same words."""
    leaning = _leaning(words) if kind != "casting_vote" else {}
    flat = _flat_words(words) if leaning else ""
    return [_with_what_leans(rule, kind, leaning, flat) for rule in _rules_alone(words, kind)]


def _rules_alone(words, kind):
    """Every rule of one kind in these words, whole: past a semicolon, and on into the sentence that changes it. What is
    said there of another matter is left out of it, and a rule for the other body is a rule of its own."""
    found = []
    for line in _whole_sentences(words):
        whole = []
        for sentence in line:
            if whole and whole[-1] and not _part_kind(sentence) and _GOES_ON.search(sentence) and re.search(_QUANTITY, sentence, re.IGNORECASE) \
                    and not re.search(r"\badjourn|\bnot (?:present|reached)\b", sentence, re.IGNORECASE):
                whole[-1] += " " + sentence
                continue
            held, last, lead = "", "", ""
            for part in re.split(r"(?<=;)\s+", sentence):
                its = _part_kind(part)
                if its == kind and not held and lead:
                    part = f"{lead} {part}"  # "Only on matters of procedure; the Chair has a casting vote."
                lead = f"{lead} {part}".strip() if not its and not held and (lead or _OPENS_ON.match(part) or re.match(r"\W*only\b", part, re.IGNORECASE)) else ""
                if its == kind and held and last and whose("", part) and whose("", held) and whose("", part) != whose("", held):
                    whole.append(held)
                    held = part
                elif its == kind or (held and not its):
                    held = f"{held} {part}".strip()
                elif held:
                    whole.append(held)
                    held = ""
                last = its or last
            whole.append(held)
        found += [rule for rule in whole if rule]
    return found


def _count(text):
    """A number in words as figures: "twenty-five" gives "25". Anything else is given back as it is."""
    said = text.strip().lower()
    if said.isdigit():
        return said
    if not re.fullmatch(WORD_NUMBER, said):
        return text
    total = 0
    for word in re.findall(r"[a-z]+", said):
        total = max(total, 1) * 100 if word == "hundred" else total + (
            1 if word == "a" else _NUMBER_WORDS.get(word) or _TENS.get(word) or 0)
    return str(total)


def _in_clause(clause):
    # A clause that is one sentence has its words as its heading, or a heading that is itself a sentence.
    if not clause.words.strip() or len(clause.heading.split()) > 8:
        return _sentences(clause.heading) + _sentences(clause.words)
    return _sentences(clause.words)


_OF_MEMBERS = re.compile(r"general meeting|\bagm\b|members[’']? (?:meeting|decision)|meetings? of (?:the |its )?(?:\w+ )?members"
                         r"(?! of the (?:board|committee))|by (?:the )?members\b(?! of the (?:board|committee))", re.IGNORECASE)
_OF_BOARD = re.compile(r"(?:board|trustees[’']?|directors[’']?|committee) (?:meeting|decision)|meetings? of (?:the )?(?:charity )?"
                       r"(?:trustees|directors|board|committee)", re.IGNORECASE)
_TRUSTEES = re.compile(r"\b(?:trustees|directors|board members|members of the (?:board|committee))\b", re.IGNORECASE)
_MEMBERS_WORD = re.compile(r"(?<!board )(?<!committee )\bmembers\b(?! of the (?:board|committee|trustees))", re.IGNORECASE)


def whose(heading, sentence):
    """Whose rule a sentence gives: "BOARD", "MEMBERS", or nothing where neither the sentence nor its heading says.

    The sentence is believed before the heading, so that a clause on both kinds of meeting never lends one body's
    number to the other."""
    for told in (sentence, heading):
        members, board = bool(_OF_MEMBERS.search(told)), bool(_OF_BOARD.search(told))
        if members != board:
            other = _TRUSTEES if members else _MEMBERS_WORD
            if told is not sentence and other.search(sentence) and not (_MEMBERS_WORD if members else _TRUSTEES).search(sentence):
                return ""  # A heading about members over a sentence about trustees, or the other way round: it is asked.
            return "MEMBERS" if members else "BOARD"
        if members and board:
            return ""
    if _BOARD_HEADING.search(heading) and not _MEMBERS_WORD.search(heading):
        return "BOARD"
    members, board = bool(_MEMBERS_WORD.search(sentence)), bool(_TRUSTEES.search(sentence))
    return "" if members == board else "MEMBERS" if members else "BOARD"


_QUANTITY = (rf"(?:{_PEOPLE}|\[?\d{{1,3}}\s?(?:%|per\s?cent)|(?:one|two|three)[- ](?:third|half|quarter|fifth|tenth|twentieth)s?\b"
             r"|\bhalf\b|\bmajority\b)")
_SETS_QUORUM = (
    re.compile(rf"\bquorum\b[^.;]{{0,120}}?(?:\b(?:is|are|be|of|comprises?)\b|:)[^.;]{{0,80}}?{_QUANTITY}", re.IGNORECASE),
    re.compile(rf"{_QUANTITY}[^.;]{{0,120}}?\b(?:be|is|are|forms?|constitutes?|makes?)\s+(?:a|the)\s+quorum\b", re.IGNORECASE))
# These speak of a quorum and set none: whether one is present, who is counted in it, and what happens without it.
_NOT_THE_QUORUM = re.compile(
    r"\bquorum\b[^.;]{0,30}?\b(?:is|are|be|was)\s+(?:not\s+|no longer\s+)?(?:present|reached|lost|achieved)\b(?![^.;]{0,40}\bquorum (?:is|shall|for|of)\b)"
    r"|\bcounted (?:in|towards?) (?:the|a) quorum|\bceases?\b[^.;]{0,30}\bquorum|\bquorum ceases?\b|\badjourned meeting\b", re.IGNORECASE)
_MUST_BE_PRESENT = re.compile(rf"{_QUANTITY}[^.;]{{0,60}}?\b(?:must|shall|need to|have to|are)\s+(?:be\s+)?present\b", re.IGNORECASE)
# "No decision can be made by the charity trustees unless at least three trustees take part in it": the same rule. Only
# a decision of any kind counts: "No decision to sell land unless …" is about that one matter, and is not taken.
_NONE_UNLESS = re.compile(
    r"\bno\s+(?:decisions?|business|resolutions?)\s+(?:can|may|shall|will|must|is|are|to)\b(?:\s+(?:be|made|taken|passed|transacted|done|valid|"
    r"by|at|in|of|a|an|any|the|its|their|charity|trustees|directors|members|board|committee|council|meetings?|general))*\s*,?\s+unless\s+"
    rf"[^.;,]{{0,40}}?{_QUANTITY}[^.;,]{{0,60}}?\b(?:take|takes|taking|participate[sd]?|took)\b(?:\s+part\b)?", re.IGNORECASE)
_NO_NUMBER_QUORUM = re.compile(r"\bquorum\b[^.;]{0,60}?\b(?:is|shall be|must be|will be)\s+(?!not\b|present\b|counted\b)", re.IGNORECASE)
# A share of the members who may ask for something, or agree to shorter notice, carries no vote.
_NOT_A_MAJORITY = re.compile(r"\b(?:request|requisition|demand|shorter notice|short notice|requirement for)", re.IGNORECASE)
_DECIDES = re.compile(r"decid|decision|agree|pass|carried|resol|question|\bvot|determin|approv|amend|chang|alter", re.IGNORECASE)
_NO_MEETING = re.compile(r"in writing|written resolution|electronic|by e-?mail|without a meeting|outside (?:of )?a meeting", re.IGNORECASE)


def quorum_sentences(sentences, heading=""):
    """The sentences that set a quorum, in order. "No decision unless a quorum is present" sets none."""
    set_here = [sentence for sentence in sentences
                if any(form.search(sentence) for form in _SETS_QUORUM) and not _NOT_THE_QUORUM.search(sentence)]
    if not set_here:
        # "At least three trustees must be present", with no word "quorum" in it, or under the heading "Quorum".
        named = re.search(r"\bquorum\b", heading, re.IGNORECASE)
        set_here = [sentence for sentence in sentences if (_MUST_BE_PRESENT.search(sentence) or _NONE_UNLESS.search(sentence) or (
                        named and re.search(_QUANTITY, sentence, re.IGNORECASE) and re.search(r"\bpresent\b", sentence, re.IGNORECASE)))
                    and not re.search(r"\bquorum\b|\badjourn", sentence, re.IGNORECASE)]
    # "The quorum is the number the trustees decide" gives no number. It is still what the document says.
    return set_here or [sentence for sentence in sentences
                        if _NO_NUMBER_QUORUM.search(sentence) and not _NOT_THE_QUORUM.search(sentence)]


# A committee of the Board, where the Board itself is not called "the committee".
_A_COMMITTEE = re.compile(r"\bcommittees\b|\bsub-?\s?committee\b|\b(?!the\b|this\b|our\b|management\b|executive\b|of\b|or\b)[\w-]+\s+committee\b", re.IGNORECASE)
COMMITTEE_QUORUM = "This clause gives a quorum for a committee. INTEVIA does not take it for the Board's."


def quorum_rules(words, heading="", section=""):
    """Each body's quorum as this clause gives it, whole: ({"BOARD": "The quorum is …"}, whether one was a committee's).
    Two sentences for one body are one rule, with what stands between them, so that neither is followed alone."""
    sets, committee = [], False
    named = re.search(r"\bquorum\b", heading, re.IGNORECASE)
    whole, leaning = _rules_alone(words, "quorum"), _leaning(words)
    if not any(quorum_sentences([rule]) and re.search(r"\bquorum\b", rule, re.IGNORECASE) for rule in whole):
        whole = quorum_sentences([sentence for line in _whole_sentences(words) for sentence in line], heading)
    flat = _flat_words(words)
    for rule in whole:
        if re.search(r"\bquorum\b", " ".join(whole), re.IGNORECASE) and not re.search(r"\bquorum\b", rule, re.IGNORECASE):
            continue
        at = flat.find(" ".join(rule.split()))
        before = re.split(r"(?<=[.;])\s+", flat[:at].rstrip())[-1] if at > 0 else ""
        # "A committee may meet when it wishes. The quorum is two": of the committee, unless it is a part of its own.
        follows = _A_COMMITTEE.search(before) and not _OF_BOARD.search(rule) and not _OF_MEMBERS.search(rule) and (
            re.search(r"\b(?:its|their|such)\b", rule, re.IGNORECASE) or not (named or _SUBCLAUSE.match(rule) or _part_kind(before)))
        told = _A_COMMITTEE.search(rule) or follows
        if told and not re.search(r"\bcommittee\b", heading, re.IGNORECASE):
            committee = True
            continue
        sets.append((whose(heading or section, rule), at, " ".join(rule.split())))
    bodies = {}
    for body, at, rule in sets:
        first = bodies.get(body, (at, 0))[0]
        bodies[body] = (first, flat[first:at + len(rule)] if min(first, at) >= 0 else f"{bodies[body][1]} {rule}" if body in bodies else rule)
    return {body: _with_what_leans(rule, "quorum", leaning, flat) for body, (_, rule) in bodies.items()}, committee


# A majority for one matter carries no other vote: selling land, choosing the Chair, ending a meeting.
_ONE_MATTER = re.compile(r"\b(?:decision|resolution|vote|motion|proposal)s?\s+to\s+(?!be\b|the\s+vote\b)[a-z]+|\b(?:sell|sale|selling|buy|land|borrow|lend|adjourn|remov|expel|expuls"
                         r"|suspend|amend|alter|dissol|wind(?:ing)?[- ]up|merg|transfer|chang(?:e|ed|ing)\s+(?:this|the)\s+(?:constitution|rules)|(?:constitution|rules)\s+(?:may|can|shall|must)\s+(?:only\s+)?be\s+chang)"
                         r"|\b(?:chair\w*|treasurer|secretary|officers?|trustees?|directors?)\s+(?:shall be |must be |is |are |may be |will be )?(?:elected|appointed|chosen|removed)\b"
                         r"|\b(?:elect|appoint|choose|co-opt)\b", re.IGNORECASE)
_BUT = re.compile(r"\b(?:but|except|exception|unless|save|however|other than|provided)\b", re.IGNORECASE)
_NOT_ENOUGH = re.compile(r"\b(?:not|never)\b[^.;]{0,40}\b(?:carried|passed|decided|made|taken|enough|sufficient)\b(?![^.;]*\b(?:unless|except|without|until|other than)\b)", re.IGNORECASE)


def _one_matter(rule):
    return bool(_ONE_MATTER.search(re.sub(r"\b(?:other than|except(?: for)?|with the exception of)\b[^,.;]*", "", rule, flags=re.IGNORECASE)))


def majority_in(sentence):
    """What carries a vote, as the sentence says it with what it is counted from, or nothing."""
    match = re.search(MAJORITY, sentence, re.IGNORECASE)
    if not match or _NOT_A_MAJORITY.search(sentence) or _NOT_ENOUGH.search(sentence):
        return ""
    # A share of the trustees who retire, and a quorum, are not a majority (direction 174).
    if "majorit" not in match[0].lower() and re.search(r"\bquorum\b|\bretir", sentence, re.IGNORECASE):
        return ""
    plain = match[1] is None
    if (plain and not _DECIDES.search(sentence)) or re.search(r"\bsignified\b|\bconsent\b", match[0], re.IGNORECASE):
        # "When a majority has signified its agreement" says when a decision counts, not what carries it.
        return ""
    said = match[0]
    if said[-1:].isalnum() and sentence[match.end():match.end() + 1].isalnum():
        said = said.rsplit(" ", 1)[0]  # The pattern's length ran out inside a word.
    return re.sub(r"^(?:a|the)\s+(?=majority)", "a ", said.strip(), flags=re.IGNORECASE)


_CASTING = re.compile(r"\bcasting\s+vote|\bcasting\)\s+vote|\bsecond\s+vote\b", re.IGNORECASE)


# What a clause says of a casting vote. The first four are the only answers another part of INTEVIA may act on.
CHAIR_CASTS, WHO_CHAIRS_CASTS = "the Chair has a casting vote", "whoever chairs the meeting has a casting vote"
NOBODY_CASTS, SOMEBODY_CASTS = "nobody has a casting vote", "there is a casting vote"
NOT_A_SECOND = ", and not a second vote"
CASTING_UNSURE = "INTEVIA is not sure who has a casting vote here, or when."
_WHO_CHAIRS = re.compile(r"\bperson\b[^.;]{0,30}\bchair|\bwho(?:ever)?\s+(?:\w+\s+)?(?:chairs|is chairing|is in the chair)|\bchair\w*\s+(?:of|at|for)\s+(?:the|that|a|any)\s+(?:\w+\s+)?meeting|\bpresid", re.IGNORECASE)
_THE_CHAIR = re.compile(r"(?<!vice )(?<!deputy )(?<!vice-)(?<!deputy-)\b(?:chair(?:man|woman|person)?)\b(?!\s+(?:of|at|for)\s+(?:the|that|a|any)\s+(?:\w+\s+)?meeting)", re.IGNORECASE)


SECOND_UNSURE = "Your document gives a second vote. INTEVIA is not sure that this is a casting vote."
# Every word a plain rule on a casting vote is made of. One with any other word may hold a limit, and is asked about.
_CASTING_WORDS = set("""a acting addition additional against agm all already an and any are arising as at be been being board both but by cannot case cases cast casting chair
chairing chairman chairperson chairs chairwoman charity circumstances committee decided deciding decision decisions director directors divided does do each either eligible entitled equal
equality equally ever evenly event every exercise extra for further general give given had hands has have having he her his if in is issue it made majority may meeting meetings member
members motion motions must neither never no nobody none nor not number of on one only or other own person poll present presides presiding put question questions
resolution resolutions result second shall she should show side sides simple so split taken that the their them then there they those tie tied ties to trustee trustees two under
upon use vote votes voting when whenever where whether which who whoever will without""".split())
_TIE = r"(?:equality|equal|equally|evenly|tie|tied|ties|split|divided)"
_IN_A_TIE = re.compile(rf"\b(?:only )?(?:if|where|when|whenever|should|in|on|upon) (?:(?:the|event|case|cases|of|a|an|any|there|is|are|be|number|votes?|voting|cast|for|and|against|at|"
                       rf"result|either|both|sides?) )*?{_TIE}\b(?: (?:of|in|number|votes?|cast|divided|split|on|both|sides|for|and|against))*")
_NEVER_MIND = re.compile(r"\b(?:(?:in|under) any (?:circumstances|event|case)|at any time|ever)\b")
_NOT_SECOND = re.compile(r"\b(?:(?:but|and) )?(?:(?:he|she|they) )?(?:(?:shall|does|do|will|may|must|has|have) )?(?:not|no|never|without)(?: (?:have|having|be|entitled|to|also))*(?: (?:a|any))?"
                         r" (?:second|additional|extra) vote\b")
_HOLDER = (r"(?:(?:the|a|any|one|other|chair|chairman|chairwoman|chairperson|person|trustees?|directors?|members?|of|at|meetings?|general|charity|board|committee|present|who|whoever|is|chairs|"
           r"chairing|presides|presiding|nor|or|then) )*")
_HOLDS = r"(?:(?:have|has|be|is|entitled|to|exercise|use|give|cast|a|an|any|second|additional|or|nor) )*casting vote"
_DENIED = re.compile(rf"(?:{_HOLDER}(?:(?:shall|will|may|must|can|does|do|is) (?:not|never)|cannot|never|(?:(?:shall|will|may|must) )?(?:has|have) no) {_HOLDS}"
                     rf"|(?:nobody|no one|none of|neither|no) {_HOLDER}(?:(?:shall|will|may|must|can|has|have|is) )*{_HOLDS}|(?:there )?(?:(?:shall|will|must|is) )?(?:be )?no {_HOLDS})"
                     r"(?: (?:at|of|in) (?:(?:the|a|any|meetings?|general|board|trustees|members|of|charity|committee) ?)*)?"
                     r"(?: on (?:them|it|these|those|this|that))?")


def casting_vote(sentence):
    """What a sentence says of a casting vote: (the answer, "") or, where it is not sure, ("", why), or nothing.

    The sentence is read whole, on both sides of its verb. A denial, a limit or any word INTEVIA does not know in such a
    rule is never passed over (direction 252). "A casting vote but not a second vote" is a casting vote, and the answer
    says both. "No second or casting vote" is none. A second vote alone is not taken for a casting vote."""
    if not _CASTING.search(sentence):
        return None
    said = re.sub(r"^\W*(?:\(?\w{1,4}\)|\d+(?:\.\d+)*\.?|[a-z]\.)\s+", "", sentence.lower().strip())
    said = " ".join(re.findall(r"[a-z0-9%]+", re.sub(r"['’]s?\b", "", said.replace("no-one", "no one"))))
    if not re.search(r"\bcasting\b", said):
        # "The Chair has no second vote" says nothing of a casting vote.
        return None if _NOT_SECOND.search(said) else ("", SECOND_UNSURE)
    chairs, chair = bool(_WHO_CHAIRS.search(sentence)), bool(_THE_CHAIR.search(_WHO_CHAIRS.sub("", sentence)))
    unsure = "", CASTING_UNSURE
    said = " ".join(_NEVER_MIND.sub(" ", said).split())
    if set(said.split()) - _CASTING_WORDS:
        return unsure
    rest = " ".join(_IN_A_TIE.sub(" ", said).split())
    if re.search(r"\b(?:only|if|where|when|whenever|should|cases?)\b", rest):
        return unsure  # A limit, or a condition that is not that the votes are equal.
    held = " ".join(_NOT_SECOND.sub(" ", rest).split())
    if not re.search(r"\b(?:nobody|no|not|never|without|nor|neither|none|cannot|but)\b", re.sub(r"\bbut (?=has\b|have\b|shall have\b)", "", held)):
        if not chairs and not chair:
            return unsure
        return (WHO_CHAIRS_CASTS if chairs else CHAIR_CASTS) + (NOT_A_SECOND if held != rest else ""), ""
    if held == rest and _DENIED.fullmatch(held) and (chairs or chair or re.match(r"(?:nobody|no|none|neither|there)\b", held)):
        return NOBODY_CASTS, ""
    return unsure


# A meeting named as an exception does not make the grant a rule for meetings.
_CAST_MEETING = (r"(?:at|in|during) (?:a |the |any )?(?:board |trustees'? )?meetings?"
                 r"(?: of (?:the )?(?:charity )?(?:trustees|board|directors))?")
_CAST_EXCLUDES_MEETING = re.compile(
    rf"\b(?:except|save|other than|(?:but )?(?:not|never)) (?:{_CAST_MEETING}|meetings?)\b"
    rf"|\b(?:but|and) no (?:second or )?casting vote {_CAST_MEETING}\b", re.I)
_CAST_OUTSIDE_END = re.compile(
    r"(?:(?:but|only) )?(?:(?:for|on|by) written (?:resolutions?|decisions?)|in writing|"
    r"outside (?:of )?(?:a )?meetings?|in discussion|without a meeting|by e-?mail|electronically)", re.I)
_CAST_NAMED_GRANT = re.compile(r"(?:the )?(?:chair|president|treasurer|secretary|vice chair|deputy chair)"
                               r" (?:(?:shall|may|will) )?(?:has|have|exercise|use|cast) (?:a |an )?casting vote", re.I)


# "Not only at a meeting", and an exception for a kind of meeting that the words above do not name. Neither makes the grant a
# rule for meetings only, so a person is asked where it holds.
_CAST_NOT_ONLY_MEETING = re.compile(
    r"\b(?:not|never) (?:only|just|merely|solely|simply|limited|confined|restricted)(?: to)?\b[^.;]{0,40}?\bmeetings?\b", re.I)
_CAST_SPARES_A_MEETING = re.compile(
    r"\b(?:except|save|other than|apart from|excluding|unless|but not)(?: (?:for|when|where|if))?(?: (?:it is|held))?(?: (?:at|in|during))?"
    r"(?: (?:a|an|the|any|all|such|its|their|annual|general|special|extraordinary|formal|physical|ordinary|board|trustees?|directors?|members?|"
    r"trustees'|directors'|members'))* meetings?\b|\b(?:except|save) that\b[^.;]{0,60}?\bmeetings?\b", re.I)
_CAST_DENIED = re.compile(r"\b(?:no|not|nobody|no one|none|neither|nor|never|cannot|without)\b[^.;]*\bcasting vote\b", re.I)


def _spares_a_meeting(words):
    if _CAST_NOT_ONLY_MEETING.search(words):
        return True
    match = _CAST_SPARES_A_MEETING.search(words)
    # "No casting vote except at a general meeting" is a denial everywhere else, and stays one.
    told = match and (words[:match.start()] if _CASTING.search(words[:match.start()]) else words[match.end():])
    return bool(match) and not _CAST_DENIED.search(told)


def casting_meeting_scope(sentence):
    if not _CASTING.search(sentence):
        return None
    # The rest of a qualified exception may change its meaning; do not decide from a fragment.
    words = " ".join(sentence.replace("\u2019", "'").split())
    match = _CAST_EXCLUDES_MEETING.search(words)
    if not match:
        return "ASK" if _spares_a_meeting(words) else None
    before = words[:match.start()].rstrip(" ,;:")
    answer, why = casting_vote(before) or ("", "")
    unplaced = before
    if why:
        # A plainly named way of deciding outside meetings can precede the exclusion.
        unplaced = re.sub(rf"\s+{_CAST_OUTSIDE_END.pattern}$", "", before, flags=re.I)
        if unplaced != before:
            answer, why = casting_vote(unplaced) or ("", "")
    # An exception to a denial is not an exception to a grant.
    if answer == NOBODY_CASTS and not why:
        return None
    if why and re.search(r"\b(?:no|not|never|nobody|neither|none|cannot|without)\b", unplaced, re.I):
        return "ASK"
    after = words[match.end():].strip(" ,;:.")
    if not before and after:
        following, uncertain = casting_vote(after) or ("", "")
        if not uncertain and following == NOBODY_CASTS:
            return None
        if ((not uncertain and following.removesuffix(NOT_A_SECOND) in (CHAIR_CASTS, WHO_CHAIRS_CASTS))
                or _CAST_NAMED_GRANT.fullmatch(after)):
            return "OUTSIDE"
    if after and not _CAST_OUTSIDE_END.fullmatch(after):
        return "ASK"
    if ((not why and answer.removesuffix(NOT_A_SECOND) in (CHAIR_CASTS, WHO_CHAIRS_CASTS))
            or _CAST_NAMED_GRANT.fullmatch(unplaced)):
        # A plain grant followed by an unqualified exclusion of meetings.
        # A separate mention of meetings may instead be a contradiction.
        if not re.search(r"\b" + _CAST_MEETING + r"\b", before, re.I):
            return "OUTSIDE"
    return "ASK_OUTSIDE"


def casting_rules(words):
    """Each rule on a casting vote in these words, with a next sentence that turns back to it: "This holds only for …"."""
    told, found = [sentence for line in _whole_sentences(words) for sentence in line], _rules_alone(words, "casting_vote")
    limits = [sentence for sentence in told if _BACK.search(sentence) and _APPLIES.search(sentence) and not _CASTING.search(sentence)]
    for at, rule in enumerate(found):
        if limits:
            found[at] = " ".join([rule, *(limit for limit in limits if limit not in rule)])
            continue
        for place, sentence in enumerate(told[:-1]):
            after = told[place + 1]
            if _CASTING.search(sentence) and (sentence in rule or rule in sentence) and not _part_kind(after) and (
                    _TURNS.match(after) or (_OPENS_ON.match(after) and "," not in after) or re.match(r"\W*(?:\(\w+\)\s*)?(?:it|this|that|these|such|he|she|they|only|the (?:right|power|vote|rule|provision))\b", after, re.IGNORECASE)):
                found[at] = f"{rule} {after}"
                break
    return found


_ONE_TRUSTEE = r"(?:trustees?|directors?|board members?|committee members?|members? of the (?:board|committee))"
_CHOOSES = re.compile(rf"^(?P<by>[^.;:]*?)\b(?:elects?|appoints?|co-opts?|chooses?|fill)\b(?P<what>[^.;:]{{0,60}}?)\b(?:{_ONE_TRUSTEE}|vacanc(?:y|ies))\b",
                      re.IGNORECASE)
_CHOSEN = re.compile(rf"\b(?:{_ONE_TRUSTEE}|vacanc(?:y|ies))\b[^.;:]{{0,120}}?\b(?:elected|appointed|co-opted|chosen|filled)\b[^.;:]{{0,100}}?"
                     r"\bby\b(?P<by>[^.;:]{0,110})", re.IGNORECASE)
_NOT_CHOOSING = re.compile(r"\b(?:may|shall|must|can|do|does)\s*not\b|\bnot\s+(?:\w+\s+){0,2}(?:elected|appointed)\b|\bdeemed\b|\bmay act only\b|\bmay only act\b|\bso appointed\b|\bone of their number\b", re.IGNORECASE)
_YEARLY = re.compile(r"annual general meeting|\bagm\b|annual meeting", re.IGNORECASE)
_BETWEEN = re.compile(r"\bat any time\b|\bvacanc|\bco-opt|\badditional\b|\bcasual\b|\bbetween\b", re.IGNORECASE)


def _choosing(sentence, who):
    # Who chooses trustees, and when: ("The members or the trustees", "vacancy") for a place filled between meetings.
    if _NOT_CHOOSING.search(sentence):
        return None
    found = _CHOOSES.search(sentence) or _CHOSEN.search(sentence)
    if not found:
        return None
    by = found["by"]
    if found.re is _CHOSEN:
        by = re.split(r"\b(?:from among|from amongst|from the|out of|has|have|shall|must|who|to act)\b", by, flags=re.IGNORECASE)[0]
    members = bool(_MEMBERS_WORD.search(by) or re.search(r"\bgeneral meeting\b", by, re.IGNORECASE))
    trustees = bool(re.search(rf"\b{who}\b|\bthe (?:board|committee)\b", by, re.IGNORECASE))
    if not members and not trustees:
        return None
    value = "The members or the trustees" if members and trustees else "The members" if members else "The trustees"
    before_next = re.sub(r"\buntil\b[^.;]*", "", sentence, flags=re.IGNORECASE)
    when = "vacancy" if _BETWEEN.search(before_next) and not _YEARLY.search(before_next) else (
        "chosen_by_members" if members else "chosen_by_trustees")
    return value, when, bool(_YEARLY.search(before_next))


# A Board of a hundred or more is taken for a mistake in the reading: a 12 crossed out beside a 15 is read as 1215.
MOST_ON_A_BOARD = 99
_BODY_SAID = {"BOARD": {"quorum": "Quorum at Board meetings", "majority": "How the Board decides",
                        "casting_vote": "If the votes are equal at a Board meeting"},
              "MEMBERS": {"quorum": "Quorum at members' meetings", "majority": "How the members decide",
                          "casting_vote": "If the votes are equal at a members' meeting"},
              # Neither the sentence nor its heading says whose meeting it is. The founder is asked at Step 3.
              "": {"quorum": "Quorum at a meeting", "majority": "How a meeting decides", "casting_vote": "If the votes are equal"}}
# A majority for one matter. Step 3 shows it and follows it for nothing.
ONE_MATTER = {"BOARD": "How the Board decides one matter", "MEMBERS": "How the members decide one matter", "": "How one matter is decided"}
WHOSE = {label: body for body, labels in _BODY_SAID.items() for label in (*labels.values(), ONE_MATTER[body])}
SAID_TWICE = "This clause gives a quorum in more than one sentence. Check which one is the rule."
BRACKETS = "This clause has words in square brackets. They may be blanks left from a template."
# What the reader says of a clause because of the rules in it. These change when its words do.
RULE_NOTES = (BRACKETS, SAID_TWICE, COMMITTEE_QUORUM)


def _doubted(facts):
    # A number that cannot be right is kept as read, and never offered as found.
    def doubt(fact):
        fact.value, fact.read_as = "", fact.value or fact.read_as

    for fact in facts:
        if fact.key in _BOARD_FACTS and fact.value.isdigit():
            twice = [{_count(one), _count(other)} for one, other in re.findall(
                rf"\b(\d{{1,6}}|{WORD_NUMBER})\]?\s*\((\d{{1,6}}|{WORD_NUMBER})\)", fact.quote, re.IGNORECASE)]
            if not 1 <= int(fact.value) <= MOST_ON_A_BOARD or any(len(pair) > 1 and fact.value in pair for pair in twice):
                doubt(fact)
    # A number INTEVIA was not sure of is dropped where another sentence gives the Board's number surely.
    given = {key for key in _BOARD_FACTS if any(fact.key == key and (fact.value or not fact.why) for fact in facts)}
    facts[:] = [fact for fact in facts if fact.why != SOME_TRUSTEES or fact.key not in given]
    sizes = {key: [fact for fact in facts if fact.key == key and fact.value.isdigit()] for key in _BOARD_FACTS}
    for same in sizes.values():
        if len({fact.value for fact in same}) > 1:
            for fact in same:
                doubt(fact)
                fact.why = TWO_NUMBERS
    for least in sizes["board_min"]:
        for most in sizes["board_max"]:
            if least.value and most.value and int(least.value) > int(most.value):
                doubt(least)
                doubt(most)
    largest = [int(fact.value) for fact in sizes["board_max"] if fact.value]
    for fact in facts:
        if fact.key != "quorum" or not fact.value:
            continue
        people = re.search(rf"\bquorum\b[^.;]*?\b(?:is|be|of)\s+(?:at least\s+)?{_PEOPLE}", fact.value, re.IGNORECASE)
        count = int(_count(people[1])) if people and _count(people[1]).isdigit() else 0
        if fact.label == _BODY_SAID["BOARD"]["quorum"] and count > (max(largest) if largest else MOST_ON_A_BOARD) or count > 9999:
            doubt(fact)


_A_DAY = re.compile(r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b|\b(?:19|20)\d\d\b")


def _ask_of_figures(facts):
    """A figure that no Board could have, or whose last digit may be a footnote's mark, is asked about (direction 274). In a PDF the
    small raised figure of "3²" is a figure like any other. A Word file says which are raised, and they are kept apart."""
    for fact in facts:
        if not fact.value or fact.key not in ("quorum", "majority", "casting_vote", *_BOARD_FACTS):
            continue
        if fact.key in ("majority", "casting_vote"):
            if _IS_RAISED.search(fact.quote):
                fact.value, fact.read_as, fact.why = "", fact.value, NOTE_MARK
            continue
        said = _A_DAY.sub(" ", fact.value if fact.key == "quorum" else fact.quote)
        figures = [int(one) for one in re.findall(r"(?<![\d.,])\d{2,4}(?![\d.,]*\d|\s?%|\s?per\s?cent|\s+(?:minutes|days|hours|weeks|months|years))", said)] if fact.key == "quorum" else [int(fact.value)]
        members = fact.label == _BODY_SAID["MEMBERS"]["quorum"]
        in_digits = fact.key == "quorum" or re.search(rf"\b{fact.value}\b", said)
        why = ""
        if not members and any(one > (30 if fact.key == "board_max" else 20) for one in figures) and in_digits:
            why = A_NOTES_MARK
        elif members and fact.page is not None and any(one > 30 and one % 10 for one in figures):
            why = "The last figure may be the mark of a footnote."
        elif _IS_RAISED.search(fact.quote):
            why = NOTE_MARK
        if why:
            fact.value, fact.read_as, fact.why = "", fact.value, why


# What INTEVIA counts by or fills a form with. Where one of these is not found, it is said and not passed over.
_USUAL = (("board_min", "", "Smallest Board"), ("board_max", "", "Largest Board"),
          ("quorum", "BOARD", _BODY_SAID["BOARD"]["quorum"]), ("majority", "BOARD", _BODY_SAID["BOARD"]["majority"]),
          ("quorum", "MEMBERS", _BODY_SAID["MEMBERS"]["quorum"]))


def _not_found(facts, clauses, template, homes):
    # Each usual thing that no clause gave: a place to enter it on the clause that usually holds it, where the document
    # has that clause; otherwise its name alone.
    placed, unplaced = [], []
    for key, body, label in _USUAL:
        if any(fact.key == key and (not body or fact.label in (label, _BODY_SAID[""].get(key))) for fact in facts):
            continue
        home = next(((index, clause) for index, clause in enumerate(clauses) if clause.kind and clause.kind in homes.get(key, ())
                     and (not body or whose(clause.heading, "") == body)), None)
        if home:
            placed.append(Fact(key, label, "", home[1].number, home[1].page, "", at=home[0]))
        elif body != "MEMBERS" or any(_OF_MEMBERS.search(clause.heading + " " + clause.words) for clause in clauses):
            unplaced.append(label)
    return placed, unplaced


def _under_titles(words, about):
    """The words of a clause in the stretches its own small titles make, each with whose rules stand in it: ``about`` for
    the first, and then the title, or nothing where the title does not say, so that it is asked (direction 252)."""
    held, loose = [[about, []]], False
    for line in words.split("\n"):
        new_line, marked = True, bool(_LIST_LINE.match(line))
        if loose and marked:
            # "(1) Annual general meeting." is over its own paragraph. Whether it is over "(2)" too is not certain.
            held.append(["", []])
            loose = False
        for sentence in re.split(r"(?<=\.)\s+", line):
            if _body_title(sentence) and (new_line or sentence.rstrip(".").isupper() or _MEETING_WORD.search(sentence)) and not (
                    _LIST_LINE.match(sentence) and not _MEETING_WORD.search(sentence)):
                says = _title_says(sentence)
                if says != whose(held[-1][0], "") or not says:
                    held.append([_LIST_LINE.sub("", sentence).rstrip(" .:") if says else "", []])
                    new_line, loose = True, marked
            held[-1][1].append(("\n" if new_line else " ") + sentence)
            new_line = False
    return [(title, "".join(parts).strip()) for title, parts in held if "".join(parts).strip()]


def _facts(title, before, clauses, template):
    homes = _kinds(clauses, template)
    patterns = _patterns(template)
    facts = []
    if title:
        facts.append(Fact("title", "Title", title, "", None, title))
    dated = _DATE.search(before)
    if dated:
        facts.append(Fact("date", "Date", dated[1], "", None, next(
            (line for line in before.split("\n") if dated[1] in line), dated[1])[:300]))
    for index, clause in enumerate(clauses[:3]):
        if clause.kind == "name" or (not clause.kind and clause is clauses[0]) or "name" in clause.heading.lower():
            named = _NAME.search(clause.heading + "\n" + clause.words)
            if named and re.search(r"[A-Za-z]{2}", named[1]):
                facts.append(Fact("charity_name", "The charity's name", named[1].strip(" .,"), clause.number,
                                  clause.page, named[0].strip()[:300], at=index))
                break
    who, kinds, leaners = _who(template), {clause.kind for clause in clauses if clause.kind}, {}
    for index, clause in enumerate(clauses):
        if clause.doubted:
            continue
        seen, here = set(), []

        def keep(key, label, value, sentence, clause=clause, index=index, here=here):
            quote = sentence.replace(_CUT, " ")[:600]
            here.append(Fact(key, label, value.replace(_CUT, " ").strip(), clause.number, clause.page, quote, at=index))
            if _CUT in value:
                here[-1].value, here[-1].read_as, here[-1].why = "", here[-1].value, MAY_GO_ON

        def sought(key, clause=clause):
            return _sought_here(key, clause, template, homes, kinds)

        # A rule is in the first 600 letters of its sentence, or it is not read. A file that never ends one costs no more.
        told = "\n".join(filter(None, (clause.heading if not clause.words.strip() or len(clause.heading.split()) > 8 else "", clause.words)))
        sentences = [sentence[:600] for sentence in _sentences(_numbers_joined(told))]
        wholes = []
        for sentence in (sentence[:600] for line in _whole_sentences(told) for sentence in line):
            if wholes and _GOES_ON.search(sentence) and re.search(rf"\b(?:is|be|becomes)\s+(?:at least\s+)?{_PEOPLE}", sentence, re.IGNORECASE):
                wholes[-1] += " " + sentence  # "If there are more than fifty members, this number is six."
            else:
                wholes.append(sentence)
        # A title inside the clause ends what its heading says of whose rules these are.
        stretches = _under_titles(told, clause.heading or clause.section)
        leaning, flat = _leaning(told), _flat_words(told)
        leaners[index] = {one for held in leaning.values() for one in held}
        if re.search(r"\[[^\[\]\n]{0,80}[\w).]\]", clause.heading + "\n" + clause.words):
            clause.unsure.append(BRACKETS)
        if sought("quorum"):
            committee = False
            for over, words in stretches:
                own = over == (clause.heading or clause.section)
                bodies, of_one = quorum_rules(words, clause.heading if own else over, clause.section if own else "")
                committee = committee or of_one
                for body, rule in bodies.items():
                    if sum(bool(quorum_sentences([part])) for part in _sentences(rule)) > 1 and SAID_TWICE not in clause.unsure:
                        clause.unsure.append(SAID_TWICE)
                    keep("quorum", _BODY_SAID[body]["quorum"], rule[:600], rule)
            if committee:
                clause.unsure.append(COMMITTEE_QUORUM)
        for sentence in wholes:
            for key, label, pattern in patterns[:3]:
                wanted = _BOARD_FACTS if key == "board_both" else (key,)
                if not all(sought(one) for one in wanted):
                    continue
                plain = _RAISED_MARK.sub("", sentence)  # "3 ²" is three, with the mark of a note. It is asked about below.
                for match in re.finditer(pattern, plain, re.IGNORECASE):
                    if not _BOARD_HEADING.search(clause.heading) and re.search(
                            r"appoint|co-opt|elect|retir|remov|quorum|present", sentence, re.IGNORECASE):
                        continue
                    numbers = [_count(group) for group in match.groups() if group]
                    sure = _whole_board(plain, match, template)
                    for one, name, number in zip(wanted, ("Smallest Board", "Largest Board") if len(wanted) == 2 else (label,), numbers):
                        if (one, number, sure) not in seen:
                            seen.add((one, number, sure))
                            more = _with_what_leans(sentence, "board", leaning, flat)
                            keep(one, name, number if sure else "", more)
                            if not sure:
                                here[-1].read_as, here[-1].why = number, SOME_TRUSTEES
                            if _CUT in plain[match.start():match.end() + 1]:
                                here[-1].value, here[-1].read_as, here[-1].why = "", number, MAY_GO_ON
                            elif sure and more != " ".join(sentence.split()):
                                here[-1].value, here[-1].read_as, here[-1].why = "", number, MORE_SAID
        for sentence in sentences:
            for key, label, pattern in patterns[3:]:
                if key in seen or not sought(key):
                    continue
                match = re.search(pattern, sentence, re.IGNORECASE)
                if not match:
                    continue
                # Notice of a meeting is told from notice of a resignation by the words around it.
                if key == "meeting_notice" and ("resign" in sentence.lower()
                                                or "meeting" not in (sentence + " " + clause.heading).lower()):
                    continue
                seen.add(key)
                keep(key, label, sentence if key in ("amendment", "officers") else match[0], sentence)
            choosing = _choosing(sentence, who)
            if choosing and sought(choosing[1]) and choosing[1] not in seen:
                value, key, yearly = choosing
                seen.add(key)
                keep(key, "Who fills a vacancy between yearly meetings" if key == "vacancy" else
                     "Who elects trustees at the yearly meeting" if yearly else "Who chooses trustees", value, sentence)
        if sought("majority"):
            for about, rule in ((over, rule) for over, words in stretches for rule in rules(words, "majority")):
                rule = rule[:600]
                value, body, one_matter = majority_in(rule), whose(about, rule), _one_matter(rule)
                if body and whose("", value) not in ("", body):
                    body = ""  # "A majority of the members", in a clause about the trustees: it is asked whose rule it is.
                leant = any(sort == "majority" and any(one in rule for one in held) for (sort, _), held in leaning.items())
                if value and (leant or _BUT.search(rule[rule.lower().find(value.lower()[-20:]):])):
                    value = rule  # "By a simple majority; but …" is shown and kept to its end.
                # One answer for each body, at a meeting and outside one.
                named = ("majority", body, one_matter, bool(_NO_MEETING.search(rule)), value.lower())
                if value and named not in seen:
                    seen.add(named)
                    keep("majority", ONE_MATTER[body] if one_matter else _BODY_SAID[body]["majority"], value, rule)
        if sought("casting_vote"):
            by_body = {}
            for over, words in stretches:
                for rule in casting_rules(words):
                    said = casting_vote(rule[:600])
                    if said:
                        by_body.setdefault(whose(over, rule), []).append((said, rule))
            for body, said in by_body.items():
                # Two rules for one body that do not say the same are one question, and neither is offered alone.
                answers = {answer for answer, _ in said}
                (value, why), rule = said[0][0], said[0][1]
                if len(answers) > 1:
                    (value, why), rule = ("", CASTING_UNSURE), " ".join(rule for _, rule in said)
                keep("casting_vote", _BODY_SAID[body]["casting_vote"], value, rule)
                here[-1].why = here[-1].why or why
        facts += here
    _next_clause_says_more(clauses, facts)
    _another_clause_says_more(clauses, facts, leaners)
    if not dated:
        for index, clause in enumerate(clauses):
            late = re.search(r"\b(?:adopted|dated|amended)\b[^.]{0,40}?" + _DATE.pattern, clause.words, re.IGNORECASE)
            if late:
                facts.insert(1 if title else 0, Fact("date", "Date", late[1], clause.number, clause.page, late[0], at=index))
                break
    _doubted(facts)
    placed, unplaced = _not_found(facts, clauses, template, homes)
    facts += placed
    _ask_what_is_not_known(before, clauses, facts)
    _ask_of_figures(facts)
    return facts, unplaced


ELSEWHERE = "Clause {number} seems to say more about this: “{said}”"
_NAMES_A_CLAUSE = re.compile(r"\b(?:clause|article|section|paragraph|rule)s?\s+(\d{1,3}[A-Z]?|[IVXLC]{1,7})\b", re.IGNORECASE)
_LIMITS = re.compile(r"\b(?:not\s+(?:apply|extend|hold)|(?:applies|apply|holds?)\s+only|only\s+appl(?:y|ies)|despite|notwithstanding|instead of|in place of|overrid\w+)\b", re.IGNORECASE)


_SERVES = re.compile(r"\b(?:suffices?|sufficient|enough|instead|reduced|lowered|increased|raised|halved|doubled)\b", re.IGNORECASE)
_A_FIRST_MEETING = re.compile(r"\b(?:first|next|second)\s+(?:\w+\s+){0,3}?meetings?\b", re.IGNORECASE)


def of_another_clause(fact):
    """Whether a rule is asked about because of what another clause says."""
    return fact.why == NEXT_CLAUSE or fact.why.startswith(ELSEWHERE.split("{")[0]) and " seems to say more about this" in fact.why


def _another_clause_says_more(clauses, facts, leant):
    """A count, a time or a limit that stands in a clause of its own: "3 The first year: three shall suffice". It names no
    rule in its own clause, so each rule it may bear on is asked about, and none is offered with yes (direction 266)."""
    rules = [fact for fact in facts if fact.at is not None and fact.value and fact.key in ("quorum", "majority", "casting_vote", *_BOARD_FACTS)]
    if not rules:
        return
    has = {}
    for fact in facts:
        if fact.at is not None and (fact.value or fact.read_as or fact.why):
            has.setdefault(fact.at, set()).add(fact.key)

    def ask(fact, clause, sentence):
        if fact.value:
            fact.value, fact.read_as = "", fact.value
            fact.why = ELSEWHERE.format(number=clause.number, said=sentence if len(sentence) <= 300 else sentence[:299] + "…")

    for index, clause in enumerate(clauses):
        if clause.doubted:
            continue
        told = "\n".join(filter(None, (clause.heading if not clause.words.strip() else "", clause.words)))
        if not (_ENOUGH.search(told) or _FOR_NOW.search(told) or _LIMITS.search(told) or _CASTING.search(told)):
            continue
        about = clause.heading or clause.section
        for sentence in (" ".join(one.replace(_CUT, " ").split()) for line in _whole_sentences(told) for one in line):
            if sentence in leant.get(index, ()):
                continue  # It leans on a rule of its own clause, and is kept with it.
            others = [fact for fact in rules if fact.at != index]
            named = {number.upper() for number in _NAMES_A_CLAUSE.findall(sentence)}
            bare = _NAMES_A_CLAUSE.sub("", sentence)  # The 29 of "under clause 29" counts nobody.
            counted = any(_count(match[0].strip("[]")) != "1" for match in _A_COUNT.finditer(bare))
            if named and _LIMITS.search(sentence):
                for fact in others:
                    if fact.clause.split()[-1].upper() in named:
                        ask(fact, clause, sentence)
            if _CASTING.search(sentence):
                said, body = casting_vote(sentence), whose(about, sentence)
                for fact in others:
                    theirs = WHOSE.get(fact.label, "")
                    if fact.key == "casting_vote" and said and said[0] != fact.value and (body == theirs or not body and "casting_vote" not in has.get(index, ())):
                        ask(fact, clause, sentence)
                continue
            sets = bool(quorum_sentences([sentence])) and "quorum" not in has.get(index, ()) and not _A_COMMITTEE.search(about + " " + sentence)
            if not counted or not sets and (_ASKS_FOR.search(bare) or _part_kind(bare) or not (
                    _SERVES.search(bare) or _FOR_NOW.search(bare) and (_leans(bare, False) or _sets_board(bare)))):
                continue
            # "Until the first annual general meeting" says when, and speaks of no quorum.
            place = _A_FIRST_MEETING.sub("", about + " " + bare)
            meeting = re.search(r"\bpresent\b|\battend|\bmeet(?:ings?)?\b|\bquorum|\bact\b", place, re.IGNORECASE)
            keys = ("quorum",) if sets else _BOARD_FACTS if _sets_board(bare) else ("quorum",) if meeting else ("quorum", "board_min")
            body = whose(about, _A_FIRST_MEETING.sub("", bare))
            for fact in others:
                if fact.key in keys and (not body or WHOSE.get(fact.label, "BOARD") in ("", body)) and not (has.get(index, set()) & {fact.key}):
                    ask(fact, clause, sentence)


# "Yes" is offered only where INTEVIA knows what every other sentence of the clause is about, and no other clause speaks of the
# same matter (direction 274). A sentence is known by two things together: the matter it is on, and that it holds no word beside
# that matter's own. So a word that INTEVIA has never met makes it ask, and no list of the words that limit a rule is needed.
BESIDE = "INTEVIA does not know whether these words change it: “{said}”"
BEFORE_ALL = "The words before the first clause seem to say more about this: “{said}”"
NOTE_MARK = "A small raised figure stands beside this rule. It may belong to a note that changes it."
A_NOTES_MARK = "No Board is so large, or the last figure may be the mark of a footnote."
_RAISED = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_IS_RAISED = re.compile("[⁰¹²³⁴⁵⁶⁷⁸⁹]")
_RAISED_MARK = re.compile(" ?[⁰¹²³⁴⁵⁶⁷⁸⁹]+")
_ANY = set("""the a an of to for in on at by with and or from into upon as is are be been being was were shall must will may can should has have having
    he she they their them his her its it this that these those any each such who whom which whose there other own
    charity charitys trust society club association organisation cio trustee trustees director directors board boards committee member members membership
    person persons people meeting meetings general annual special agm his hers serving time times ref""".split())
_MATTERS = tuple((re.compile(about), set(own.split())) for about, own in (
    # Calling a meeting, and asking for one.
    (r"\b(?:call|calls|called|calling|convene|convened|summon|summoned)\b.*\bmeetings?\b|\bmeetings?\b.*\b(?:called|convened|summoned)\b",
     "call calls called calling convene convened summon summoned secretary chair chairman chairperson extraordinary if asked writing written request within period anyone either also not more than after last least two or when"),
    # When and where meetings are held.
    (r"\b(?:hold|held|meets?|take place)\b|\bthere (?:must|shall|will) be (?:an|one) annual general meeting\b", "one hold held meet meets place take places year yearly annually month monthly quarterly week weekly often period once twice regularly least "
     "not more less than after before last previous first within start end financial necessary needed as decide business open every within january february march april may june july august september october november december"),
    (r"\bnotice\b", "notice give given giving gives clear period before least not less fewer than send sent post posted email e-mail mail written writing state stating states specify date place "
     "business agenda particulars nature entitled attend receive every secretary all shorter hand delivered address dealt discussed transacted proposed resolution"),
    # Who opens and leads a meeting.
    (r"\b(?:elect|elects|choose|chooses|appoint|appoints|elected|chosen|appointed)\b.*\b(?:chair|chairs|chairman|chairperson|preside)\b|\b(?:chair|chairman|chairperson)\b.*\b(?:presides?|opens?|chairs)\b",
     "elect elects choose chooses appoint appoints elected chosen appointed chair chairs chairman chairperson preside presides opens open one number present absent unwilling unable if not vice deputy "
     "secretary treasurer year yearly act among themselves amongst period every when all"),
    (r"\b(?:telephone|phone|electronic|electronically|video|online|internet|remotely|televisual)\b",
     "telephone phone electronic electronically video online internet remote remotely televisual conference means suitable agreed agree participate participating participant participants take part taking "
     "communicate communicating hear see speak simultaneously all one another each through link comply rules including minutes chairing held hold"),
    (r"\b(?:show of hands|poll|ballot)\b", "vote votes voting show hands poll ballot secret taken demanded unless before result declared demand voted resolution put decided conducted chair manner decides"),
    # What happens where too few come.
    (r"\bno (?:decision|business)\b.*\bunless\b.*\bquorum\b.*\bpresent\b", "no decision decisions business made taken transacted done unless quorum present when begins starts commences matter voted"),
    (r"\bquorum\b.*\b(?:not|no longer|ceases|lost)\b|\bno quorum\b", "if quorum not no longer present within period start starting specified given adjourn adjourned closed dissolved same next date place "
     "week half hour reconvened resumed again when during ceases lost chair decide held constitute then"),
    (r"\bquorum\b.*\bpresent\b.*\b(?:those|members|trustees|people|number)\b.*\b(?:quorum|constitute)\b", "if quorum not present within period start starting specified adjourned second constitute then number"),
    (r"\b(?:falls?|fall|below|less|vacanc|remaining|continuing)\b.*\bact\b|\bact\b.*\b(?:vacancy|vacancies)\b",
     "if number falls fall below less than minimum required fixed quorum remaining continuing act only call appoint new fill filling vacancy vacancies despite notwithstanding any purpose purposes but"),
    (r"\bif enough\b.*\bremain\b", "if enough remain form quorum cease ceases hold office writing notify notifies only when resign resigns resigning notice written leave leaves but after"),
    # Who is chosen, for how long, and who may be.
    (r"\b(?:not|no)\b.*\bappoint\w*\b.*\b(?:exceed|exceeded|above|more than)\b", "not no appoint appointed new if would number exceed exceeded above maximum more than result"),
    (r"\b(?:serves?|retires?|retiring|re-?appoint\w*|re-?elect\w*|holds? office|term|terms|rotation|vacancy|vacancies|resigns?)\b",
     "retire retires retiring maximum eligible reappointment reappointed re-appointed re-elected reelected reelection re-election again hold holds office term terms period rotation vacancy vacancies "
     "elect elected elects appoint appointed appoints new fill filled filling serve serves served resign resigns resigning notice writing written every year yearly annually first next last end until conclusion decision decide if not than more consecutive since longest third ordinary resolution after"),
    (r"^(?:the )?(?:charity )?(?:trustees|directors|committee|board)(?: members)? (?:is|are|shall be|must be|will be)(?: all)? (?:elected|appointed|chosen)\b|\b(?:members|trustees)\b(?: \w+){0,2} (?:elect|appoint|choose)s?\b",
     "elect elects elected appoint appoints appointed choose chooses chosen every year yearly annually all new decision"),
    (r"\b(?:age|aged|under|disqualified|individual|natural person|eligible)\b", "age aged under over years period no nobody one if disqualified individual natural eligible not law acting act appointed elected would"),
    (r"\b(?:manage|manages|managed|run|runs|responsible|exercise|exercises|powers?|duty|duties|affairs)\b", "manage manages managed run runs responsible exercise exercises power powers duty duties affairs all "
     "purpose purposes control administration business carry out law under good faith work objects further care skill reasonable"),
    (r"\b(?:minutes|minute book|records?|accounts|register)\b", "minutes minute book keep keeps kept record records accounts register proceedings decisions resolutions names name present appointments officers secretary treasurer all "
     "made where appropriate reasons sign signed chair next true year prepare prepares every not published"),
    (r"\b(?:expenses|paid|payment|benefit|remuneration|salary)\b", "expenses paid pay payment benefit remuneration salary no not reasonable proper incurred repaid out receive employed acting when out-of-pocket"),
    (r"\b(?:conflicts?|conflicted|interest|interests)\b", "conflict conflicts conflicted interest interests declare nature extent withdraw absent himself herself themselves discussion discussions not counted quorum "
     "vote decision matter where if say personal financial direct indirect any with between duty loyalty say so part take"),
    (r"\b(?:resolution|decision)s?\b.*\b(?:in writing|written|electronic form)\b", "resolution resolutions decision decisions writing written electronic form signed agreed all either good valid passed taken made one several copies same more documents entitled receive notice vote if had duly held consist"),
))
_WHOLE_MATTERS = re.compile(r"(?:each|every)(?: charity)? (?:member|trustee|person)(?: (?:who is )?present)?(?: at (?:a|the|any)(?: general| annual general)? meeting)? (?:has|have|shall have|will have|must have|is entitled to|may cast) (?:only )?one vote(?: only)?(?: each)?"
                            r"(?: on (?:each|any|every) (?:question|matter|resolution|issue|motion))?(?: at (?:a|the|any|every)(?: general)? meetings?)?"
                            r"|(?:one[- ]third|two[- ]thirds|one[- ]half|half) of the(?: charity)? trustees(?: must| shall| will)? retire(?: from office)?(?: (?:at|by rotation at) (?:each|every|the) (?:annual general meeting|agm))?(?: each year| every year)?"
                            # What the members agree to about notice, and what a committee of the Board does, are no rule on a vote of either body.
                            r"|(?:a|any|the) general meeting may be (?:called|held) (?:by|at|on|with) shorter notice if (?:(?:a majority|all|asked|\d+%?)(?: per cent)?(?: of)?(?: the)?(?: members)? agree|it is (?:so )?agreed by (?:a majority|all) of the members)"
                            r"|the quorum (?:for|of|at) (?:any|each|every|a [a-z]+) committee(?: meeting)?(?: of the(?: charity)? trustees)? is (?:[a-z]+|\d+)(?: of its)?(?: trustees| members)?"
                            r"|(?:any|each|every) committee must (?:have|include|consist of) at least (?:[a-z]+|\d+)(?: charity)? (?:trustees|members)(?: among its members)?")
_TITLES = _ANY | set("quorum voting votes vote notice decisions decision chair chairing minutes procedure proceedings number appointment election officers records elections calling retirement casting majority signed signature signatures date dated name names witness".split())
# What the words of a rule's own sentence may be, beside the part that INTEVIA offers.
_OF_A_RULE = {"majority": _ANY | set("decision decisions decide decided decides matter matters question questions issue issues arising resolution resolutions motion motions vote votes voting voted cast pass passed carried "
                                      "take taken made make need needs every all simple majority present entitled eligible proxy put".split()),
              "board": _ANY | set("number numbers minimum maximum least most fewer less more not no nor than smallest largest total at up between number consist consists comprise comprises number least but".split())}
_A_PERIOD = re.compile(rf"\b(?:\d{{1,3}}|{{word}})(?:\s*\(\w+\))?\s+(?:(?:clear|calendar|working|consecutive)\s+)?(?:days?|weeks?|months?|years?|minutes?|hours?|terms?)\b(?:[’'](?=\s))?".replace("{word}", WORD_NUMBER), re.IGNORECASE)
_HOW_OFTEN = re.compile(rf"\b(?:\d{{1,2}}|{{word}})\s+(?:times|meetings)\s+(?:a|in each|in every|in any|each|every|per)\s+(?:calendar\s+)?year\b".replace("{word}", WORD_NUMBER), re.IGNORECASE)
_AN_AGE = re.compile(r"\b(?:the age of|aged|under|over)\s+(?:\d{1,2}|sixteen|eighteen)\b(?:\s+years)?", re.IGNORECASE)
_ASKED = re.compile(rf"\b(?:if|when|at the (?:written )?request of|on the (?:written )?request of)\s+(?:at least\s+|not (?:less|fewer) than\s+)?(?:\d{{1,3}}\s?(?:%|per\s?cent)|one[- ](?:third|tenth|half|quarter|fifth)|\d{{1,3}}|{{word}})\s+(?:of\s+(?:the\s+)?)?"
                    r"(?:or more\s+)?(?:charity\s+)?(?:members|trustees)(?:\s+(?:ask|asks|request|requests|require|requires|demand|demands)(?:\s+(?:it|one|this|for (?:it|one|a meeting)))?)?".replace("{word}", WORD_NUMBER), re.IGNORECASE)
_A_REFERENCE = re.compile(r"\b(?:sub-?)?(?:clause|article|paragraph|section|rule)s?\s+(?:\(\w{1,4}\)|\d{1,3}[A-Z]?(?:\.\d{1,3})*)(?:\s?\(\w{1,4}\))*", re.IGNORECASE)


def _bare_words(sentence):
    """A sentence as its own words, with each period, age and reference to a clause as one word, and no mark of a list."""
    said = _LIST_LINE.sub("", sentence.replace(_CUT, " ").strip())
    for shape, word in ((_ASKED, " if asked "), (_HOW_OFTEN, " often "), (_AN_AGE, " under "), (_A_PERIOD, " period "), (_A_REFERENCE, " ref ")):
        said = shape.sub(word, said)
    return " ".join(re.findall(r"[a-z0-9£%⁰¹²³⁴-⁹]+(?:-[a-z0-9]+)*", re.sub(r"['’](?:s\b)?", "", said.lower())))


def _understood(sentence):
    """Whether INTEVIA knows what a sentence is about, to its last word, and that it changes no rule on a vote or the Board."""
    said = _bare_words(sentence)
    words = set(said.split())
    if not words or words <= _TITLES and len(said.split()) <= 6 and not _VERB.search(said):
        return True
    return bool(_WHOLE_MATTERS.fullmatch(said)) or any(about.search(said) and not words - _ANY - own for about, own in _MATTERS)


_SIZE_WORDS = re.compile(r"\b(?:trustees?|directors?|(?:board|committee|council) members?|members? of the (?:board|committee|council))\b", re.IGNORECASE)
_A_CHANGE = re.compile(r"\b(?:amend(?:ed|ment)?|replac\w*|substitut\w*|delet\w*|insert\w*|now|instead|read|means?|rais(?:e|ed)|reduced|changed)\b", re.IGNORECASE)
_ON_THE_MATTER = {
    "board": re.compile(r"\b(?:co-?opt\w*|additional|further|extra|more|in addition|ex[- ]officio|by right|by virtue|over and above|number|minimum|maximum|at least|at most|up to)\b", re.IGNORECASE),
    "quorum": re.compile(r"\bquor(?:um|ate)\b", re.IGNORECASE),
    "majority": re.compile(r"\bmajorit|\bunanim|\b(?:two|three)[- ](?:thirds|quarters|fifths)\b|\d\s?%|\bper\s?cent\b|\bveto|\b(?:all|every|each)\b[^.;]{0,40}\b(?:trustees?|directors?|members?)\b[^.;]{0,30}\bagree"
                           r"|\bagreed? by (?:all|every)\b|\babst[ae]", re.IGNORECASE),
    "casting_vote": re.compile(r"\bcasting\b|\bsecond vote\b|\bno vote\b|\bvote other than\b|\bequality of votes\b|\b(?:votes?|voting)\b[^.;]{0,30}\b(?:equal|tied)|\bequal\b[^.;]{0,20}\bvotes?\b|\btie\b|\bby lot\b", re.IGNORECASE)}
_COMES = re.compile(r"\b(?:present|attend\w*|take part|make it|make a decision|decide|act)\b", re.IGNORECASE)
_USUAL_MATTER = re.compile(r"\b(?:amend\w*|alter\w*|chang\w*|dissol\w*|wind\w*|clos\w*|remov\w*|expel\w*|expuls\w*|terminat\w*|merg\w*|amalgam\w*)\b", re.IGNORECASE)


def _matters_of(sentence, clause_said):
    """Which rules a sentence may bear on, wherever it stands: "board", "quorum", "majority", "casting_vote"."""
    if _understood(sentence):
        return set()
    bare = _NAMES_A_CLAUSE.sub("", _A_PERIOD.sub("", sentence))
    counted = bool(_A_COUNT.search(bare) or re.search(rf"\b{_SAID_AS_NUMBER}\b|\d", bare, re.IGNORECASE))
    on = {key for key, shape in _ON_THE_MATTER.items() if shape.search(bare)}
    if "board" in on and not (_SIZE_WORDS.search(bare) or _BOARD_HEADING.search(clause_said) and counted):
        on.discard("board")
    if _part_kind(sentence) == "quorum" or counted and _COMES.search(bare) and re.search(r"\b(?:trustees?|directors?|members?|people|persons?|chair\w*)\b", bare, re.IGNORECASE):
        on.add("quorum")
    if (_part_kind(sentence) == "majority" or "majority" in on) and not _ON_THE_MATTER["quorum"].search(bare):
        on.discard("quorum")  # "Two thirds of the members present" carries a vote.
    if "board" in on and "quorum" in on and (re.search(r"\bpresent\b|\battend", bare, re.IGNORECASE) or _NONE_UNLESS.search(bare)):
        on.discard("board")
    if "board" in on and on & {"quorum", "majority", "casting_vote"} and not _sets_board(sentence):
        on.discard("board")
    return on


def _ask_what_is_not_known(before, clauses, facts):
    """Take "yes" from every rule on the Board's size or on a vote beside which, or in another clause, stands a sentence that
    INTEVIA does not know to be about something else. The sentence is shown, and the person is asked (direction 274)."""
    kind = {"board_min": "board", "board_max": "board", "quorum": "quorum", "majority": "majority", "casting_vote": "casting_vote"}
    rules = [fact for fact in facts if fact.at is not None and fact.key in kind]
    here, held = {}, {}
    for fact in rules:
        here.setdefault(fact.at, []).append(fact)
        held.setdefault((fact.key, fact.label), set()).add(" ".join((fact.value or fact.read_as).split()))
    if not rules:
        return
    @functools.lru_cache(maxsize=None)
    def flat(words):
        return " ".join(_LIST_LINE.sub("", words.replace(_CUT, " ")).split())

    # A long document compares each rule with each sentence. Each sentence is looked at once.
    counts, of_one, usual = (functools.lru_cache(maxsize=None)(look) for look in (_counts, _A_COMMITTEE.search, _USUAL_MATTER.search))
    elsewhere = []  # (clause, or None for what stands before them all, its number, sentence, the matters, whose, numbers of clauses it names)
    told = [(None, "", "", line) for line in before.split("\n") if line.strip()] + [
        (index, clause.number, clause.heading or clause.section, clause.words) for index, clause in enumerate(clauses) if clause.doubted != CONTENTS]
    for index, number, about, words in told:
        quotes = [flat(fact.quote) for fact in here.get(index, ()) if fact.quote]
        unknown, titled = [], ""
        for sentence in (one.replace(_CUT, " ").strip() for line in _whole_sentences(words) for one in line):
            said, first = flat(sentence), not titled and not about
            titled = titled or said
            if first and len(said.split()) <= 6 and not _VERB.search(said) and not re.search(rf"\d|\b{_SAID_AS_NUMBER}\b", said, re.IGNORECASE):
                continue  # "Closing the club." is the title of a clause that has its heading in its words.
            if not said or _understood(sentence):
                continue
            if index is not None and not any(said in quote or quote and quote in said for quote in quotes):
                unknown.append(said)
            if index is None and not (_VERB.search(said) or _A_CHANGE.search(said)):
                continue  # A title, a date or a row of a contents list.
            named = {one.split()[-1].upper() for one in _NAMES_A_CLAUSE.findall(sentence)}
            on = _matters_of(sentence, about)
            changes = bool(named) and bool(_A_CHANGE.search(sentence) or _LIMITS.search(sentence))
            if on or changes:
                elsewhere.append((index, number, about or titled, said, on, whose(about, sentence), named if changes else set()))
        for fact in here.get(index, ()):
            if not fact.value:
                continue
            # A quorum is offered in the clause's own words, with every sentence that leans on it: "yes" is to all of them, and Step 3
            # follows none that it cannot hold whole. A number or a share is offered alone, so the words around it are looked at here.
            own = [] if fact.key in ("quorum", "casting_vote") else [
                one for one in _sentences(_RAISED_MARK.sub("", fact.quote.replace(_CUT, " "))) if set(re.sub(
                    rf"\b(?:\d+|{WORD_NUMBER}|two-thirds|three-quarters)\b|%", " ", _bare_words(one).replace(_bare_words(fact.value) if fact.key == "majority" else "\0", " ")).split()) - _OF_A_RULE[kind[fact.key]]]
            own = [one for one in own if flat(one) not in flat(fact.value)]  # Its own words are all shown.
            if own and fact.key == "majority" and _one_matter(fact.quote):
                own = []  # It is shown as the rule for that one matter, and followed for nothing.
            beside = unknown + own
            if beside:
                fact.value, fact.read_as = "", fact.value
                fact.why = " ".join(filter(None, (fact.why, BESIDE.format(said=_cut_short(" … ".join(beside[:3]))))))
    for fact in rules:
        body, more = WHOSE.get(fact.label, "BOARD"), []
        if fact.label in ONE_MATTER.values():
            continue
        for index, number, about, said, on, theirs, named in elsewhere:
            if index == fact.at or not named and kind[fact.key] not in on or said in fact.why:
                continue
            if fact.clause.split()[-1:] and fact.clause.split()[-1].upper() in named:
                more.append((number, said))
                continue
            if fact.key == "quorum" and {counts(fact.quote), counts(said)} == {"trustees", "members"}:
                continue  # Twenty members, and four trustees: two bodies.
            if kind[fact.key] not in on or theirs and body and theirs != body or fact.key == "quorum" and of_one(about + " " + said):
                continue
            if kind[fact.key] == "board" and [one.key for one in here.get(index, ()) if said in flat(one.quote)] == [{"board_min": "board_max", "board_max": "board_min"}[fact.key]]:
                continue  # Another clause sets the other end of the Board's size.
            others = [one for one in here.get(index, ()) if one.key == fact.key and (one.value or one.read_as) and said in flat(one.quote)]
            if fact.key == "majority" and (usual(about + " " + said) or others and all(one.label in ONE_MATTER.values() for one in others)):
                continue  # Changing the constitution and closing the charity have a majority of their own everywhere.
            if others and all(" ".join((one.value or one.read_as).split()) == " ".join((fact.value or fact.read_as).split()) for one in others):
                continue  # The same rule, said again.
            more.append((number, said))
        if more:
            if fact.value:
                fact.value, fact.read_as = "", fact.value
            told_ = [ELSEWHERE.format(number=number, said=_cut_short(said)) if number else BEFORE_ALL.format(said=_cut_short(said)) for number, said in more[:3]]
            if len(more) > 3:
                told_.append(f"So may {len(more) - 3} more: {_listed(list(dict.fromkeys('clause ' + number for number, _ in more[3:9] if number)) or ['the first lines'])}.")
            fact.why = " ".join(filter(None, (fact.why, *told_)))


def _counts(sentence):
    """Whether a quorum counts trustees or members, where its sentence names one of them alone."""
    trustees, members = (bool(re.search(rf"\b{who}\b", sentence, re.IGNORECASE)) for who in (r"(?:trustees|directors)", r"members"))
    return "trustees" if trustees and not members else "members" if members and not trustees else ""


def _cut_short(said):
    return said if len(said) <= 300 else said[:299] + "…"


def about_elsewhere(why):
    """The part of a question that rests on what another clause says, or nothing."""
    found = re.search(r"(?:\bClause \S+ seems to say more about this|\bThe words before the first clause seem)", why)
    return why[found.start():] if found else ""


def _next_clause_says_more(clauses, facts):
    """Where clauses have no headings, "6. In the first year two shall suffice" may lean on clause 5. It is asked about."""
    for index, clause in enumerate(clauses[1:], 1):
        if clause.doubted or clause.heading:
            continue
        told = [sentence for line in _whole_sentences(clause.words) for sentence in line]
        if not told or any(_part_kind(one) or _sets_board(one) for one in told[:1]) or not _leans(told[0], True):
            continue
        held = [fact for fact in facts if fact.at == index - 1 and fact.value and fact.key in ("quorum", "majority", *_BOARD_FACTS)]
        for fact in held:
            fact.value, fact.read_as, fact.why = "", fact.value, NEXT_CLAUSE


@dataclass
class Office:
    # One office of the Board as the constitution's own words give it. Every part is a suggestion with its source:
    # chosen_by is "BOARD", "MEMBERS" or empty where the words do not say, and whatever is empty is asked.
    code: str
    label: str
    clause: str
    part: str
    page: int | None
    quote: str
    chosen_by: str = ""
    chosen_from: str = ""
    term_months: int | None = None
    term_words: str = ""
    term_from: str = ""
    unsure: list = field(default_factory=list)


@dataclass
class Offices:
    found: list
    # An office the words speak of, where no clause creates it or says who chooses it: (label, clause).
    mentioned: list
    cannot: list


_OFFICE_NAMES = (
    ("VICE_CHAIR", "Vice Chair", r"(?:vice|deputy)[- ]?chair(?:man|woman|person)?"),
    ("CHAIR", "Chair", r"(?<!vice[- ])(?<!deputy[- ])(?<!vice)chair(?:man|woman|person)?(?!ing\b|ed\b|s\b)"),
    ("TREASURER", "Treasurer", r"(?:honorary\s+)?treasurer"),
    ("SECRETARY", "Secretary", r"(?:honorary\s+)?secretary(?!\s+of\s+state)"),
)
_OFFICERS = r"\b(?:honorary\s+)?officers?\b"
# The person who chairs one meeting is not an office of the Board.
_ONE_MEETING = re.compile(r"\bchair(?:man|person)?\s+(?:of|to preside at|for)\s+(?:the|that|a|any)\s+(?:general\s+)?meeting"
                          r"|\bpreside as chair|\bto chair that meeting", re.IGNORECASE)
_CHOOSE = r"(?:elect|appoint|choose|select|nominate)"
_MEMBERS = (r"(?:(?<!board )(?<!committee )\bmembers\b(?!\s+of\s+the\s+(?:board|committee|trustees))"
            r"|\bgeneral meeting\b|\bAGM\b)")
_LIST_OPENS = re.compile(r"(?:following|these)\s+(?:honorary\s+)?officers\b|\bofficers\s+(?:shall|will|must)?\s*(?:be|are|comprise)\b"
                         r"|\b(?:shall|will|must)\s+(?:have|be)\s+(?:a|an)\b|\bthere\s+(?:shall|will|must)\s+be\b", re.IGNORECASE)
_LIST_ROW = re.compile(r"^\(?(?:[a-z]|[ivx]{1,4}|\d{1,2})[).]\s", re.IGNORECASE)
_OFFICE_TERM = re.compile(r"\bfor\s+(?:a\s+)?(?:term|period)?\s*(?:of\s+)?(?:up to\s+|not more than\s+)?" + _N + r"\s+(year|month)s?",
                          re.IGNORECASE)
_UNTIL_MEETING = re.compile(r"\buntil\s+the\s+(?:conclusion\s+of\s+the\s+|end\s+of\s+the\s+)?(?:next|following)\s+"
                            r"(?:annual\s+general\s+meeting|AGM|annual\s+meeting)", re.IGNORECASE)
_PART = re.compile(r"^(\d{1,3}\.\d{1,3}(?:\.\d{1,3})?)\b|^\((\w{1,4})\)")


def _named_offices(sentence):
    return [(code, label) for code, label, pattern in _OFFICE_NAMES
            if re.search(r"\b" + pattern + r"\b", sentence, re.IGNORECASE)
            or (code == "CHAIR" and re.search(r"\bto chair\b", sentence, re.IGNORECASE))]


def _chooser(sentence, who):
    # Who the sentence says does the choosing: the trustees, the members, both (which is asked), or nobody.
    board = bool(re.search(rf"{who}[^.]{{0,90}}\b{_CHOOSE}\b|\b{_CHOOSE}ed\b[^.]{{0,60}}\bby\b[^.]{{0,40}}{who}"
                           rf"|\b(?:from|of|among|amongst)\s+(?:among\s+)?(?:their|its)\s+(?:own\s+)?(?:number|members)\b"
                           rf"|\b(?:board|committee)\b[^.]{{0,60}}\b{_CHOOSE}\b", sentence, re.IGNORECASE))
    members = bool(re.search(rf"{_MEMBERS}[^.]{{0,90}}\b{_CHOOSE}\b|\b{_CHOOSE}(?:ed)?\b[^.]{{0,60}}\b(?:by|at)\b[^.]{{0,40}}{_MEMBERS}",
                             sentence, re.IGNORECASE))
    if board and members:
        # "The trustees elected by the members shall appoint a Chair": the nearer chooser is the trustees.
        own = re.search(r"\b(?:from|of|among|amongst)\s+(?:among\s+)?(?:their|its)\s+(?:own\s+)?(?:number|members)\b",
                        sentence, re.IGNORECASE)
        return "BOARD" if own else "BOTH"
    return "BOARD" if board else "MEMBERS" if members else ""


def _term_of(sentence):
    length = _OFFICE_TERM.search(sentence)
    if length:
        count = _count(length[1])
        if count.isdigit():
            return int(count) * (12 if length[2].lower() == "year" else 1), length[0].strip()
    until = _UNTIL_MEETING.search(sentence)
    return (None, until[0].strip()) if until else (None, "")


def _part_of(clause, paragraph):
    # "14.2" as printed, or "19(2)" where the part is marked in brackets. The clause's own number where neither.
    marked = _PART.match(paragraph)
    if not marked:
        return clause.number
    return marked[1] if marked[1] else f"{clause.number}({marked[2]})"


def offices(clauses, template=None):
    # What the clauses say of the Board's offices: which, where, chosen by whom, for how long. Nothing is assumed:
    # a chooser the words do not give stays empty, and two clauses that disagree are both named in "unsure".
    homes = set()
    for usual in (template or {}).get("clauses", ()):
        if "officers" in usual.get("tells", ()):
            homes.add(usual["key"])
    who = r"(?:(?!of\b|the\b)[a-z-]+\s+){0,2}" + _who(template)
    said, general, mentioned = {}, [], {}
    for clause in clauses:
        about_board = (getattr(clause, "kind", "") in homes) or bool(
            re.search(r"officer|trustee|director|committee|board|governor", clause.heading, re.IGNORECASE)
            and not re.search(r"general meeting|members[’']? (?:meeting|decision)", clause.heading, re.IGNORECASE))
        listing = None
        for paragraph in clause.words.split("\n"):
            part = _part_of(clause, paragraph)
            for sentence in _sentences(paragraph):
                sentence = sentence[:600]
                named = _named_offices(sentence)
                row = bool(listing) and bool(_LIST_ROW.match(sentence)) and len(sentence) < 80
                if not row and not (listing and not named and _LIST_ROW.match(sentence)):
                    listing = None
                if not named and not re.search(_OFFICERS, sentence, re.IGNORECASE):
                    continue
                by = _chooser(sentence, who)
                months, term = _term_of(sentence)
                if not named:
                    # "The officers are elected by ..." speaks of every office the document lists.
                    if by or term:
                        general.append((clause, part, sentence, by, months, term, about_board))
                    if _LIST_OPENS.search(sentence) and sentence.rstrip().endswith(":"):
                        listing = (clause, part, sentence)
                    continue
                if _ONE_MEETING.search(sentence) and not about_board:
                    continue
                creates = row or bool(by) or bool(_LIST_OPENS.search(sentence))
                if _LIST_OPENS.search(sentence) and sentence.rstrip().endswith(":"):
                    listing = (clause, part, sentence)
                for code, label in named:
                    if not creates:
                        mentioned.setdefault(code, (label, part))
                        continue
                    said.setdefault(code, []).append(
                        (clause, listing[1] if row and listing else part, sentence, by, months, term, about_board, label))
    found = []
    for code, _, _ in (("CHAIR", 0, 0), ("VICE_CHAIR", 0, 0), ("TREASURER", 0, 0), ("SECRETARY", 0, 0)):
        rows = said.get(code)
        if not rows:
            continue
        # The clause about the Board itself is believed before a clause about members' meetings.
        rows.sort(key=lambda row: (not row[6], not row[3]))
        clause, part, sentence, by, months, term, _, label = rows[0]
        office = Office(code, label, clause.number, part, clause.page, sentence)
        choosers = {(row[3], row[1]) for row in rows if row[3] and row[6] == rows[0][6]}
        general_here = [row for row in general if row[3]]
        if by in ("BOARD", "MEMBERS") and len({chooser for chooser, _ in choosers}) == 1:
            office.chosen_by, office.chosen_from = by, part
        elif len({chooser for chooser, _ in choosers}) > 1 or by == "BOTH":
            office.unsure.append("Your constitution seems to say this in more than one way: "
                                 + ", ".join(sorted("clause " + where for _, where in choosers)) + ".")
        elif len({row[3] for row in general_here}) == 1 and general_here[0][3] != "BOTH":
            office.chosen_by, office.chosen_from = general_here[0][3], general_here[0][1]
        else:
            office.unsure.append("INTEVIA found no words that say who chooses the " + label + ".")
        with_term = next((row for row in rows if row[4] or row[5]), None) or next(
            (row for row in general if row[4] or row[5]), None)
        if with_term:
            office.term_months, office.term_words, office.term_from = with_term[4], with_term[5], with_term[1]
            if with_term[4] is None:
                office.unsure.append(f"Clause {with_term[1]} ends the term at a meeting, not after a length of time. "
                                     "INTEVIA holds a term as a length.")
        found.append(office)
    cannot = ["INTEVIA looks for a Chair, a Vice Chair, a Treasurer and a Secretary. An office by another name is added by hand."]
    if general and not found:
        cannot.append(f"Clause {general[0][1]} speaks of officers and names none.")
    return Offices(found, [(label, where) for code, (label, where) in mentioned.items() if code not in said], cannot)


_LAW_NAME = re.compile(r"\b(?:constitution|rules|articles|by-?laws|governing document|memorandum|trust deed)\b", re.IGNORECASE)
_NOT_TITLE = re.compile(r"^\(|\bproposed\b|\bdraft\b|\bmarked\b|\bredline|\bdate of\b|\bmodel constitution\b|^(?:table of )?contents\b|^index$",
                        re.IGNORECASE)


def _title(before):
    # The line that names the document, before the first clause: a note above it, or an address, is not the title. A
    # title often runs over two or three lines. It ends at a date, a contents list or a long line.
    if not before:
        return ""
    start = next((at for at, line in enumerate(before) if _LAW_NAME.search(line) and not _NOT_TITLE.search(line)
                  and not line.endswith(".") and len(line) <= 200), None)
    if start is None:
        start = next((at for at, line in enumerate(before) if not _NOT_TITLE.search(line)), 0)
    title = before[start]
    for line in before[start + 1:start + 3]:
        runs_on = title.split()[-1].lower() in _JOINERS or line[:1].islower()
        if (_DATE.search(line) or _NOT_TITLE.search(line) or _plain(line) in ("contents", "index") or line.startswith("(")
                or len((title + " " + line)) > 200 or not (runs_on or len(line.split()) <= 4)):
            break
        title += " " + line
    while title.split()[-1].lower() in _JOINERS and len(title.split()) > 1:
        title = title.rsplit(None, 1)[0]  # "A" begins the next line, "A charitable organisation", which is not the title.
    return title


WORD_NUMBERS = "Word makes the clause numbers in this file itself. They are not in the text, so INTEVIA found no clauses."
WORD_NUMBERS_HELP = "Open the file in Word and save it as a PDF. Then start again with the PDF: its numbers are in the text."


def read(data, template=None):
    # Return a Reading, or raise Refused with one plain sentence. Every found fact is a suggestion with its source.
    if not isinstance(data, (bytes, bytearray)):
        raise Refused("NOT_A_DOCUMENT")
    if len(data) > MAX_BYTES:
        raise Refused("TOO_LARGE")
    deadline = time.monotonic() + MAX_SECONDS
    could_not = []
    if b"%PDF-" in bytes(data[:1024]):
        kind = "pdf"
        lines, pages, removed, silent = _pdf_lines(bytes(data), deadline)
        if removed:
            could_not.append(f"INTEVIA left out {removed} page headers, footers and page numbers.")
        if silent:
            could_not.append(f"INTEVIA found no words on page{'' if len(silent) == 1 else 's'} {_listed(silent)}, "
                             f"which may be {'a picture' if len(silent) == 1 else 'pictures'} of the page.")
    elif bytes(data[:4]) == b"PK\x03\x04":
        kind = "docx"
        lines, unread = _docx_lines(bytes(data), deadline)
        pages = None
        could_not.append("A Word file does not say which page a clause is on.")
        if unread["changes"]:
            could_not.append("This file had tracked changes, and INTEVIA read it as if each one had been accepted: "
                             "words added are in, and words struck out are left out.")
        if unread["lines"]:
            could_not.append("Some words in this file have a line through them, and INTEVIA left them out.")
        if unread["hidden"]:
            could_not.append("This file has hidden words, which Word does not show, and INTEVIA left them out.")
        if unread["unsure"]:
            could_not.append("INTEVIA could not tell whether some words in this file are struck out or hidden, so it kept "
                             "them. Check each clause against your document.")
        if unread["fields"]:
            could_not.append("Part of this file is damaged: a field in it has no end. Check every number against your document.")
        for key, before, one, many in (("tables", "inside", "table", "tables"), ("boxes", "inside", "text box", "text boxes"),
                                       ("footnotes", "of", "footnote", "footnotes"), ("endnotes", "of", "endnote", "endnotes")):
            if unread[key]:
                could_not.append(f"INTEVIA did not read the words {before} {unread[key]} {one if unread[key] == 1 else many}.")
        if unread["contents"]:
            could_not.append("INTEVIA left out the contents list that Word made.")
        if unread["prompts"]:
            could_not.append(f"This file has {unread['prompts']} place{'' if unread['prompts'] == 1 else 's'} to fill in "
                             "that nobody filled in, and INTEVIA left out the prompt Word shows there.")
    elif bytes(data[:8]) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        # The older .doc format, and a Word file locked with a password, both begin this way.
        raise Refused("NOT_A_DOCUMENT")
    else:
        raise Refused("NOT_A_DOCUMENT")
    clauses, before, contents = _clauses(lines)
    by_word = unread["numbered"] if kind == "docx" else 0
    if contents:
        could_not.append(f"INTEVIA left out a contents list of {contents} lines.")
    if not clauses:
        could_not[:0] = [WORD_NUMBERS, WORD_NUMBERS_HELP] if by_word else []
        could_not.append("INTEVIA found no numbered clauses. The whole text is kept before the first clause.")
    if clauses and by_word:
        could_not += [f"Word makes the numbers of {by_word} line{'' if by_word == 1 else 's'} in this file itself. They are not in the text, "
                      "so INTEVIA did not read them.", WORD_NUMBERS_HELP]
    if clauses and len(before) > 1:
        could_not.append(f"{len(before)} lines stand before the first clause. They are kept, and are in no clause.")
    could_not += _skipped(clauses)
    for clause in clauses:
        clause.last_page = clause.last_page or clause.page
        if "\ufffd" in clause.heading + clause.words:
            clause.unsure.append("INTEVIA could not read a letter here, and shows “\ufffd” in its place. Check it against your document.")
        odd = _scrambled(clause.words)
        if odd:
            clause.unsure.append(f"Some letters here may be in the wrong order, as in “{odd}”. Check the words against your document.")
    # What stands before clause 1 names and dates the document, whether or not some of it was taken for a clause.
    doubted = [line for clause in clauses if clause.doubted == BEFORE_ONE for line in (clause.heading, *clause.before)]
    ahead = before if not doubted else doubted + before
    title = _title(ahead)
    # The stored heading holds 300 characters. Keep a longer heading verbatim in the clause's
    # words instead of letting the import silently truncate it. Retain its context for the questions.
    for clause in clauses:
        if len(clause.heading) > 300:
            clause.section = clause.heading
            clause.words = "\n".join(filter(None, (clause.heading, clause.words)))
            clause.heading = ""
    facts, unplaced = _facts(title, "\n".join(ahead), clauses, template)
    if unplaced and clauses:
        could_not.append(f"INTEVIA looked for these and did not find them: {'; '.join(unplaced)}.")
    if time.monotonic() > deadline:
        raise Refused("TOO_SLOW")
    return Reading(kind, title, pages, clauses, facts, "\n".join(before), could_not)


def read_apart(data, template=None, seconds=HARD_STOP_SECONDS, person=None):
    # Read in a process of its own, so that a file which hangs or grows without end is stopped from outside.
    # The file is given on standard input and never written to disk.
    if not isinstance(data, (bytes, bytearray)):
        raise Refused("NOT_A_DOCUMENT")
    if len(data) > MAX_BYTES:
        raise Refused("TOO_LARGE")
    with _a_turn(person):
        answer = _asked_apart(json.dumps(template).encode("utf-8") + b"\n" + bytes(data), seconds)
    if "refused" in answer:
        raise Refused(answer["refused"] if answer["refused"] in REFUSALS else "DAMAGED")
    found = answer["reading"]
    found["clauses"] = [Clause(**clause) for clause in found["clauses"]]
    found["facts"] = [Fact(**fact) for fact in found["facts"]]
    return Reading(**found)


def _site_is_gone():
    """Whether the way in has been closed at its other end. It is looked at and never waited on: on Windows a wait there can
    hold up the loading of a library."""
    if os.name == "nt":
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(0))
        return not ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, None, None)
    return bool(select.select([0], [], [], 0)[0]) and not os.read(0, 1)


def _end_with_the_site():
    while not _site_is_gone():
        time.sleep(0.5)
    os._exit(1)


def _answer_on_standard_output():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    except (ImportError, ValueError, OSError):
        # Windows has no such limit to set. The hard stop still ends the process.
        pass
    if len(sys.argv) > 1:
        # The interpreter's own watch, which stops even a search that holds everything else up.
        faulthandler.dump_traceback_later(float(sys.argv[1]), exit=True)
    given = sys.stdin.buffer.read(int(sys.stdin.buffer.readline()))
    threading.Thread(target=_end_with_the_site, daemon=True).start()
    head, _, data = given.partition(b"\n")
    try:
        given = json.loads(head.decode("utf-8"))
        if given and "again" in given:
            title, before, rows, template = given["again"]
            clauses = [Clause(**row) for row in rows]
            facts = read_again(title, before, clauses, template)
            answer = {"facts": [asdict(fact) for fact in facts], "unsure": [clause.unsure for clause in clauses]}
        else:
            answer = {"reading": asdict(read(data, given))}
    except Refused as refused:
        answer = {"refused": refused.code}
    except MemoryError:
        answer = {"refused": "TOO_LARGE"}
    sys.stdout.write(json.dumps(answer))
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    _answer_on_standard_output()
