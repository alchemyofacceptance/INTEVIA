"""Read a constitution's clauses and plain facts from the bytes of a PDF or Word file. No page, no database."""

import io
import json
import re
import subprocess
import sys
import time
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field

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

REFUSALS = {
    "TOO_LARGE": "This file is larger than 10 MB. INTEVIA did not read it. You can paste the text instead.",
    "TOO_LONG": "This file has more than 200 pages. INTEVIA did not read it. You can paste the text instead.",
    "TOO_SLOW": "This file took too long to read. INTEVIA stopped. You can paste the text instead.",
    "PASSWORD": "This file is locked with a password. INTEVIA cannot open it. "
                "Save a copy without the password, or paste the text instead.",
    "SCAN": "This file is a picture of the page. INTEVIA cannot read its words. You can paste the text instead.",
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


@dataclass
class Fact:
    key: str
    label: str
    value: str
    clause: str
    page: int | None
    quote: str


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
_SUBCLAUSE = re.compile(r"^(?:\(\w{1,4}\)|(?:Section|Clause|Rule)\s+\d{1,3}\b|\d{1,3}\.\s|\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b|[a-z]\))")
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
    def shape(line):
        return re.sub(r"\d+", "#", line)

    edges = Counter()
    for lines in pages:
        for line in set(lines[:2] + lines[-2:]):
            edges[shape(line)] += 1
    needed = len(pages) if len(pages) < 5 else (len(pages) * 3 + 4) // 5
    kept, removed = [], 0
    for lines in pages:
        page = []
        for index, line in enumerate(lines):
            at_edge = index < 2 or index >= len(lines) - 2
            if at_edge and (_PAGE_MARK.match(line) or (len(pages) >= 2 and edges[shape(line)] >= needed)):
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
            text = page.extract_text() or ""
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
            text = _word_text(element, unread, shown).strip()
            if text:
                style = Paragraph(element, document).style
                lines.append((text, None, bool(re.fullmatch(r"Heading [12]", (style.name or "") if style is not None else ""))))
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
_WRAPPERS = _ADDED + (_W + "smartTag", _W + "fldSimple", _W + "hyperlink")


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
        elif element.tag in _ADDED:
            yield from _word_blocks(element, unread)


class _Shown:
    """Which words of a Word file its reader sees. Not the inside of a field's code, whose own fields keep words there;
    not words with a line through them; not hidden words. Left in, a 3 struck out before a 4 is read as 34."""

    _LINES = ("strike", "dstrike")

    def __init__(self, document, unread):
        self.unread, self.code, open_ = unread, set(), []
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

    def words(self, run):
        text = "".join(str(part) for part in run.xpath("w:br | w:cr | w:noBreakHyphen | w:ptab | w:t | w:tab")
                       if part not in self.code)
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
    # a link in their place.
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


def _clauses(lines):
    # Headings climb. Numbers that start again begin a new run; a run with no words under it is a contents list.
    runs, before, last = [[]], [], 0
    body, contents_rows, top = {}, set(), None
    index = 0
    while index < len(lines):
        text, page, styled = lines[index]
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
                body[id(clause)] = []
        if clause is None:
            if runs[-1]:
                body[id(runs[-1][-1])].append(text)
            else:
                before.append(text)
    kept, dropped = [], 0
    for run in runs:
        again = bool(kept)
        size = sum(len(line) for clause in run for line in body[id(clause)])
        rows = sum(1 for clause in run if id(clause) in contents_rows)
        if run and (size < 40 * len(run) or rows * 2 > len(run)) and len(runs) > 1:
            dropped += len(run)
            continue
        if again and run:
            run[0].unsure.append("The numbering starts again here. Check that this belongs to the constitution.")
        kept.extend(run)
    for clause in kept:
        clause.words = _joined(clause, body[id(clause)])
        if not clause.words:
            clause.unsure.append("INTEVIA found this heading and no words under it.")
    return kept, before, dropped


def _roman(value):
    words = ""
    for size, letters in ((100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        words += letters * (value // size)
        value %= size
    return words


def _skipped(clauses):
    # The numbers the clauses pass over, each run of them as one sentence, named as this document names its clauses.
    said, last = [], None
    for clause in clauses:
        *kind, printed = clause.number.split()
        value = _number_value(printed)
        if value is None:
            continue
        missing = list(range((last[0] if last else 0) + 1, value))
        if missing:
            shown = [str(one) if printed.isdigit() else _roman(one) for one in missing]
            one = kind[0] if kind else "clause"
            many = one + "s"
            named = (f"{one} {shown[0]}" if len(shown) == 1 else
                     f"{many} {_listed(shown)}" if len(shown) < 4 else f"{many} {shown[0]} to {shown[-1]}")
            said.append((f"The clause numbers go from {last[1]} to {printed}" if last else
                         f"The clause numbers start at {printed}") + f", and INTEVIA did not find {named}.")
        last = value, printed
    return said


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
    "eighteen nineteen twenty twenty-one".split(), 1)}
_N = r"(\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")\b(?:\s*\(\d{1,3}\))?"
# A number of people is never followed by a measure of time. "Not more than 15 months" is not a Board.
_PEOPLE = _N + r"(?!\s+(?:clear\s+)?(?:months?|years?|days?|weeks?|terms?|hours?|per\b|%))"
_BOARD_FACTS = ("board_min", "board_max")
_BOARD_HEADING = re.compile(r"trustee|director|board|committee|governor", re.IGNORECASE)
_NOT_BOARD_HEADING = re.compile(
    r"meeting|appoint|retire|remov|decision|delegat|benefit|conflict|information|proceeding", re.IGNORECASE)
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
            r"|of (?:the|those)[^.]{0,40}(?:voting|votes))")


def _patterns(template):
    # "At least one of the trustees must be 18" counts nobody: "of" and "the" never stand between number and noun.
    who = r"(?:(?!of\b|the\b)[a-z-]+\s+){0,2}" + _who(template)
    return (
        ("board_both", "", rf"not (?:less|fewer) than\s+{_PEOPLE}\s+(?:nor|and not|or|and no|but not)\s+more than\s+{_PEOPLE}\s+{who}"),
        ("board_min", "Smallest Board", rf"(?:at least|not (?:fewer|less) than|minimum of|no fewer than)\s+{_PEOPLE}\s+{who}"),
        ("board_max", "Largest Board", rf"maximum number of {who} (?:is|shall be)\s+{_PEOPLE}|(?:(?:not|no) more than|at most|maximum of)\s+{_PEOPLE}\s+{who}"),
        ("term", "How long a term lasts", rf"(?:term of(?: office of)?|serves? for|hold office for|elected for|appointed for)\s+(?:a (?:term|period) of\s+)?{_N}\s+(years?|months?)"),
        ("rotation", "Retirement by rotation", r"(one[- ]third|one[- ]half|half) of the (?:charity\s+)?(?:trustees|directors)[^.]{0,60}\bretire"),
        ("chosen_by_members", "Who chooses trustees", rf"{who}[^.]{{0,80}}\b(?:elected|appointed)\b[^.]{{0,40}}\bby\b[^.]{{0,30}}\bmembers\b|\bmembers\b[^.]{{0,60}}\b(?:elect|appoint)\b[^.]{{0,40}}{who}"),
        ("chosen_by_trustees", "Who chooses trustees", rf"(?:the\s+)?{who} may[^.]{{0,40}}\b(?:appoint|co-opt)\b"),
        ("officers", "Who chooses officers", r"\b(?:chair|treasurer|secretary|officers)\b[^.]{0,80}\b(?:elected|appointed|chosen)\b[^.]{0,40}\bby\b[^.]{0,40}"),
        ("meeting_notice", "Notice of meetings", rf"{_N}\s+(clear\s+)?days[’']?\s+notice|notice of (?:at least\s+)?{_N}\s+(clear\s+)?days"),
        ("resignation_notice", "Notice of a resignation", rf"resign(?:s|ation)?\b[^.]{{0,80}}?{_N}\s+(days?|weeks?|months?)"),
        ("quorum", "Quorum", r"\bquorum\b[^.]{0,120}"),
        ("majority", "Majorities", MAJORITY),
        ("amendment", "How the constitution is changed", r"\b(?:amend(?:ed|ment)?|alter(?:ed|ation)?|chang(?:e|ed))\b[^.]{0,60}\b(?:constitution|articles|bylaws|by-laws|rules)\b|\b(?:constitution|articles|bylaws|by-laws|rules)\b[^.]{0,60}\b(?:amended|altered|changed)\b"),
    )


def _plain(heading):
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", heading.lower().replace("’", "").replace("'", "")).split())


def _kinds(clauses, template):
    # Name each clause by the jurisdiction's usual heading it carries. Return where each fact may be sought.
    homes = {}
    known = []
    for usual in (template or {}).get("clauses", ()):
        for key in usual.get("tells", ()):
            homes.setdefault(key, set()).add(usual["key"])
        known += [(_plain(heading), usual["key"]) for heading in usual.get("headings", ())]
    known.sort(key=lambda pair: len(pair[0]), reverse=True)
    for clause in clauses:
        heading = _plain(clause.heading)
        clause.kind = next((key for usual, key in known if usual and (
            heading == usual or heading.startswith(usual + " ") or (len(heading) > 12 and usual.startswith(heading)))), "")
    return homes


def _sought_here(key, clause, template, homes):
    if template is None:
        # With no template, the Board's size is sought only under a heading about the trustees themselves.
        return key not in _BOARD_FACTS or bool(
            _BOARD_HEADING.search(clause.heading) and not _NOT_BOARD_HEADING.search(clause.heading))
    return key not in homes or clause.kind in homes[key]


def _sentences(words):
    return [part.strip() for part in re.split(r"(?<=[.;])\s+|\n", words) if part.strip()]


def _count(text):
    return str(_NUMBER_WORDS.get(text.lower(), text))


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
    for clause in clauses[:3]:
        if clause.kind == "name" or (not clause.kind and clause is clauses[0]) or "name" in clause.heading.lower():
            named = _NAME.search(clause.heading + "\n" + clause.words)
            if named and re.search(r"[A-Za-z]{2}", named[1]):
                facts.append(Fact("charity_name", "The charity's name", named[1].strip(" .,"), clause.number,
                                  clause.page, named[0].strip()[:300]))
                break
    for clause in clauses:
        seen = set()
        for sentence in _sentences(clause.words):
            sentence = sentence[:600]
            for key, label, pattern in patterns:
                wanted = _BOARD_FACTS if key == "board_both" else (key,)
                if all(one in seen for one in wanted) or not all(
                        _sought_here(one, clause, template, homes) for one in wanted):
                    continue
                match = re.search(pattern, sentence, re.IGNORECASE)
                if not match:
                    continue
                # Notice of a meeting is told from notice of a resignation by the words around it.
                if key == "meeting_notice" and ("resign" in sentence.lower()
                                                or "meeting" not in (sentence + " " + clause.heading).lower()):
                    continue
                # A share of the trustees who retire, and a quorum, are not a majority (direction 174).
                if key == "majority" and "majorit" not in match[0].lower() and re.search(
                        r"\bquorum\b|\bretir", sentence, re.IGNORECASE):
                    continue
                if key == "board_both":
                    seen.update(_BOARD_FACTS)
                    facts.append(Fact("board_min", "Smallest Board", _count(match[1]), clause.number, clause.page, sentence))
                    facts.append(Fact("board_max", "Largest Board", _count(match[2]), clause.number, clause.page, sentence))
                    continue
                seen.add(key)
                value = match[0]
                if key in _BOARD_FACTS:
                    value = _count(next(group for group in match.groups() if group))
                elif key == "chosen_by_members":
                    value = "The members"
                elif key == "chosen_by_trustees":
                    value = "The trustees"
                elif key in ("quorum", "amendment", "officers"):
                    value = sentence
                facts.append(Fact(key, label, value.strip(), clause.number, clause.page, sentence))
    if not dated:
        for clause in clauses:
            late = re.search(r"\b(?:adopted|dated|amended)\b[^.]{0,40}?" + _DATE.pattern, clause.words, re.IGNORECASE)
            if late:
                facts.insert(1 if title else 0, Fact("date", "Date", late[1], clause.number, clause.page, late[0]))
                break
    return facts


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


def _title(before):
    # A title often runs over two or three lines. It ends at a date, a contents list or a long line.
    if not before:
        return ""
    title = before[0]
    for line in before[1:3]:
        runs_on = title.split()[-1].lower() in _JOINERS
        if (_DATE.search(line) or _plain(line) in ("contents", "index") or line.startswith("(")
                or len((title + " " + line)) > 200 or not (runs_on or len(line.split()) <= 4)):
            break
        title += " " + line
    return title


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
    if contents:
        could_not.append(f"INTEVIA left out a contents list of {contents} lines.")
    if not clauses:
        could_not.append("INTEVIA found no numbered clauses. The whole text is kept before the first clause.")
    elif len(before) > 1:
        could_not.append(f"{len(before)} lines stand before the first clause. They are kept, and are in no clause.")
    could_not += _skipped(clauses)
    title = _title(before)
    if time.monotonic() > deadline:
        raise Refused("TOO_SLOW")
    return Reading(kind, title, pages, clauses, _facts(title, "\n".join(before), clauses, template), "\n".join(before), could_not)


def read_apart(data, template=None, seconds=HARD_STOP_SECONDS):
    # Read in a process of its own, so that a file which hangs or grows without end is stopped from outside.
    # The file is given on standard input and never written to disk.
    if not isinstance(data, (bytes, bytearray)):
        raise Refused("NOT_A_DOCUMENT")
    if len(data) > MAX_BYTES:
        raise Refused("TOO_LARGE")
    head = json.dumps(template).encode("utf-8") + b"\n"
    try:
        done = subprocess.run([sys.executable, "-I", __file__], input=head + bytes(data), capture_output=True,
                              timeout=seconds, check=False)
    except subprocess.TimeoutExpired:
        raise Refused("TOO_SLOW") from None
    try:
        answer = json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        # The process ended without an answer: out of memory, or stopped by the system.
        raise Refused("DAMAGED") from None
    if "refused" in answer:
        raise Refused(answer["refused"] if answer["refused"] in REFUSALS else "DAMAGED")
    found = answer["reading"]
    found["clauses"] = [Clause(**clause) for clause in found["clauses"]]
    found["facts"] = [Fact(**fact) for fact in found["facts"]]
    return Reading(**found)


def _answer_on_standard_output():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    except (ImportError, ValueError, OSError):
        # Windows has no such limit to set. The hard stop still ends the process.
        pass
    head, _, data = sys.stdin.buffer.read().partition(b"\n")
    try:
        answer = {"reading": asdict(read(data, json.loads(head.decode("utf-8"))))}
    except Refused as refused:
        answer = {"refused": refused.code}
    except MemoryError:
        answer = {"refused": "TOO_LARGE"}
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    _answer_on_standard_output()
