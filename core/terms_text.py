"""Show the words that a person agrees to with their headings, and never with a word left out or changed (direction 307).

The stored text stays as it is, and so do its version and its digest. A heading's own marks are the only marks that are
taken off, and only where the line can be nothing but a heading (direction 353, finding 79). Every other line is shown as it
is stored, sign for sign. The result is compared with the stored text before it is shown. Where one character is missing or
different, the whole text is shown as it stands."""
import logging
import re
from html import unescape

from django.template.defaultfilters import linebreaksbr
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from src.intevia.services.text_display import SIMPLE_MARKDOWN_1, render_text

log = logging.getLogger(__name__)
_BLOCK = re.compile(r"</?(?:div|p|h[1-6]|ul|li|blockquote)(?: [^>]*)?>")
_TAG = re.compile(r"<[^>]+>")
# A heading stands alone between empty lines, and begins with a letter or with the number of a section: "## 2. What it costs".
# "# 30 days" and "# of days" may speak of a number, so their mark stays (findings 79 and 109).
_HEADING = re.compile(r"(#{1,6}) (?!(?i:of|per)\b)(?=[^\W\d_]|\d+(?:\.\d+)*\. +[^\W\d_])")
_NUMBERED = re.compile(r"\d+\. (?=\S)")
_SIGN = re.compile(r"([\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e])")


def _parts(body):
    # Each line, as the mark INTEVIA takes off it (or none) and the words that a person must read.
    lines = body.split("\n")
    for index, line in enumerate(lines):
        alone = not any(near.strip() for near in lines[max(index - 1, 0):index] + lines[index + 1:index + 2])
        heading = _HEADING.match(line) if alone else None
        yield (heading[0], line[heading.end():]) if heading else ("", line)


def _written(mark, words):
    # For the formatter: every sign of the words is escaped, so that it is shown and does nothing. A numbered line keeps
    # its number, which the formatter shows whole.
    number = _NUMBERED.match(words)
    kept = number[0] if number and not mark else ""
    return mark + kept + _SIGN.sub(r"\\\1", words[len(kept):])


def _read(html):
    # The lines a person reads, with every space and tab that is stored.
    return [line for line in unescape(_TAG.sub("", _BLOCK.sub("\n", str(html)))).split("\n") if line]


def shown(text, top=2):
    """The text for a page. What a person reads is the stored text, less the marks alone. ``top`` is the level of its
    first heading: one below the page's heading that it stands under."""
    body = text.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff")
    parts = list(_parts(body))
    made = render_text("\n".join(_written(mark, words) for mark, words in parts), grammar=SIMPLE_MARKDOWN_1)
    if _read(made) == [words for _, words in parts if words]:
        # The page's own style folds a new line and a run of spaces into one space. Both are shown as they are stored.
        made = re.sub(r"(?<=[^>])&#10;(?=[^<])", "<br>", str(made))
        made = re.sub(r"  +", lambda run: "\u00a0" * (len(run[0]) - 1) + " ", made)
        return mark_safe(re.sub(r"(</?h)([1-6])", lambda found: found[1] + str(min(int(found[2]) + top - 2, 6)), made))
    log.warning("These terms are shown as they are stored: the formatter would have changed what a person reads.")
    return format_html('<div class="description-text">{}</div>', linebreaksbr(text))
