"""Render an admitted Library version using its stored grammar and the current audience."""

import logging
import re
from html import escape
from pathlib import Path
from string import ascii_letters, digits
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import UUID

from django.conf import settings
from django.urls import NoReverseMatch, Resolver404, resolve, reverse
from django.utils.safestring import mark_safe

from src.intevia.services.library_document_reads import admitted_document_links
from src.intevia.services.library_how_pages import index_links

SIMPLE_MARKDOWN_1 = "simple Markdown 1"
MAX_INTERNAL_TARGETS = 100
_UNAVAILABLE = "Document unavailable"
_OPEN = '<div class="document-text">'
_LIST = '<ul class="stack" role="list">'
_BLOCKS = {
    "paragraph": ("<p>", "</p>"),
    "quote": ("<blockquote><p>", "</p></blockquote>"),
    "bullet": (_LIST, "</ul>"),
    "number": (_LIST, "</ul>"),
}
_HEAD = re.compile(r"(#{1,6}|[0-9]+\.|-|>) ")
_ESCAPE = re.compile(r"\\([\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e])")
_RAW = re.compile(r"<[a-zA-Z/!?]")
_STARS = re.compile(r"\*+")
_LABEL_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_DNS = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_UNRESERVED = frozenset(ascii_letters + digits + "-._~")
_PATH = _UNRESERVED.union("!$&'*+,;=:@/")
_PERCENT = re.compile(r"%([0-9A-Fa-f]{2})")
_TEXT = str.maketrans({"\n": "&#10;", "\t": "&#9;", "|": "&#124;"})


def _text(value):
    return escape(value).translate(_TEXT)


def _syntax(value):
    return _ESCAPE.sub("\0\0", value)


def _prose(value):
    return _text(_ESCAPE.sub(r"\1", value))


def _component(raw, *, path=False):
    allowed = _PATH if path else _PATH.union("?")
    pieces = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char in allowed:
            pieces.append(char)
            index += 1
            continue
        match = _PERCENT.match(raw, index)
        if not match:
            raise ValueError
        decoded = chr(int(match[1], 16))
        if decoded < " " or decoded in "\\\x7f":
            raise ValueError
        pieces.append(decoded if decoded in _UNRESERVED else match[0])
        index += 3
    decoded = unquote_to_bytes(raw).decode("utf-8", errors="replace")
    if any((c != " " and c.isspace()) or "\x80" <= c <= "\x9f" for c in decoded):
        raise ValueError
    return "".join(pieces)


def _destination(raw, origins):
    if not raw.isascii() or "\\" in raw or any(c <= " " or c == "\x7f" for c in raw):
        raise ValueError
    if raw.startswith("/"):
        return _internal(raw)
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.netloc or "@" in parts.netloc:
        raise ValueError
    host, colon, port = parts.netloc.lower().partition(":")
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or not all(_DNS.fullmatch(label) for label in labels)
            or not labels[-1][0].isalpha()):
        raise ValueError
    if colon and (not port.isdigit() or port.startswith("0") or len(port) > 5 or int(port) > 65535):
        raise ValueError
    authority = host if port in ("", "443") else host + ":" + port
    origin = "https://" + authority
    local = any(host == suffix or (suffix.startswith(".") and
                (host == suffix[1:] or host.endswith(suffix))) for suffix in origins)
    if local:
        if origin not in origins.get(host, ()) or "?" in raw or "#" in raw:
            raise ValueError
        return _internal(parts.path)
    path = _component(parts.path or "/", path=True)
    if path.startswith("//") or any(segment in (".", "..") for segment in path.split("/")):
        raise ValueError
    url = origin + path
    if "?" in raw.partition("#")[0]:
        url += "?" + _component(parts.query)
    if "#" in raw:
        url += "#" + _component(parts.fragment)
    return url, None


# Only teaching text can link to repository-owned static PDF files. A local
# static asset is neither a Library document nor an external destination.
TEACHING_STATIC_ROOT = Path(settings.BASE_DIR) / "core/static/core"
_STATIC_PDF = re.compile(r"/static/core/([A-Za-z0-9][A-Za-z0-9_.-]*\.pdf)\Z")


def _teaching_static(raw):
    match = _STATIC_PDF.fullmatch(raw)
    if not match:
        return None
    root = TEACHING_STATIC_ROOT.resolve()
    path = (root / match.group(1)).resolve()
    if path.parent != root or not path.is_file():
        raise ValueError("Teaching file unavailable")
    # (None, None) is the existing non-document local destination sentinel.
    return raw, (None, None)


def _internal(path):
    if (not path.startswith("/") or "//" in path or any(c in path for c in "?#%")
            or any(s in (".", "..") for s in path.split("/"))):
        raise ValueError
    match = resolve(path)
    name, args = match.view_name, match.kwargs
    if match.args:
        raise ValueError
    if name == "glossary" and not args:
        target = (None, None)
    elif name in ("library_document", "library_document_version"):
        expected = {"document_key"} if name == "library_document" else {"document_key", "version_number"}
        if set(args) != expected:
            raise ValueError
        key = UUID(str(args["document_key"]))
        if str(key) != str(args["document_key"]):
            raise ValueError
        number = args.get("version_number")
        if name == "library_document_version" and (type(number) is not int or not 1 <= number <= 2147483647):
            raise ValueError
        target = (key, number)
    else:
        raise ValueError
    rebuilt = reverse(name, kwargs=args)
    if rebuilt != path:
        raise ValueError
    return rebuilt, target


class _Links:
    def __init__(self, site_origins=None, *, public, decisions=None, hide_unavailable=False, teaching=False):
        self.decisions = decisions
        self.teaching = teaching
        self.hide_unavailable = hide_unavailable
        if site_origins is None:
            site_origins = settings.LIBRARY_SITE_ORIGINS
        self.unbounded_hosts = "*" in settings.ALLOWED_HOSTS and not site_origins
        self.public = public
        self.origins = {h.lower(): set() for h in settings.ALLOWED_HOSTS if h != "*"}
        for host in self.origins:
            if not host.startswith("."):
                self.origins[host].add("https://" + host)
        for origin in site_origins:
            parts = urlsplit(origin)
            if parts.hostname:
                self.origins.setdefault(parts.hostname, set()).add(origin.lower().rstrip("/"))
        self.targets = set()

    def destination(self, raw):
        if self.teaching:
            static = _teaching_static(raw)
            if static is not None:
                return static
        if self.unbounded_hosts and not raw.startswith("/"):
            raise ValueError
        return _destination(raw, self.origins)

    def token(self, literal, label, raw):
        if self.decisions is not None:
            self.decisions.setdefault(raw, None)
        markers = _syntax(label)
        if (not 1 <= len(label) <= 160 or not 1 <= len(raw) <= 2048 or label != label.strip()
                or label.startswith(("#", "^")) or _LABEL_CONTROL.search(label)
                or any(c in markers or c in raw for c in "[]()")):
            return _text(literal)
        try:
            url, target = self.destination(raw)
        except (ValueError, Resolver404, NoReverseMatch):
            return _text(literal)
        href = escape(url)
        if target is None:
            if self.decisions is not None:
                self.decisions[raw] = (url, target)
                return ""
            from core.templatetags.f0_ui import pop_out_icon

            visible = f"{_prose(label)} ({href})"
            return (f'<a href="{href}" target="_blank" rel="noreferrer noopener" referrerpolicy="no-referrer" '
                    f'aria-label="{visible}. Opens in a new page.">{visible}{pop_out_icon()}</a>')
        if target not in self.targets and len(self.targets) >= MAX_INTERNAL_TARGETS:
            if self.hide_unavailable and target[0] is not None:
                return ""
            if self.public and target[0] is not None:
                return _UNAVAILABLE
            return _text(literal)
        self.targets.add(target)
        if self.decisions is not None:
            self.decisions[raw] = (url, target)
            return ""
        return target, f'<a href="{href}">{_prose(label)}</a>'

    def admitted(self, credential, glossary_available):
        glossary = (None, None)
        docs = self.targets - {glossary}
        grants = admitted_document_links(docs, credential=None if self.public else credential) if docs else set()
        if glossary_available:
            grants.add(glossary)
        return grants

    def emit(self, tokens, credential, glossary_available):
        grants = self.admitted(credential, glossary_available)
        for token in tokens:
            if isinstance(token, str):
                yield token
            else:
                target, anchor = token
                yield anchor if target in grants else ("" if self.hide_unavailable and target[0] is not None else _UNAVAILABLE)


def _emphasis(words):
    pending = None
    start = 0
    for run in _STARS.finditer(_syntax(words)):
        if len(run[0]) > 2:
            pending = None
            continue
        if (pending is not None and run[0] == pending[0]
                and 0 < run.start() - pending.end() <= 4096
                and not words[run.start() - 1].isspace()):
            tag = "em" if run[0] == "*" else "strong"
            yield _prose(words[start:pending.start()])
            yield f"<{tag}>" + _prose(words[pending.end():run.start()]) + f"</{tag}>"
            start = run.end()
            pending = None
        elif run.end() < len(words) and not words[run.end()].isspace():
            pending = run
    yield _prose(words[start:])


def _close(line, start, left, right):
    depth = 1
    for index in range(start + 1, len(line)):
        if line[index] == left:
            depth += 1
        elif line[index] == right:
            depth -= 1
            if not depth:
                return index
    return None


def _inline(line, links):
    start = 0
    markers = _syntax(line)
    while (opening := markers.find("[", start)) >= 0:
        image = opening > start and markers[opening - 1] == "!"
        begin = opening - int(image)
        yield from _emphasis(line[start:begin])
        close = _close(markers, opening, "[", "]")
        if close is None:
            yield _text(line[begin:])
            return
        start = close + 1
        if not markers.startswith("(", start):
            yield _prose(line[begin:start])
            continue
        end = _close(markers, start, "(", ")")
        if end is None:
            yield _text(line[begin:])
            return
        literal = line[begin:end + 1]
        yield _text(literal) if image else links.token(literal, line[opening + 1:close], line[start + 1:end])
        start = end + 1
    yield from _emphasis(line[start:])


def _line(line):
    markers = _syntax(line)
    trimmed = markers.strip(" \t")
    if _RAW.search(markers) or trimmed.startswith("|") or trimmed.endswith("|") or markers.count("|") >= 2:
        return "paragraph", line, True
    marker = _HEAD.match(line)
    if marker and line[marker.end():].strip(" \t"):
        prefix = marker[1]
        words = line[marker.end():]
        if prefix.startswith("#"):
            return len(prefix), words, False
        if prefix == ">":
            return "quote", words, False
        if prefix == "-":
            return "bullet", "• " + words, False
        return "number", line, False
    return "paragraph", line, False


def _blocks(body, links):
    content = body.strip("\n")
    if not content:
        yield _text(body)
        return
    yield "&#10;" * (len(body) - len(body.lstrip("\n")))
    active = None
    blanks = 0
    for line in content.split("\n"):
        if not line:
            if active:
                yield _BLOCKS[active][1]
                active = None
            blanks += 1
            continue
        if blanks:
            yield "&#10;" * (blanks - 1)
            blanks = 0
        kind, words, literal = _line(line)
        if active and active != kind:
            yield _BLOCKS[active][1]
            active = None
        if isinstance(kind, int):
            tag = "h" + str(min(kind + 1, 6))
            yield '<h6 class="heading-six">' if kind == 6 else f"<{tag}>"
            yield from _inline(words, links)
            yield f"</{tag}>"
            continue
        item = kind in ("number", "bullet")
        if not active:
            yield _BLOCKS[kind][0]
            active = kind
        elif not item:
            yield "&#10;"
        if item:
            # The mark has a width of its own, so that the second line of the item stands under the first word (C1-2885).
            mark, words = words[:words.index(" ") + 1], words[words.index(" ") + 1:]
            yield ('<li class="numbered">' if kind == "number" else "<li>") + f'<span class="list-mark">{mark}</span>'
        if literal:
            yield _text(words)
        else:
            yield from _inline(words, links)
        if item:
            yield "</li>"
    if active:
        yield _BLOCKS[active][1]
    yield "&#10;" * (len(body) - len(body.rstrip("\n")))


def _simple(body, links):
    return list(_blocks(body.removeprefix("\ufeff"), links))


_GRAMMARS = {SIMPLE_MARKDOWN_1: _simple}


def editor_link_decisions(text, *, public, credential):
    decisions = {}
    links = _Links(public=public, decisions=decisions)
    for _ in _blocks(text.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff"), links):
        pass
    admitted = links.admitted(credential, glossary_available=not public)
    result = []
    for source, decision in decisions.items():
        if decision is None:
            result.append({"source": source, "address": None})
            continue
        address, target = decision
        kind = "website" if target is None else "glossary" if target == (None, None) else "document"
        result.append({"source": source, "kind": kind, "address": address if target is None or target in admitted else None})
    return result


def render_text(text, *, grammar, public=True, credential=None, site_origins=None, glossary_available=False, hide_unavailable=False):
    """Render admitted text under the named grammar and the intended audience's link permissions."""
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    parser = _GRAMMARS.get(grammar)
    if parser is None:
        logging.getLogger(__name__).warning("The stored text format is unsupported. Showing plain text.")
        return mark_safe(_OPEN + _text(body) + "</div>")
    links = _Links(site_origins, public=public, hide_unavailable=hide_unavailable)
    tokens = parser(body, links)
    html = "".join(links.emit(tokens, credential, glossary_available))
    return mark_safe(_OPEN + html + "</div>")


def _title_once(source, title, grammar):
    # The page's own heading gives the title, so a first line that is a heading with the same words is left out of what is
    # shown (capture AQC). The document keeps it: only this copy of the text is shorter.
    if grammar != SIMPLE_MARKDOWN_1 or not title:
        return source
    text = source.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff").lstrip("\n")
    first, _, rest = text.partition("\n")
    kind, words, _ = _line(first)
    same = isinstance(kind, int) and " ".join(_ESCAPE.sub(r"\1", words).split()).casefold() == " ".join(title.split()).casefold()
    return rest.lstrip("\n") if same and rest.strip() else source


def render_document(document, *, credential=None, glossary_available=False, title=None):
    """Render an admitted document version using its stored grammar and publication audience."""
    source = _title_once(index_links(document.get("document_key"), document["content"]), title, document["grammar"])
    return render_text(source, grammar=document["grammar"], credential=credential,
                       public=document["audience"] != "Members only",
                       glossary_available=glossary_available)


BLOCKED_DOCUMENT = '<span class="blocked-document">document unavailable</span>'


class _TeachingLinks(_Links):
    def token(self, literal, label, raw):
        token = super().token(literal, label, raw)
        if token == _text(literal):
            try:
                _, target = self.destination(raw)
            except (ValueError, Resolver404, NoReverseMatch):
                return token
            if target and target[0] is not None:
                return BLOCKED_DOCUMENT
        return token


def teaching_text(source, allowed):
    """Replace refused tokens before joining escaped blocks. No refused label or URL survives."""
    links = _TeachingLinks(public=False, teaching=True)
    result = [_OPEN]
    for token in _blocks(source.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff"), links):
        if isinstance(token, str):
            result.append(token)
        else:
            target, anchor = token
            result.append(anchor if target in allowed or target == (None, None) else BLOCKED_DOCUMENT)
    return mark_safe("".join(result) + "</div>")
