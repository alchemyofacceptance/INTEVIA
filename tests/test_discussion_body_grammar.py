"""Witness the per-version form and leave the stored vote words untouched."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.template import Context, Template
from django.template.defaultfilters import linebreaks
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from core import removal_press
from tests import test_discussion_posts as post_fixtures, test_removal_press as press
from core.templatetags.discussion_text import post_text, post_quote
from src.intevia.services import cq, cq_reads, discussion, discussion_posts as posts
from src.intevia.services.text_display import SIMPLE_MARKDOWN_1
from tests import test_board_discussion_count as count
from tests.test_text_display import urlpatterns  # exact reader-route fixture


@override_settings(ROOT_URLCONF=__name__, ALLOWED_HOSTS=["testserver"], LIBRARY_SITE_ORIGINS=[])
class DiscussionDisplayTests(SimpleTestCase):
    def test_plain_keeps_legacy_markup(self):
        """The old rendering is precisely linebreaks, with no Markdown interpretation."""
        words = "# Heading\n**star** &\n\n<tag>\n\n- list"
        self.assertEqual(post_text({}, words), linebreaks(words, autoescape=True))
        self.assertNotIn("<strong>", post_text({}, words))
        self.assertIn("<strong>star</strong>", post_text({}, words, SIMPLE_MARKDOWN_1))

    def test_shared_display_refuses_script_and_unadmitted_document(self):
        """Admitted reader and full/folded quote never expose a refused document token."""
        key = uuid4()
        words = ("Intro " * 40 + f"[Private title](/documents/{key}/)\n"
                 "<script>alert(1)</script> <img src=x onerror=alert(1)> [Bad](javascript:alert)")
        user = SimpleNamespace(is_authenticated=True)
        context = {"request": SimpleNamespace(user=user)}
        with patch("src.intevia.services.text_display.admitted_document_links", return_value=set()) as grant:
            shown = post_text(context, words, SIMPLE_MARKDOWN_1)
            quote = post_quote(context, words, SIMPLE_MARKDOWN_1)
        self.assertNotIn("<script>", shown)
        self.assertNotIn("<img", shown)
        self.assertNotIn('href="javascript:', shown)
        self.assertNotIn(str(key), shown)
        self.assertNotIn("Private title", shown)
        self.assertNotIn(str(key), quote["preview"])
        self.assertEqual(quote["full"], shown)
        self.assertTrue(quote["preview"])
        grant.assert_called_with({(key, None)}, credential=user)

    def test_post_template_reads_the_quoted_versions_grammar(self):
        """A plain reply to a formatted opening renders the two independently."""
        template = Template('{% include "core/components/discussion_post.html" %}')
        post = {"markdown": "**literal**", "grammar": "plain", "quoted_markdown": "**quoted**",
                "quoted_grammar": SIMPLE_MARKDOWN_1, "version_number": 1, "quoted_version_number": 1}
        html = template.render(Context({"post": post}))
        self.assertIn("<strong>quoted</strong>", html)
        self.assertIn("**literal**", html)


@override_settings(ALLOWED_HOSTS=["testserver"])
class DiscussionGrammarVoteTests(TransactionTestCase):
    board = count.BoardDiscussionCountTests.board
    answer = count.BoardDiscussionCountTests.answer
    close = count.BoardDiscussionCountTests.close
    results = count.BoardDiscussionCountTests.results

    def vote_on(self, grammar):
        lo, scope, people, board = self.board(clarity_on=False, size=3)
        scope = dict(scope, circle_uuid=board.circle_uuid)
        discussion.ensure_board(**scope, request_uuid=uuid4())
        category = next(c["category_uuid"] for c in discussion.board_categories(**scope)["categories"]
                        if c["functional_code"] == "DISCUSSION")
        journey = dict(scope, thread_uuid=uuid4())
        words = "# Plan\n**Open** on Saturdays\n- Key"
        topic = posts.start_topic(**journey, category_uuid=category, request_uuid=uuid4(), post_uuid=uuid4(),
                                  title="Fennimere Meadow Trust", markdown=words, topic_type="SUGGESTION",
                                  grammar=grammar)
        def stored():
            return discussion._rows("""SELECT b.markdown, v.body_fingerprint,
                public.discp_body_fingerprint(b.fingerprint_key,b.markdown) AS checked,
                a.payload->>'body_grammar' AS marker
                FROM public.core_discpostversion v JOIN public.core_discbody b USING(version_uuid)
                JOIN public.core_discpostact a USING(act_uuid) WHERE v.version_uuid=%s""", [topic["version"]])[0]
        before = stored()
        self.assertEqual(before["markdown"], words)
        self.assertEqual(before["body_fingerprint"], before["checked"])
        self.assertEqual(before["marker"], None if grammar == "plain" else grammar)
        opening = posts.read_thread(**journey)["posts"][0]
        self.assertEqual((opening["markdown"], opening["grammar"]), (words, grammar))
        cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"])
        cq.mark_prepared(**journey, request_uuid=uuid4())
        ballot = cq_reads.vote_status(**journey)["ballot"]
        frozen, = discussion._rows("SELECT facts FROM public.core_cqact WHERE act_uuid=%s", [ballot])
        self.assertEqual(frozen["facts"]["version"], str(topic["version"]))
        self.assertEqual(frozen["facts"]["wording_fingerprint"], before["body_fingerprint"])
        panel = cq.board_topic_vote(**journey)
        self.assertEqual((panel["markdown"], panel["grammar"]), (words, grammar))
        self.answer(journey, ballot, people, ["QUALIFIED"] * 3)
        self.close(journey, ballot)
        result, = self.results(journey)
        detail = cq_reads.result_post(**journey, result_uuid=result["act_uuid"], detail=True)
        self.assertEqual((detail["wording"], detail["wording_grammar"]), (words, grammar))
        self.assertEqual(stored(), before)
        history = posts.post_history(**scope, post_uuid=topic["post"])
        self.assertEqual((history[0]["markdown"], history[0]["grammar"]), (words, grammar))
        self.assertEqual(post_text({}, opening["markdown"], opening["grammar"]),
                         post_text({}, detail["wording"], detail["wording_grammar"]))

    def test_plain_vote(self):
        """One three-trustee ordinary vote proves legacy literal text stays fixed."""
        self.vote_on("plain")

    def test_markdown_vote(self):
        """One three-trustee ordinary vote proves the stored source stays fixed, not HTML."""
        self.vote_on(SIMPLE_MARKDOWN_1)



class DiscussionGrammarRemovalTests(TransactionTestCase):
    setUp = press.RemovalPressTests.setUp
    ready = press.RemovalPressTests.ready
    granted = press.RemovalPressTests.granted
    leave = press.RemovalPressTests.leave

    def test_removing_a_name_does_not_reinterpret_the_two_forms(self):
        """One real removal press severs the byline of two retained posts."""
        writer = post_fixtures.DiscussionPostTests()
        board = writer.board(self.organisation, self.asker)
        reader = writer.read_args(board) | {"credential": self.privacy.credential}
        made = [writer.start(board, markdown="**Words stay**", grammar=grammar)
                for grammar in ("plain", SIMPLE_MARKDOWN_1)]
        before = [posts.read_thread(**reader, thread_uuid=item["thread"])["posts"][0] for item in made]
        self.assertTrue(all(row["author_name"] != "Former member" for row in before))
        checks = self.granted()
        self.leave()
        removal_press.carry_out(self.privacy, self.request, **checks)
        after = [posts.read_thread(**reader, thread_uuid=item["thread"])["posts"][0] for item in made]
        for old, new in zip(before, after, strict=True):
            self.assertEqual(new["author_name"], "Former member")
            self.assertEqual((new["markdown"], new["grammar"]), (old["markdown"], old["grammar"]))
