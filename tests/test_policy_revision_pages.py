"""Box 12a. The exact law, payment citation, draft receipt and drafter's declaration."""

from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core.models import LibraryResourceVersion
from src.intevia.services import cq, law_acts, library_laws, library_policy
from tests import cq_authority_support as boards, cq_settings_support as ballots
from tests import test_cq_clarity as clarity, test_law_acts as laws
from tests.office_record_support import a1_adopt_policy
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS, activate_trustees


FIRST_TEXT = "[#approval] The Treasurer approves ordinary payments."
SECOND_TEXT = "When the Treasurer office is vacant, the Board approves ordinary payments."
PAYMENT = "Approve the £84 community room repair."


def hidden_fields(response):
    """Take the hidden values from the rendered Policy form, including its CSRF token."""
    page = Markup(response.content.decode())
    form, = page.select("form", id="policy-form")
    return {node["attrs"]["name"]: node["attrs"]["value"]
            for node in page.select("input", within=form, type="hidden")}


def board_result(case, *, publication=False, first_text=FIRST_TEXT, board_size=3, prepared_board=None):
    """Adopt v1 before Board activation, then settle one real, Clarity-off motion."""
    if prepared_board is None:
        prepared_board = boards.ordinary(board_size, board=True)
    owner, scope, trustees, board = prepared_board
    founder, officer = trustees[:2]
    ref = "repair-duties-" + uuid4().hex
    first, binding, adopted = a1_adopt_policy(owner, founder, ref, first_text)
    case.assertEqual(adopted.status, "ADOPT", "The film's predecessor must already govern.")
    activate_trustees(scope, board)
    boards.appoint_board_coordinator(owner, board, founder, officer)
    local = dict(scope, circle_uuid=board.circle_uuid, credential=officer.credential)
    attachment = None
    if publication:
        other = "another-policy-" + uuid4().hex
        work = library_policy.draft_policy(**scope, resource_reference=other, content="Another policy.",
            authors=[founder.identity_id], declare_own_authorship=True, request_uuid=uuid4())
        attachment = dict(kind="PUBLISH_POLICY", spec=dict(organism=str(owner.organism_id), resource=other,
                          version=work.version_number), text=work.content)
    words = "Publish the other Policy." if publication else PAYMENT
    journey, _, topic = clarity.CQClarityTests.topic(case, local, title=words, markdown=words)
    cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"], attachment=attachment)
    ballot = ballots.open_motion(journey, topic["version"], trustees)
    result = ballots.settle(journey, ballot, trustees)
    case.assertEqual(result["count"]["kind"], "QUALIFIED", "This control needs a carried Board decision.")
    if publication:
        case.assertEqual(result.get("disposition"), "APPLIED", "The negative control must have a real attached publication.")
    link = reverse("discussion_result", args=(owner.organism_id, board.circle_uuid, topic["thread"], result["post_uuid"]))
    return owner, founder, first, binding, ref, link, result["post_uuid"]


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS, INTEVIA_TIMED_EVENTS_WAKE=False)
class PolicyRevisionTests(TransactionTestCase):
    """Each witness uses the shortest lawful route to the particular state it exercises."""

    def test_legacy_save_resolves_only_the_existing_exact_receipt(self):
        """L03. A signed pre-cutover request may recover its draft, never create one."""
        from uuid import UUID
        from django.core import signing
        from django.test import RequestFactory
        from core.discussion_forms import FORM_SALT, issue_form

        owner, writer, first, binding, ref, link, result = board_result(self)
        org = owner.organism_id
        scope = dict(credential=writer.credential, organism_uuid=org)
        client = signed_in(writer)
        old = reverse("policy_revise", args=(org, binding, 1))
        request = RequestFactory().get(old)
        request.user, request.session = writer.credential, client.session
        signed = issue_form(request, "revise_policy", org, binding, thread=1, confirmation={
            "predecessor": first.pk, "authors": [str(writer.identity_id)], "reference": ref, "payment": link})
        submit = dict(review=signed, action="save", text_0=SECOND_TEXT)
        target = reverse("policy_suggestion", args=(org,)) + "?policy=" + str(binding)
        self.assertRedirects(client.get(old), target, fetch_redirect_response=False)
        self.assertNotContains(client.get(target), 'name="payment"')
        versions = LibraryResourceVersion.objects.filter(resource=first.resource)
        refused = client.post(old, submit)
        self.assertContains(refused, "This revision form has been retired.", status_code=409)
        self.assertEqual(versions.count(), 1, "A signed but unspent save must stay read-only.")
        # Create the exact pre-cutover service evidence, independent of the retired page.
        second = library_policy.draft_policy(**scope, resource_reference=ref,
            content=f"[#approval] {SECOND_TEXT}\n[#payment-result] {result}", authors=[writer.identity_id],
            predecessor_version_id=first.pk, request_uuid=UUID(signing.loads(signed, salt=FORM_SALT)["request"]))
        receipt = reverse("policy_draft_receipt", args=(org, ref, 2))
        self.assertRedirects(client.post(old, submit), receipt, status_code=303, fetch_redirect_response=False)
        self.assertContains(client.get(receipt), "Version 2 is a draft. Version 1 still governs.")
        self.assertEqual(client.post(old, submit | {"text_0": "Other words"}).status_code, 409)
        with self.assertRaises(library_policy.PolicyRefused) as denied:
            library_policy.draft_policy(**scope, resource_reference=ref, content=SECOND_TEXT, authors=[writer.identity_id],
                predecessor_version_id=first.pk, request_uuid=uuid4())
        self.assertEqual(denied.exception.code, "LIB_STALE_HEAD")
        self.assertEqual(versions.count(), 2)
        law, status = library_laws.our_law_version(**scope, binding=binding, version_number=1)
        self.assertEqual((status, law["content"], second.predecessor_id), ("In force now", FIRST_TEXT, first.pk))

    def test_old_bookmark_keeps_unseated_reader_out(self):
        """An old revision link cannot reveal a withheld draft or create another version."""
        owner, writer, first, binding, _, _, _ = board_result(self)
        member = laws.add_member(owner)
        client = signed_in(member)
        old = reverse("policy_revise", args=(owner.organism_id, binding, 1))
        self.assertNotContains(client.get(reverse("organisation_law_version", args=(owner.organism_id, binding, 1))),
                               "Suggest a Policy revision")
        read = "Opening this page changed nothing."
        for reply, effect in ((client.get(old), read), (client.post(old, {"action": "save"}), "This request changed nothing."),
                              (client.get(reverse("policy_revise", args=(owner.organism_id, uuid4(), 1))), read)):
            self.assertContains(reply, "INTEVIA could not open this page. To protect privacy, INTEVIA does not say "
                                "whether the page exists or who can read it. " + effect, status_code=404,
                                msg_prefix="Retired revision forms must report only the confirmed effect.")
        self.assertEqual(LibraryResourceVersion.objects.filter(resource=first.resource).count(), 1,
                         "A refused revision must leave the version count unchanged.")

    def test_attached_result_cannot_supply_a_historical_payment_citation(self):
        from django.urls import resolve
        from src.intevia.services import discussion, policy_work

        owner, writer, first, _, _, link, result = board_result(self, publication=True)
        self.assertContains(signed_in(writer).get(link), "Publish the other Policy.")
        where = resolve(link).kwargs
        with self.assertRaises(discussion.DiscussionUnavailable):
            policy_work.payment_citation(writer.credential, owner.organism_id, where["circle"], where["thread"], result)
        self.assertEqual(LibraryResourceVersion.objects.filter(resource=first.resource).count(), 1)

    def test_drafter_explicit_declaration_and_private_receipt(self):
        """L04-own. Protect credit and access, roll back refusal and record one timed claim on replay."""
        org, drafter = laws.ordinary_birth()
        prior = laws.add_member(org)
        ref = "declaration-" + uuid4().hex
        scope = dict(credential=drafter.credential, organism_uuid=org.organism_id)
        first = library_policy.draft_policy(**scope, resource_reference=ref, content=FIRST_TEXT,
            authors=[prior.identity_id], request_uuid=uuid4())
        library_policy.declare_authorship(credential=prior.credential, version_id=first.pk,
            content_sha256=library_policy._meta(first.pk)["content_sha256"], authors=[prior.identity_id], affirm=True)
        library_policy.publish_policy(**scope, version_id=first.pk, request_uuid=uuid4())
        proposal = law_acts.LawProposal(organism=org.organism_id, resource=ref, proposal=uuid4(),
            operation="ADOPT", intent="ADOPT", law_class="POLICY", version=1)
        self.assertEqual(law_acts.OrganismLawService().adopt_law(laws.command(drafter, proposal)).status, "ADOPT")
        second = library_policy.draft_policy(**scope, resource_reference=ref, content="[#approval] " + SECOND_TEXT,
            authors=[prior.identity_id, drafter.identity_id], predecessor_version_id=first.pk, request_uuid=uuid4())
        url = reverse("policy_draft_receipt", args=(org.organism_id, ref, 2))
        self.assertContains(signed_in(prior).get(url), "INTEVIA could not open this page. To protect privacy, INTEVIA does not say whether the page exists or who can read it. Opening this page changed nothing.", status_code=404)
        client = signed_in(drafter)
        page = client.get(url)
        self.assertContains(page, "Carried from version 1")
        self.assertContains(page, "Clause “approval”")
        self.assertNotContains(page, "[#approval]")
        fields = hidden_fields(page)
        claim_sql = ("SELECT recorded_at FROM public.core_libauthorclaim WHERE version_id=%s AND author_id=%s "
                     "AND inherited_from IS NULL")
        params = [second.pk, drafter.pk]
        absent = client.post(url, fields)
        self.assertEqual(library_policy._rows(claim_sql, params), [], "Missing affirmation must record zero own claims.")
        self.assertContains(absent, "Correct the form below and submit it again.", status_code=400)
        declare = library_policy.declare_authorship

        def refuse_after_claim(**values):
            declare(**values)
            self.assertEqual(len(library_policy._rows(claim_sql, params)), 1,
                             "The refusal must follow an actual claim inside the page transaction.")
            raise library_policy.PolicyRefused("Withheld declaration detail")

        with patch.object(library_policy, "declare_authorship", side_effect=refuse_after_claim) as attempted:
            refused = client.post(url, fields | {"affirm": "yes"})
            attempted.assert_called_once()
        self.assertEqual(library_policy._rows(claim_sql, params), [],
                         "The page must roll back the claim before reporting no change.")
        self.assertContains(refused, "This request changed nothing.", count=1, status_code=404,
                            msg_prefix="The refused declaration must report its confirmed rollback.")
        for text in ("Opening this page changed nothing.", "Withheld declaration detail", SECOND_TEXT):
            self.assertNotContains(refused, text, status_code=404,
                                   msg_prefix="A private refusal must withhold the draft and its cause.")
        with patch.object(library_policy, "declare_authorship", side_effect=DatabaseError) as uncertain:
            unknown = client.post(url, fields | {"affirm": "yes"})
            uncertain.assert_called_once()
        self.assertContains(unknown, "Your declaration may already be recorded.", status_code=503,
                            msg_prefix="An unconfirmed write must retain the uncertainty warning.")
        self.assertNotContains(unknown, "changed nothing.", status_code=503,
                               msg_prefix="A failed confirmation cannot prove an unchanged record.")
        for _ in range(2):
            posted = client.post(url, fields | {"affirm": "yes"})
            self.assertEqual((posted.status_code, posted.get("Location")), (303, url))
        claim, = library_policy._rows(claim_sql, params)
        page = client.get(url)
        self.assertContains(page, "Declaration recorded")
        self.assertContains(page, library_policy.AUTHOR_DECLARATION)
        self.assertContains(page, claim["recorded_at"].strftime("%H:%M") + " UTC")
        self.assertNotContains(page, 'name="affirm"')
        carried, = library_policy._rows("SELECT inherited_from FROM public.core_libauthorclaim WHERE version_id=%s "
                                        "AND author_id=%s", [second.pk, prior.pk])
        original, = library_policy._rows("SELECT claim_uuid FROM public.core_libauthorclaim WHERE version_id=%s", [first.pk])
        self.assertEqual(carried["inherited_from"], original["claim_uuid"])

    def test_payment_citation_in_words_on_receipt_and_governing_law(self):
        """L03-word. Both real pages release this payment only under the viewer’s current result grant."""
        from django.utils.dateparse import parse_datetime
        from src.intevia.services import cq_reads, discussion_posts

        org, scope, trustees, board = boards.ordinary(3, board=True)
        drafter, coordinator = trustees[:2]
        ref = "cited-repair-" + uuid4().hex
        first, binding, adopted = a1_adopt_policy(org, drafter, ref, FIRST_TEXT)
        self.assertEqual(adopted.status, "ADOPT")
        # The person seated acts for the Board once they are its Chair, not before (ruling XC3).
        boards.appoint_board_chairs(org, drafter, coordinator)
        activate_trustees(scope, board)
        boards.appoint_board_coordinator(org, board, drafter, coordinator)
        local = scope | dict(credential=coordinator.credential, circle_uuid=board.circle_uuid)
        self.topic_category_ids = {}

        def vote(title, attachment=None):
            """Reach a recorded result through the landed Clarity-off Board route."""
            journey, category, topic = clarity.CQClarityTests.topic(self, local, title=title, markdown=title)
            cq.put_forward(**journey, request_uuid=uuid4(), version_uuid=topic["version"], attachment=attachment)
            ballot = ballots.open_motion(journey, topic["version"], trustees)
            result = ballots.settle(journey, ballot, trustees)
            self.assertEqual(result["count"]["kind"], "QUALIFIED")
            if attachment:
                self.assertEqual(result.get("disposition"), "APPLIED")
            return journey, category, topic, result

        journey, category, topic, settled = vote(PAYMENT)
        result_id = settled["post_uuid"]
        result = cq_reads.result_post(**journey, result_uuid=result_id, governance_only=True, detail=True)
        link = reverse("discussion_result", args=(org.organism_id, board.circle_uuid, topic["thread"], result_id))
        text = FIRST_TEXT + "\n[#payment-result] " + str(result_id)
        second = library_policy.draft_policy(**scope, resource_reference=ref, content=text,
            authors=[drafter.identity_id], declare_own_authorship=True, predecessor_version_id=first.pk, request_uuid=uuid4())
        client = signed_in(drafter)

        def check_page(url):
            """Hide and restore the real result while the same reader keeps the enclosing page."""
            def citation(response):
                """Read the labelled paragraph within the law card; exclude attributes from visible text."""
                self.assertEqual(response.status_code, 200)
                page = Markup(response.content.decode())
                card, = page.select("article", classes=("office-provision",))
                paragraphs = page.select("p", within=card)
                label, = [i for i, node in enumerate(paragraphs) if node["text"] == "Payment decision cited"]
                self.assertNotIn(str(result_id), page.select("main")[0]["text"])
                return page, paragraphs[label + 1]

            visible, row = citation(client.get(url))
            self.assertIn(PAYMENT, row["text"], "Show the payment’s decided wording in the cited clause.")
            self.assertIn(result["deciding_body"]["full_name"], row["text"])
            stamp, = visible.select("time", within=row)
            self.assertEqual(parse_datetime(stamp["attrs"]["datetime"]), result["recorded_at"])
            anchor, = visible.select("a", within=row)
            self.assertEqual((anchor["text"], anchor["attrs"]["href"]), ("View vote result", link))
            hide = dict(**journey, category_uuid=category, post_uuid=topic["post"], as_coordinator=True)
            discussion_posts.set_post_hidden(**hide, hidden=True, request_uuid=uuid4())
            self.assertEqual(client.get(link).status_code, 404, "The independent result must really be withheld.")
            refused = client.get(url)
            private, row = citation(refused)
            self.assertEqual(row["text"], "This payment decision is unavailable to you.")
            self.assertFalse(private.select("time", within=row))
            self.assertFalse(private.select("a", within=row))
            self.assertNotIn(str(result_id), refused.content.decode(), "Withholding covers the address as well as the text.")
            discussion_posts.set_post_hidden(**hide, hidden=False, request_uuid=uuid4())

        check_page(reverse("policy_draft_receipt", args=(org.organism_id, ref, second.version_number)))
        vote("Publish the revised Policy.", dict(kind="PUBLISH_POLICY", text=text, spec=dict(
            organism=str(org.organism_id), resource=ref, version=second.version_number)))
        proposal = law_acts.LawProposal(organism=org.organism_id, resource=ref, proposal=uuid4(),
            predecessor=binding, operation="ADOPT", intent="ADOPT", law_class="POLICY", version=second.version_number)
        vote("Adopt the revised Policy.", dict(kind="LAW", spec=proposal.content(), text=text))
        check_page(reverse("organisation_law_version", args=(org.organism_id, proposal.proposal, second.version_number)))
        second.refresh_from_db()
        self.assertEqual(second.content, text, "Both pages must preserve the exact stored citation.")

    def test_stored_heading_survives_revision_and_stays_out_of_clause_boxes(self):
        """R1-heading. The reader edits the clause and votes on the exact stored, titled successor."""
        from django.urls import resolve
        from tests.test_policy_vote_pages import commands, confirmed

        heading = "# Treasurer duties \t\r\n"
        owner, writer, first, binding, ref, payment, result_id = board_result(
            self, first_text=heading + FIRST_TEXT)
        org = owner.organism_id
        client = signed_in(writer)
        revise = reverse("policy_suggestion", args=(org,)) + "?policy=" + str(binding)
        form = client.get(revise)
        fields = Markup(form.content.decode()).select("textarea")
        self.assertEqual([f["text"] for f in fields], [FIRST_TEXT.split("] ", 1)[1]],
                         "The stored title must never be an editable Wording field.")
        # The historical receipt and vote consumers still read an actual private LIBRARY draft.
        expected = heading + "[#approval] " + SECOND_TEXT + "\n[#payment-result] " + str(result_id)
        second = library_policy.draft_policy(credential=writer.credential, organism_uuid=org, resource_reference=ref,
            content=expected, authors=[writer.identity_id], predecessor_version_id=first.pk, request_uuid=uuid4())
        receipt_url = reverse("policy_draft_receipt", args=(org, ref, 2))
        self.assertEqual(second.content.encode("utf-8"), expected.encode("utf-8"))

        def clause_lines(response):
            """Read visible clause lines and require the revised wording on each checked page."""
            self.assertEqual(response.status_code, 200)
            boxes = Markup(response.content.decode()).select("div", classes=("office-clause",))
            self.assertIn(SECOND_TEXT, [box["text"] for box in boxes])
            return [line for box in boxes for line in box["text"].splitlines()]

        receipt = client.get(receipt_url)
        rendered = {"draft receipt": clause_lines(receipt)}
        self.assertFalse(any(line.lstrip().startswith("#") for line in rendered["draft receipt"]),
                         "The stored title marker must stay outside the receipt’s clause boxes.")
        self.assertEqual(client.post(receipt_url, hidden_fields(receipt) | {"affirm": "yes"}).status_code, 303)
        circle = resolve(payment).kwargs["circle"]
        scope = dict(credential=writer.credential, organism_uuid=org, circle_uuid=circle)

        def open_review(verb):
            """Use this Board member's actual signed choice to review the exact successor."""
            journey, _, topic = clarity.CQClarityTests.topic(self, scope, title=verb, markdown=verb)
            url = reverse("discussion_topic", args=(org, circle, topic["thread"]))
            endpoint, csrf, choices = commands(client.get(url))
            choice, = [c for c in choices if verb in c["text"] and ref in c["text"]]
            fields = dict(csrfmiddlewaretoken=csrf, vote_command=choice["attrs"]["value"])
            review = client.post(endpoint, fields)
            rendered[verb + " review"] = clause_lines(review)
            return journey, topic, url, endpoint, fields | {"vote_command": confirmed(review)}

        journey, topic, url, endpoint, confirm = open_review("Publish a Policy version")
        self.assertEqual(client.post(endpoint, confirm).status_code, 303)
        rendered["publication vote"] = clause_lines(client.get(url))
        voters = ballots.voters(scope)
        ballot = ballots.open_motion(journey, topic["version"], voters)
        self.assertEqual(ballots.settle(journey, ballot, voters)["disposition"], "APPLIED")
        _, _, url, endpoint, confirm = open_review("Adopt a published Policy version")
        self.assertEqual(client.post(endpoint, confirm).status_code, 303)
        rendered["adoption vote"] = clause_lines(client.get(url))
        for surface, lines in rendered.items():
            with self.subTest(surface=surface):
                self.assertFalse(any(line.lstrip().startswith("#") for line in lines))
        second.refresh_from_db()
        self.assertEqual(second.content.encode("utf-8"), expected.encode("utf-8"))
