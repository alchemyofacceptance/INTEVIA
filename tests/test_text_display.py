"""Pin simple Markdown 1 output, per-version selection and the audience of linked documents."""

import json
from dataclasses import replace
from html import escape
from pathlib import Path
from string import punctuation as punctuation_marks
from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import IntegrityError, connection, transaction
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import Resolver404, path, resolve

from core import models
from core.law_pages import law_text_parts
from src.intevia.services import library_document_reads as reads
from src.intevia.services import library_documents as docs
from src.intevia.services import text_display as display
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing


def _never_open(request, **kwargs):
    raise AssertionError("Displaying a reference must not open its destination.")


urlpatterns = [
    path("glossary/", _never_open, name="glossary"),
    path("documents/<str:document_key>/v/<int:version_number>/", _never_open, name="library_document_version"),
    path("documents/<str:document_key>/", _never_open, name="library_document"),
    path("documents/<str:document_key>/edit/", _never_open, name="edit_document"),
]


def _render(text, **context):
    return display.render_text(text, grammar="simple Markdown 1", **context)


def _reference(key, number=None):
    suffix = "" if number is None else f"v/{number}/"
    return f"[Read](/documents/{key}/{suffix})"


_EXAMPLES = {
    1: ('# Before you begin',
         '<h1 class="page-title record-heading">Field notes</h1><div class="document-text"><h2>Before you begin</h2></div>'),
    2: ('## Gather the evidence',
         '<div class="document-text"><h3>Gather the evidence</h3></div>'),
    3: ('### Observations',
         '<div class="document-text"><h4>Observations</h4></div>'),
    4: ('#### Water',
         '<div class="document-text"><h5>Water</h5></div>'),
    5: ('##### Depth',
         '<div class="document-text"><h6>Depth</h6></div>'),
    6: ('###### Morning readings',
         '<div class="document-text"><h6 class="heading-six">Morning readings</h6></div>'),
    7: ('####### Still text\n#Still text',
         '<div class="document-text"><p>####### Still text&#10;#Still text</p></div>'),
    8: ('Bring **two copies** today.',
         '<div class="document-text"><p>Bring <strong>two copies</strong> today.</p></div>'),
    9: ('Read *before* the meeting.',
         '<div class="document-text"><p>Read <em>before</em> the meeting.</p></div>'),
    10: ('**First** and *last*.',
         '<div class="document-text"><p><strong>First</strong> and <em>last</em>.</p></div>'),
    11: ('**One *two* three**\n***Both***',
         '<div class="document-text"><p>**One <em>two</em> three**&#10;***Both***</p></div>'),
    12: ('3. Look\n4. Record',
         '<div class="document-text"><ul class="stack" role="list"><li class="numbered"><span class="list-mark">3. </span>Look</li><li class="numbered"><span class="list-mark">4. </span>Record</li></ul></div>'),
    13: ('007. Walk\n12. Stop\n12. Check',
         '<div class="document-text"><ul class="stack" role="list"><li class="numbered"><span class="list-mark">007. </span>Walk</li><li class="numbered"><span class="list-mark">12. </span>Stop</li><li class="numbered"><span class="list-mark">12. </span>Check</li></ul></div>'),
    14: ('- Map\n- **Compass**',
         '<div class="document-text"><ul class="stack" role="list"><li><span class="list-mark">• </span>Map</li><li><span class="list-mark">• </span><strong>Compass</strong></li></ul></div>'),
    15: ('- Read\n3. Discuss\n> What changed?',
         '<div class="document-text"><ul class="stack" role="list"><li><span class="list-mark">• </span>Read</li></ul><ul class="stack" role="list"><li class="numbered"><span class="list-mark">3. </span>Discuss</li></ul><blockquote><p>What changed?</p></blockquote></div>'),
    16: ('> Listen.\n> Then **ask**.',
         '<div class="document-text"><blockquote><p>Listen.&#10;Then <strong>ask</strong>.</p></blockquote></div>'),
    17: ('North bank\nSouth bank',
         '<div class="document-text"><p>North bank&#10;South bank</p></div>'),
    18: ('A\r\nB\r\n\r\nC\rD',
         '<div class="document-text"><p>A&#10;B</p><p>C&#10;D</p></div>'),
    19: ('Keep  two\tspaces\n',
         '<div class="document-text"><p>Keep  two&#9;spaces</p>&#10;</div>'),
    20: ('A note[^3] stays here.',
         '<div class="document-text"><p>A note[^3] stays here.</p></div>'),
    21: ('| **Day** | [Map](https://example.org/) |',
         '<div class="document-text"><p>&#124; **Day** &#124; [Map](https://example.org/) &#124;</p></div>'),
    22: ('See ![Map](https://example.org/map.png) here.',
         '<div class="document-text"><p>See ![Map](https://example.org/map.png) here.</p></div>'),
    23: ('\\# A heading\n\\*word*\n\\[Map](https://example.org/)\n# \\[draft\\] **Title**\n- \\* **Check**',
         '<div class="document-text"><p># A heading&#10;*word*&#10;[Map](https://example.org/)</p><h2>[draft] <strong>Title</strong></h2><ul class="stack" role="list"><li><span class="list-mark">• </span>* <strong>Check</strong></li></ul></div>'),
    24: ('<script>alert("X")</script>',
         '<div class="document-text"><p>&lt;script&gt;alert(&quot;X&quot;)&lt;/script&gt;</p></div>'),
    25: ('Sam\'s "A & B" < 3 > 1 &amp;',
         '<div class="document-text"><p>Sam&#x27;s &quot;A &amp; B&quot; &lt; 3 &gt; 1 &amp;amp;</p></div>'),
    26: ('[Read the evidence](HTTPS://Example.ORG:443/report)',
         '<div class="document-text"><p><a href="https://example.org/report" '
         'target="_blank" rel="noreferrer noopener" referrerpolicy="no-referrer" '
         'aria-label="Read the evidence (https://example.org/report). Opens in a new page.">'
         'Read the evidence (https://example.org/report)'
         '<svg class="pop-out-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
         '<path d="M10 5H4v15h15v-6M14 3h7v7M21 3 11 13"/></svg></a></p></div>'),
    27: ('[Old minutes](http://example.org/1999)',
         '<div class="document-text"><p>[Old minutes](http://example.org/1999)</p></div>'),
    28: ('[Old minutes](http://example.org:80/1999)',
         '<div class="document-text"><p>[Old minutes](http://example.org:80/1999)</p></div>'),
    29: ('[Read](javascript:example)',
         '<div class="document-text"><p>[Read](javascript:example)</p></div>'),
    30: ('[Read](https://reader@example.org/a)',
         '<div class="document-text"><p>[Read](https://reader@example.org/a)</p></div>'),
    31: ('[Map](https://example.org/a b)',
         '<div class="document-text"><p>[Map](https://example.org/a b)</p></div>'),
    32: ('[Map](https://example.org/a\tb)',
         '<div class="document-text"><p>[Map](https://example.org/a&#9;b)</p></div>'),
    33: ('[Map](https://example.org/a\\b)',
         '<div class="document-text"><p>[Map](https://example.org/a\\b)</p></div>'),
    34: ('[Map](https://example.org/a%0Ab)',
         '<div class="document-text"><p>[Map](https://example.org/a%0Ab)</p></div>'),
    35: ('[Write](mailto:office@example.org) [Call](tel:123)',
         '<div class="document-text"><p>[Write](mailto:office@example.org) [Call](tel:123)</p></div>'),
    36: ('https://example.org/ [Map](example.org)',
         '<div class="document-text"><p>https://example.org/ [Map](example.org)</p></div>'),
    37: ('[Glossary](/glossary/)',
         '<div class="document-text"><p><a href="/glossary/">Glossary</a></p></div>'),
    38: ('[Glossary](/glossary/extra/)',
         '<div class="document-text"><p>[Glossary](/glossary/extra/)</p></div>'),
    39: ('[Minutes](/documents/12345678-1234-4123-8123-123456789abc/)',
         '<div class="document-text"><p><a href="/documents/12345678-1234-4123-8123-123456789abc/">Minutes</a></p></div>'),
    40: ('[Private minutes](/documents/12345678-1234-4123-8123-123456789abc/)',
         '<div class="document-text"><p>Document unavailable</p></div>'),
    41: ('[Minutes](/documents/12345678-1234-4123-8123-123456789abc/)',
         '<div class="document-text"><p>Document unavailable</p></div>'),
    42: ('[How the Library works](/documents/12345678-1234-4123-8123-123456789abc/)',
         '<div class="document-text"><p><a href="/documents/12345678-1234-4123-8123-123456789abc/">How the Library works</a></p></div>'),
    43: ('[Land & sea](https://EXAMPLE.org/%7Emap?a=1&b=2#north)',
         '<div class="document-text"><p><a href="https://example.org/~map?a=1&amp;b=2#north" '
         'target="_blank" rel="noreferrer noopener" referrerpolicy="no-referrer" '
         'aria-label="Land &amp; sea (https://example.org/~map?a=1&amp;b=2#north). Opens in a new page.">'
         'Land &amp; sea (https://example.org/~map?a=1&amp;b=2#north)'
         '<svg class="pop-out-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
         '<path d="M10 5H4v15h15v-6M14 3h7v7M21 3 11 13"/></svg></a></p></div>'),
    44: ('[^3](https://example.org/)',
         '<div class="document-text"><p>[^3](https://example.org/)</p></div>'),
    45: ('[#3.2] Read **this**.\n§4 Follow.',
         '<div class="document-text"><p>[#3.2] Read <strong>this</strong>.&#10;§4 Follow.</p></div>'),
    46: ('<b>[Visit](https://example.org/)</b>',
         '<div class="document-text"><p>&lt;b&gt;[Visit](https://example.org/)&lt;/b&gt;</p></div>'),
    47: ('[#3.2] Read **this**.',
         '<p class="meta" id="clause-3.2">Clause “3.2”</p>\n    <div class="office-clause">Read **this**.</div>'),
    48: ('§A.2-3   Land & sea',
         '<p class="meta" id="clause-A.2-3">Clause “A.2-3”</p>\n    <div class="office-clause">Land &amp; sea</div>'),
    49: ('[#007] Keep 007.',
         '<p class="meta">Clause “007”</p>\n    <div class="office-clause">Keep 007.</div>'),
    50: ('North bank\nSouth bank',
         '<div class="office-clause">North bank\nSouth bank</div>'),
    51: ('\ufeff# Start',
         '<div class="document-text"><h2>Start</h2></div>'),
    52: ('Keep **this** [and *that*',
         '<div class="document-text"><p>Keep <strong>this</strong> [and *that*</p></div>'),
    53: ('[Café](https://example.org/caf%C3%A9%28a%29)',
         '<div class="document-text"><p><a href="https://example.org/caf%C3%A9%28a%29" '
         'target="_blank" rel="noreferrer noopener" referrerpolicy="no-referrer" '
         'aria-label="Café (https://example.org/caf%C3%A9%28a%29). Opens in a new page.">'
         'Café (https://example.org/caf%C3%A9%28a%29)'
         '<svg class="pop-out-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
         '<path d="M10 5H4v15h15v-6M14 3h7v7M21 3 11 13"/></svg></a></p></div>'),
    54: ('[Map](https://example.org/%20/b)',
         '<div class="document-text"><p><a href="https://example.org/%20/b" '
         'target="_blank" rel="noreferrer noopener" referrerpolicy="no-referrer" '
         'aria-label="Map (https://example.org/%20/b). Opens in a new page.">'
         'Map (https://example.org/%20/b)'
         '<svg class="pop-out-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
         '<path d="M10 5H4v15h15v-6M14 3h7v7M21 3 11 13"/></svg></a></p></div>'),
    55: ('[Map](https://example.org/%5C/b)',
         '<div class="document-text"><p>[Map](https://example.org/%5C/b)</p></div>'),
    56: ('[Map](https://example.org/%2e%2E/b)',
         '<div class="document-text"><p>[Map](https://example.org/%2e%2E/b)</p></div>'),
    57: ('![A [map](https://example.org/)](https://example.org/file)',
         '<div class="document-text"><p>![A [map](https://example.org/)](https://example.org/file)</p></div>'),
    58: ('One\n\n\nTwo',
         '<div class="document-text"><p>One</p>&#10;<p>Two</p></div>'),
    59: ('Keep \\*these* and **those**',
         '<div class="document-text"><p>Keep *these* and <strong>those</strong></p></div>'),
    60: ('First\\point',
         '<div class="document-text"><p>First\\point</p></div>'),
    61: ('C:\\2026',
         '<div class="document-text"><p>C:\\2026</p></div>'),
    62: ('5* and **bold**',
         '<div class="document-text"><p>5* and <strong>bold</strong></p></div>'),
    63: ('5* and **bold** \\!',
         '<div class="document-text"><p>5* and <strong>bold</strong> !</p></div>'),
    65: ('**5* is bold**',
         '<div class="document-text"><p><strong>5* is bold</strong></p></div>'),
    66: ('**2 * 3 = 6**',
         '<div class="document-text"><p><strong>2 * 3 = 6</strong></p></div>'),
    67: ('[Library guide](https://intevia.test/documents/12345678-1234-4123-8123-123456789abc/)',
         '<div class="document-text"><p><a href="/documents/12345678-1234-4123-8123-123456789abc/">Library guide</a></p></div>'),
}


@override_settings(ROOT_URLCONF=__name__, ALLOWED_HOSTS=["intevia.test"])
class DisplayTests(SimpleTestCase):
    def _examples(self, *numbers):
        for number in numbers:
            with self.subTest(example=f"E{number:02d}"):
                source, expected = _EXAMPLES[number]
                actual = _render(source, glossary_available=True)
                if number == 1:
                    actual = '<h1 class="page-title record-heading">Field notes</h1>' + actual
                self.assertEqual(actual, expected, f"Example E{number:02d} must keep its exact HTML.")

    def test_outline_and_breaks(self):
        """U5-TEXT-01. The six source levels, emphasis, opening mark and line breaks retain their ruled meaning."""
        self._examples(*range(1, 12), *range(16, 20), 51, 58, 62, 65, 66)
        for source in ("* word*", "*word *", "**\tword**", "**word\t**", "**end", "end**"):
            with self.subTest(source=source):
                expected = source.replace("\t", "&#9;")
                self.assertEqual(_render(source), f'<div class="document-text"><p>{expected}</p></div>',
                                 "A missing partner or space inside a delimiter must leave the stars visible.")
        self.assertEqual(_render("**start *end*"),
                         '<div class="document-text"><p>**start <em>end</em></p></div>',
                         "A mismatched run must be free to open a pair that closes at the end.")
        self.assertEqual(_render("\n\n"), '<div class="document-text">&#10;&#10;</div>',
                         "An all-break body must preserve every break exactly once.")

    def test_typed_numbering(self):
        """U5-TEXT-02. Literal numbers survive repeats, gaps and list changes without browser renumbering."""
        self._examples(12, 13, 14, 15)
        digits = "0" * 5000 + "42."
        self.assertIn('<li class="numbered"><span class="list-mark">' + digits + " </span>Keep</li>", _render(digits + " Keep"),
                      "A long item number is text and must not be converted to an integer.")

    def test_literal_forms(self):
        """U5-TEXT-03. Protected spans and escaped markers cannot activate apparent inner links or formatting."""
        self._examples(20, 21, 22, 23, 44, 45, 52, 57, 59, 60, 61, 63)
        for source, prefix in ((r"\! 5* and **bold**", "! "), (r"5\* and **bold**", "")):
            with self.subTest(source=source):
                self.assertEqual(_render(source),
                                 f'<div class="document-text"><p>{prefix}5* and <strong>bold</strong></p></div>',
                                 "An earlier escape or a literal star must leave the later bold word intact.")
        for punctuation in punctuation_marks:
            with self.subTest(punctuation=punctuation):
                expected = escape(punctuation).replace("|", "&#124;")
                self.assertEqual(_render("\\" + punctuation + " **Go**"),
                                 f'<div class="document-text"><p>{expected} <strong>Go</strong></p></div>',
                                 "An escape must free just one punctuation mark and preserve the next bold word.")
        for source in ("a\\ b", "a\\", "a\\é", "a\\—"):
            self.assertEqual(_render(source), f'<div class="document-text"><p>{source}</p></div>',
                             "A backslash without following ASCII punctuation must stay visible.")
        for source in ("[unclosed [Map](https://example.org/)", "![unfinished](**bold**",
                       "[x](https://example.org/" + "(" * 6000 + ")"):
            self.assertEqual(_render(source), '<div class="document-text"><p>' + source + '</p></div>',
                             "An unfinished reference must stay whole and inactive.")

    def test_text_escaping(self):
        """U5-TEXT-04. Text and labels are escaped once, including existing entity spellings."""
        self._examples(25, 43)
        self.assertEqual(_render('**A & "B"**'), '<div class="document-text"><p>'
                         '<strong>A &amp; &quot;B&quot;</strong></p></div>',
                         "Formatting must not disable escaping or turn one escape into two.")

    def test_raw_tag(self):
        """U5-TEXT-05. Author-supplied tags and apparent links in them never become live markup."""
        self._examples(24, 46)
        self.assertEqual(_render('<b title="note">**word**</b>'),
                         '<div class="document-text"><p>&lt;b title=&quot;note&quot;&gt;**word**&lt;/b&gt;</p></div>',
                         "A typed element and its contents must remain visible as text.")

    def test_web_profile(self):
        """U5-TEXT-06. Outside links show the address and icon and announce a new page without sending the referrer."""
        self._examples(26, 27, 28, 29, 31, 32, 33, 34, 35, 36, 53, 54, 55, 56)
        self.assertEqual(_render("[Read](https://example.org/a?q=%20)"),
                         '<div class="document-text"><p><a href="https://example.org/a?q=%20" '
                         'target="_blank" rel="noreferrer noopener" referrerpolicy="no-referrer" '
                         'aria-label="Read (https://example.org/a?q=%20). Opens in a new page.">'
                         'Read (https://example.org/a?q=%20)'
                         '<svg class="pop-out-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
                         '<path d="M10 5H4v15h15v-6M14 3h7v7M21 3 11 13"/></svg></a></p></div>',
                         "An encoded space must stay intact in the query and in the visible address.")
        self.assertIn('aria-label="Read &quot;this&quot; (https://example.org/). Opens in a new page."',
                      _render('[Read "this"](https://example.org/)'),
                      "Quotes in the label must stay inside the accessible name.")
        for raw in ("https://example.org/a%7f", "https://example.org/%zz", "https://example.org/a?q=%00",
                    "https://example.org/#%5c", "https://127.0.0.1/", "//example.org/a", "https://example.org:0/"):
            source = f"[Read]({raw})"
            self.assertEqual(_render(source), f'<div class="document-text"><p>{source}</p></div>',
                             "A rejected address must remain exactly as written.")

    def test_user_information(self):
        """U5-TEXT-07. A user-name part cannot turn a misleading destination into a clickable address."""
        self._examples(30)
        source = "[Evidence](https://example.org@other.example.org/report)"
        self.assertEqual(_render(source), f'<div class="document-text"><p>{source}</p></div>',
                         "A website name before the at sign must not be treated as the destination.")

    def test_named_routes(self):
        """U5-TEXT-08. A site address must resolve and reverse as an approved route with exact arguments."""
        self._examples(37, 38)
        self.assertEqual(_render("[Glossary](https://intevia.test/glossary/)", glossary_available=True),
                         _EXAMPLES[37][1], "An absolute local link must follow the internal admission rule.")
        self.assertNotIn("<a ", _render(_EXAMPLES[37][0]), "The Glossary requires an audience grant.")
        key = uuid4()
        for target in ("/documents/note/", "/documents/abc/", f"/documents/{key.hex}/",
                       f"/documents/{key}/edit/", f"/documents/{key}/v/0/", f"/documents/{key}/v/01/",
                       "/glossary/#term", "https://intevia.test/glossary/more/",
                       "https://alias.test/glossary/more/"):
            source = f"[Open]({target})"
            self.assertEqual(_render(source, site_origins=("https://alias.test",), glossary_available=True),
                             f'<div class="document-text"><p>{source}</p></div>',
                             "A lookalike, reserved word or unapproved action must stay plain text.")

    def test_link_audience(self):
        """U5-TEXT-09. Public text cannot borrow a signed-in author's access to label a private target."""
        reader = object()
        target = (UUID("12345678-1234-4123-8123-123456789abc"), None)
        for number in (39, 40, 41, 42, 67):
            source, expected = _EXAMPLES[number]
            grants = {target} if number in (39, 42, 67) else set()
            with self.subTest(example=number), patch.object(display, "admitted_document_links",
                                                           return_value=grants) as admission:
                actual = _render(source, credential=reader, public=number != 39)
                if number == 67:
                    self.assertNotIn("pop-out-icon", actual, "An INTEVIA document link must have no pop-out icon.")
                    self.assertNotIn("target=", actual, "An INTEVIA document link must stay on the same page.")
                self.assertEqual(actual, expected, "The label and key must reflect the intended audience.")
                self.assertEqual(admission.call_count, 1, "One document check must decide this reference.")
                self.assertEqual(admission.call_args.args, ({target},), "Check the exact referenced document.")
                self.assertIs(admission.call_args.kwargs["credential"], reader if number == 39 else None,
                              "A public preview must always ask as a signed-out visitor.")

    def test_link_ceiling(self):
        """U5-TEXT-10. The first 100 distinct targets share one check and repeats reuse the original grant."""
        keys = [UUID(int=i) for i in range(1, 102)]
        sources = [_reference(k) for k in keys]
        links = [sources[0]] + sources + [sources[0]]
        expected = {(k, None) for k in keys[:100]}
        with patch.object(display, "admitted_document_links", return_value=expected.copy()) as batch:
            html = _render(" ".join(links), public=False)
        self.assertEqual(batch.call_count, 1, "All references must be checked in one batch.")
        self.assertEqual(batch.call_args.args, (expected,), "Repeats must not displace a distinct target.")
        self.assertEqual(html.count("<a "), 102, "Both repeated references must keep their original grant.")
        self.assertIn(sources[-1], html, "Member text must keep target 101 in its original, inactive form.")

    def test_public_link_ceiling(self):
        """U5-TEXT-16. A public document hides the label and address of a new document past 100 distinct targets."""
        keys = [UUID(int=i) for i in range(1, 101)]
        extra = "[Private minutes](/documents/12345678-1234-4123-8123-123456789abc/v/7/)"
        source = " ".join([_reference(k) for k in keys] + [extra, _reference(keys[-1])])
        last = f'<a href="/documents/{keys[-1]}/">Read</a>'
        expected = ('<div class="document-text"><p>' + "Document unavailable " * 99
                    + f"{last} Document unavailable {last}</p></div>")
        with patch.object(display, "admitted_document_links", return_value={(keys[-1], None)}) as batch:
            html = _render(source, public=True, credential=object())
        self.assertEqual(batch.call_count, 1, "Public links must use one admission check.")
        self.assertEqual(batch.call_args.args, ({(key, None) for key in keys},),
                         "Target 101 must not enter the first hundred or displace a checked document.")
        self.assertIsNone(batch.call_args.kwargs["credential"], "A public page must ask anonymously.")
        self.assertEqual(html, expected,
                         "E64 must hide target 101 completely and keep the repeated hundredth link active.")

    def test_law_controls(self):
        """U5-TEXT-11. Existing law labels, clause anchors and literal prose stay on the law path."""
        for number in range(47, 51):
            with self.subTest(example=number):
                source, expected = _EXAMPLES[number]
                actual = render_to_string("core/components/law_text.html", {
                    "parts": law_text_parts(source), "linkable_clauses": number != 49,
                }).strip()
                self.assertEqual(actual, expected, "The existing law component must keep its exact clause fragment.")

    def test_span_limits(self):
        """U5-TEXT-12. Length limits act on the whole construct without truncating the surrounding words."""
        for marker, limit, tag in (("*", 4096, "em"), ("**", 4096, "strong")):
            word = "a" * limit
            self.assertIn(f"<{tag}>{word}</{tag}>", _render(marker + word + marker),
                          "Emphasis at the limit must still work.")
            long_span = marker + word + "b" + marker
            self.assertIn(long_span + " end", _render(long_span + " end"),
                          "An overlong span and following words must remain complete.")
        start = "https://example.org/"
        link = start + "a" * (2048 - len(start))
        label = "b" * 160
        self.assertIn("<a ", _render(f"[{label}]({link})"), "Both exact link limits must be inclusive.")
        for source in (f"[{label}x]({link})", f"[{label}]({link}x)"):
            self.assertEqual(_render(source), f'<div class="document-text"><p>{source}</p></div>',
                             "An overlong label or address must remain inactive and complete.")

    def test_editor_export_display_contract(self):
        """U5-TEXT-17. Each editor contract export has the prescribed server display for its stored grammar."""
        path = Path(__file__).parent / "fixtures" / "text_display" / "editor_contract_p2d6.json"
        cases = json.loads(path.read_text(encoding="utf-8"))
        public_targets = {(UUID(key), None) for key in cases["publicDocumentKeys"]}

        request_identity = object()

        def admitted(targets, *, credential):
            self.assertIsNone(credential, "Public rendering must make its admission check as a signed-out visitor.")
            return targets & public_targets

        with patch.object(display, "admitted_document_links", side_effect=admitted):
            for group, count in (("line", 46), ("writer", 210), ("controls", 5), ("walk", 2)):
                rows = cases[group]
                self.assertEqual(len(rows), count, f"The {group} group must include all {count} display cases.")
                names = {row["id"] for row in rows}
                self.assertEqual(len(names), count, f"Every {group} case needs a distinct name.")
                for row in rows:
                    with self.subTest(group=group, case=row["id"]):
                        actual = display.render_text(
                            row["markdown"], grammar=row["grammar"], public=True,
                            credential=request_identity, glossary_available=True,
                        )
                        self.assertEqual(actual, row["html"], f'Case {row["id"]} has a different server display.')

    def test_a_first_heading_that_repeats_the_title_is_left_out_of_the_page_alone(self):
        """Only a first line that is a heading with the title's own words is left out, and the document's text stays as it was."""
        def shown(content, title="How INTEVIA works"):
            document = dict(content=content, grammar=display.SIMPLE_MARKDOWN_1, audience="Members only")
            made = str(display.render_document(document, title=title))
            self.assertEqual(document["content"], content)
            return made
        for content in ("# How INTEVIA works\n\nBody", "\ufeff\r\n## how  intevia works\r\nBody"):
            self.assertNotIn("<h", shown(content))
            self.assertIn("Body", shown(content))
        for content in ("# How INTEVIA works today\n\nBody", "How INTEVIA works\n\nBody", "Body\n\n# How INTEVIA works", "# How INTEVIA works"):
            self.assertIn("INTEVIA works", shown(content))


class VersionDisplayTests(TransactionTestCase):
    def test_version_grammar(self):
        """U5-TEXT-13. Each exact version binds the grammar used by preview and the admitted reader."""
        lo, author = laws.ordinary_birth()
        args = publishing._args(lo, author)
        content = "\n".join(("**A & B**", _EXAMPLES[62][0], _EXAMPLES[63][0]))
        draft = replace(publishing._draft(), content=content)
        first = docs.document(**args, action="add", draft=draft)
        publishing._confirm(args, first, uuid4())
        second = publishing._add(args, first)
        publishing._confirm(args, second, uuid4())
        for saved in (first, second):
            with self.subTest(version=saved.version_number):
                detail = models.LibraryDocumentVersion.objects.get(pk=saved.version_id)
                self.assertEqual((detail.grammar, saved.grammar), ("simple Markdown 1", "simple Markdown 1"),
                                 "The saved version and the author's preview must name the same format.")
                self.assertEqual(detail.compute_digest(), saved.digest,
                                 "The digest must match the stored words and format.")
                detail.grammar = "unknown"
                self.assertNotEqual(detail.compute_digest(), saved.digest,
                                    "Changing the format alone must change the exact version digest.")
                row = reads.read_document(document_key=saved.document_key, credential=author.credential,
                                          version_number=saved.version_number)
                self.assertIsNotNone(row, "Both published versions must still be readable.")
                self.assertEqual(row.get("grammar"), saved.grammar, "The reader needs this version's grammar.")
                preview = display.render_text(saved.draft.content, grammar=saved.grammar, public=False)
                actual = display.render_document(row, credential=author.credential)
                self.assertEqual(actual, preview, "The preview and exact read must agree.")
                self.assertIn("<strong>A &amp; B</strong>", actual, "The stored grammar must select its renderer.")
                self.assertIn("5* and <strong>bold</strong>&#10;5* and <strong>bold</strong> !", actual,
                              "Both saved lines must keep their bold words on preview and fresh read.")
                self.assertEqual(actual.count("Correction."), int(saved == second),
                                 "The two addresses must keep their own text.")
                with patch.object(display.logging, "getLogger") as logger:
                    unknown = display.render_document(dict(row, grammar="unknown"))
                self.assertTrue(logger.return_value.warning.called, "An unsupported format needs a console cause.")
                self.assertNotIn("<strong>", unknown, "An unknown grammar must never borrow the current display.")
                self.assertIn("**A &amp; B**", unknown, "An unknown grammar must retain escaped, readable text.")

    def test_grammar_guard(self):
        """U5-TEXT-14. The database requires the current grammar on insert and prevents later changes."""
        lo, author = laws.ordinary_birth()
        saved = publishing._add(publishing._args(lo, author))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT is_nullable, column_default
                  FROM information_schema.columns
                 WHERE table_schema='public' AND table_name='core_librarydocumentversion'
                   AND column_name='grammar'
            """)
            column = cursor.fetchone()
        self.assertIsNotNone(column, "The grammar must be a real column on the exact version detail.")
        self.assertEqual(column[0], "NO", "Every version must have a grammar.")
        self.assertIn("simple Markdown 1", column[1] or "", "A direct insert must have the same default.")
        for value in (None, "", "another format"):
            with self.subTest(grammar=value):
                with self.assertRaises(IntegrityError, msg="An unsupported stored grammar must fail.") as refused:
                    with transaction.atomic(), connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO public.core_librarydocumentversion
                                (version_id, document_id, title, author_credit, source, digest, grammar)
                            SELECT version_id, document_id, title, author_credit, source, digest, %s
                              FROM public.core_librarydocumentversion WHERE version_id=%s
                        """, [value, saved.version_id])
                self.assertEqual(refused.exception.__cause__.diag.message_primary,
                                 "LIBRARY_DOCUMENT_GRAMMAR_REQUIRED",
                                 "The format check itself must refuse the insert before a duplicate key can.")
        with self.assertRaises(IntegrityError, msg="A saved version's format must never be rewritten.") as refused:
            with transaction.atomic():
                models.LibraryDocumentVersion.objects.filter(pk=saved.version_id).update(grammar="another format")
        self.assertEqual(refused.exception.__cause__.diag.message_primary, "LIBRARY_DOCUMENT_DETAIL_IMMUTABLE",
                         "The immutable detail must protect the grammar.")

    def test_link_batch(self):
        """U5-TEXT-15. One publication query admits exact targets without fetching target words or counts."""
        lo, owner = laws.ordinary_birth()
        foreign, holder = laws.ordinary_birth()
        args = publishing._args(lo, owner)
        first = publishing._add(args)
        publishing._confirm(args, first, uuid4())
        draft = publishing._add(args, first)
        other_args = publishing._args(foreign, holder)
        other = publishing._add(other_args)
        publishing._confirm(other_args, other, uuid4())
        key = first.document_key
        targets = {(key, None), (key, first.version_number), (key, draft.version_number),
                   (other.document_key, None), (uuid4(), None)}
        queries = []

        def observe(execute, sql, params, many, context):
            queries.append(sql.lower().replace('"', ''))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            grants = reads.admitted_document_links(targets, credential=owner.credential)
        self.assertEqual(grants, {(key, None), (key, first.version_number)},
                         "The latest and earlier published address must agree while the correction is private.")
        self.assertEqual(sum("lib_document_publication_complete" in sql for sql in queries), 1,
                         "A single publication decision must cover the entire set of references.")
        self.assertFalse(any(word in sql for sql in queries
                             for word in (".content", ".title", "core_librarydocumentviewcount")),
                         "Checking links must not load document bodies, titles or view totals.")
        self.assertEqual(reads.admitted_document_links(targets), set(),
                         "A visitor must receive no grant for either private Library.")
        self.assertEqual(reads.admitted_document_links(targets, credential=holder.credential),
                         {(other.document_key, None)}, "The next reader must get an independent decision.")
        with override_settings(ROOT_URLCONF=__name__):
            text = " ".join((_reference(key, first.version_number), _reference(key, draft.version_number),
                             _reference(other.document_key)))
            member = _render(text, credential=owner.credential, public=False)
            public = _render(text, credential=owner.credential, public=True)
        self.assertEqual(member.count("<a "), 1, "The member can follow just the published version.")
        self.assertEqual(member.count("Document unavailable"), 2, "Both denied references must look the same.")
        self.assertNotIn(str(other.document_key), member, "The foreign key must not reach the reader.")
        self.assertEqual(public, '<div class="document-text"><p>Document unavailable Document unavailable '
                         'Document unavailable</p></div>', "Public text must never use a member's private grant.")


class EditorWalkIsolationTests(SimpleTestCase):
    @override_settings(INTEVIA_EDITOR_WALK=False, DEBUG=False)
    def test_walk_page_and_fixtures_are_unreachable(self):
        """U5-TEXT-18. The live resolver has no editor walk and the disabled walk serves no fixture bytes."""
        from django.core.management import get_commands
        from tools import editor_walk_urls as walk

        prefix = "/__walk__/editor/"
        self.assertNotIn("run_editor_walk", get_commands(), "The product must not expose the local walk starter.")
        paths = ("", "line.json", "writer.json", "additional.json", "display.json", "run.js", "cases.js", "render/",
                 "identity.json", "engine/text_editor_dialogs.js")
        for suffix in paths:
            with self.subTest(live=suffix), self.assertRaises(Resolver404, msg="The live site must have no walk route."):
                resolve(prefix + suffix)
        self.assertEqual(walk.walk_patterns(), [], "A disabled walk must register no routes.")
        with override_settings(INTEVIA_EDITOR_WALK=True):
            active = tuple(walk.walk_patterns())
            with override_settings(ROOT_URLCONF=active, MIDDLEWARE=[], ALLOWED_HOSTS=["testserver"]):
                self.assertContains(self.client.get(prefix), "Library editor walk")
                rendered = self.client.post(prefix + "render/",
                                            {"source": "[Term](https://intevia.test/glossary/)", "grammar": "simple Markdown 1"},
                                            content_type="application/json")
                self.assertEqual(rendered.json()["html"], '<div class="document-text"><p><a href="/glossary/">Term</a></p></div>',
                                 "The walk must treat the display contract's own website as an internal link.")
                self.assertIn("pairs", self.client.get(prefix + "writer.json").json(),
                              "The positive walk control must serve the actual case data.")
        with override_settings(ROOT_URLCONF=active, MIDDLEWARE=[], ALLOWED_HOSTS=["testserver"]):
            for suffix in paths:
                with self.subTest(disabled=suffix):
                    response = (self.client.post(prefix + suffix, {}, content_type="application/json")
                                if suffix == "render/" else self.client.get(prefix + suffix))
                    self.assertEqual(response.status_code, 404, "Even a retained walk route must refuse this request.")
