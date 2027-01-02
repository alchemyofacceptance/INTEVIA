"""The repository's editable, self-led Board Course source.

The act and conclusion remain in the sealed Markdown, so earlier releases
always render their own words. Only the public lesson presentation splits them.
"""
from dataclasses import asdict
from pathlib import Path
import hashlib
import json
import re
import unicodedata
from uuid import uuid5

from .education_curriculum_commands import Definition
from .education_sessions import SessionSource
from .education_circle_authority import require
from .public_courses import STEP_WORDS, _public_admit
from .text_display import _Links, _blocks

DIRECTORY = Path(__file__).resolve().parents[3] / "core/course_sources/using_intevia_as_a_board"
ACT = "**Do this in your demo**"
CONCLUSION = re.compile(r"(?m)^\*\*(?:Next:|That is INTEVIA\.)\*\*")
# A conservative per-lesson import budget, below the root Course text budget.
MAX_LESSON_BYTES = 1_000_000


def course_key(root):
    return uuid5(root, "using-intevia-as-a-board/course")


def split_act(source):
    """Return the three pieces of one explicitly marked lesson, or None."""
    marker = "\n\n" + ACT + "\n\n"
    if source.count(marker) != 1:
        return None
    body, rest = source.split(marker)
    ending = CONCLUSION.search(rest)
    if not ending:
        return None
    parts = body.strip(), rest[:ending.start()].strip(), rest[ending.start():].strip()
    return parts if all(parts) else None


def load(directory=DIRECTORY):
    """Read each exact source once. No database writes, including on errors."""
    raw = (directory / "course.json").read_bytes()
    manifest = json.loads(raw)
    require(type(manifest) is dict and set(manifest) == {"title", "purpose", "days", "lessons"}, "Check the Course source list.")
    title, purpose, days = (manifest[k] for k in ("title", "purpose", "days"))
    require(type(title) is str and type(purpose) is str and type(days) is int and days > 0,
            "Check the Course title, purpose and days.")
    title = unicodedata.normalize("NFC", title).strip()
    purpose = unicodedata.normalize("NFC", purpose).strip()
    require(0 < len(title) <= 45 and 0 < len(purpose) <= 4096,
            "Check the Course title and purpose.")
    entries = manifest["lessons"]
    require(type(entries) is list and len(entries) == 9, "Supply exactly nine lessons.")
    require(all(type(e) is dict and set(e) == {"file", "objective", "step"} for e in entries),
            "Check each lesson source entry.")
    files = [e["file"] for e in entries]
    require(all(type(f) is str and re.fullmatch(r"0[1-9]\.md", f) for f in files)
            and len(set(files)) == 9, "Name each of the nine lesson files once.")
    require(all(type(e["step"]) is str and e["step"] in STEP_WORDS for e in entries[:8])
            and len({e["step"] for e in entries[:8]}) == 8 and entries[8]["step"] is None,
            "Choose the eight named steps, then a learner-marked lesson.")
    lessons = []
    pins = {"course.json": hashlib.sha256(raw).hexdigest()}
    for entry in entries:
        file = entry["file"]
        raw = (directory / file).read_bytes()
        pins[file] = hashlib.sha256(raw).hexdigest()
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").strip()
        heading, separator, body = text.partition("\n\n")
        objective = entry["objective"]
        require(separator and heading.startswith("# ") and heading[2:].strip() and "\n" not in heading
                and type(objective) is str and objective.strip() and "\n" not in objective
                and split_act(body), f"Check the title, objective, act and ending of {file}.")
        lesson = SessionSource(heading[2:], objective, body, "", "", "", "None")
        require(sum(len(v.encode("utf-8")) for v in asdict(lesson).values()) <= MAX_LESSON_BYTES
                and all("\x00" not in v for v in asdict(lesson).values()), f"Shorten or correct {file}.")
        lessons.append((file, lesson, entry["step"]))
    definition = Definition(title, purpose, "Use INTEVIA to make, record and carry out a Board's decisions.",
                            delivery_mode="SELF_DELIVERED", estimated_duration_days=days)
    return definition, lessons, pins


def check_links(home, definition, lessons):
    fields = [dict(title=definition.title, description=definition.description, objectives=definition.objectives)]
    fields.extend(asdict(lesson) for _, lesson, _ in lessons)
    for values in fields:
        for source in values.values():
            decisions = {}
            links = _Links(public=False, decisions=decisions, teaching=True)
            list(_blocks(source, links))
            # Do not promise an external destination exists without a public
            # Library record. A repository-owned teaching PDF is an admitted
            # local destination only while it actually exists.
            require(all(value is not None and value[1] is not None for value in decisions.values()),
                    "Use only available INTEVIA links in the Course source.")
            require("\x00" not in source, "Check the Course source text.")
    _public_admit(home, None, [], fields)
