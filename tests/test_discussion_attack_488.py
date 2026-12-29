"""Direction 488, part 3: the Advisor's attack on what a post can show. No database: a visitor who is not signed in.

A signed-in reader's links go through the Library's own admission, which its tests hold.
"""
import re

from django.template import Context, Template
from django.test import SimpleTestCase

from core.templatetags import discussion_text
from src.intevia.services.text_display import SIMPLE_MARKDOWN_1

ATTACKS = (
    '<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '[x](javascript:alert(1))', '[x](JaVaScRiPt:alert(1))',
    '[x](data:text/html,<script>alert(1)</script>)', '[x](https://evil.example/" onmouseover="alert(1))',
    '![a](x" onerror="alert(1))', '<a href="javascript:alert(1)">x</a>', '**<svg/onload=alert(1)>**', '# <iframe src=//evil>',
    '[x](vbscript:msgbox(1))', '[<script>x</script>](https://example.org)', '`<script>`', '> <script>q</script>',
    '- <b onclick=x>li</b>', '[x]( javascript:alert(1))', '[x](\tjavascript:alert(1))', '[x](//evil.example)',
    '<style>*{display:none}</style>', '<!-- --><script>1</script>', '[x][y]\n\n[y]: javascript:alert(1)',
)
MAY_STAND = {"p", "br", "strong", "em", "ul", "ol", "li", "h2", "h3", "h4", "h5", "h6", "blockquote", "a", "span", "div"}


class APostRunsNothingTests(SimpleTestCase):
    def test_no_tag_of_the_author_and_no_address_that_runs(self):
        for grammar in (SIMPLE_MARKDOWN_1, "plain", "", None):
            for words in ATTACKS:
                shown = [str(discussion_text.post_text({}, words, grammar)),
                         *(str(part) for part in discussion_text.post_quote({}, words * 30, grammar).values())]
                for out in shown:
                    with self.subTest(grammar=grammar, words=words):
                        self.assertLessEqual(set(re.findall(r"<\s*([a-zA-Z][a-zA-Z0-9]*)", out)), MAY_STAND)
                        self.assertIsNone(re.search(r"<[^>]*\son\w+\s*=", out))
                        for address in re.findall(r'href="([^"]*)"', out):
                            self.assertRegex(address, r"^(https?://|/(?!/)|#)")


class AnOldPostShowsAsItDidTests(SimpleTestCase):
    """A post with no marker is plain, and plain is shown by the same function as before the toolbar."""

    def test_plain_is_the_old_display_to_the_letter(self):
        before = Template("{{ words|linebreaks }}")
        for words in ("# Not a heading\n**not bold** and [not](a link)", "one\ntwo\n\nthree", "5 < 6 & 7 > 2",
                      "  kept  spaces ", "", *ATTACKS):
            for grammar in ("plain", "", None, "another grammar"):
                with self.subTest(words=words, grammar=grammar):
                    self.assertEqual(str(discussion_text.post_text({}, words, grammar)),
                                     before.render(Context({"words": words})))
