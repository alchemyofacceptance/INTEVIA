"""Exercise the signed Circle birth screen through each actual HTTP boundary."""

from unittest.mock import patch
from uuid import uuid4

from django.db import InterfaceError, connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import circle_commands as circles
from src.intevia.services.circle_birth_messages import BirthRefused
from src.intevia.services.organism_entitlement_service import (
    S015EntitlementTechnicalFailure,
)
from tests import test_sr_office_actions
from tests.test_circle_short_labels import counts, create_board, request
from tests.test_f0_ui import Markup
from tests.test_law_acts import add_member, ordinary_birth
from tests.test_uc1_office_page import assert_private, signed_in


def answers(**changes):
    return {"name": "River stewards", "short_label": "River", "purpose": "Protect the stream."} | changes


def screen(lo):
    return reverse("circle_birth", args=[lo.organism_id])


def markup(response):
    return Markup(response.content.decode())


_SUPPORT = "If you need help, ask INTEVIA Support."


@override_settings(ALLOWED_HOSTS=["testserver"], INTEVIA_SUPPORT_ADDRESS="  advice&care@example.invalid  ")
class BirthScreenTests(TransactionTestCase):
    def open_form(self, lo, founder):
        client = signed_in(founder)
        response = client.get(screen(lo))
        assert_private(self, response)
        self.assertEqual(response.status_code, 200, "The current Coordinator must reach the form.")
        return client, self.token(response)

    def token(self, response):
        nodes = markup(response).select("input", name="command")
        self.assertEqual(len(nodes), 1, "The form needs exactly one signed command.")
        return nodes[0]["attrs"]["value"]

    def refusal(self, client, lo, token, data, status=200):
        before = counts()
        result = client.post(screen(lo), data | {"command": token})
        assert_private(self, result)
        self.assertEqual(result.status_code, 303, "A refusal must redirect to a read.")
        self.assertTrue(result.url.startswith(screen(lo) + "?result="), "Return only to this owner's result.")
        self.assertNotIn(token, result.url, "No submitted command may enter the return address.")
        response = client.get(result.url)
        assert_private(self, response)
        self.assertEqual(response.status_code, status, "The correct result must be available after redirect.")
        self.assertEqual(counts(), before, "Neither submission nor the following read may record a refused birth.")
        return response

    def kept(self, response, data):
        page = markup(response)
        for field in ("name", "short_label"):
            nodes = page.select("input", name=field)
            self.assertEqual(len(nodes), 1, "The editable correction must retain each field.")
            self.assertEqual(nodes[0]["attrs"].get("value", ""), data[field], "Return the exact " + field + " answer.")
        purpose, = page.select("textarea", name="purpose")
        self.assertEqual(purpose["text"].removeprefix("\n"), data["purpose"], "Keep the complete purpose.")

    def notice(self, response, parts, help_line=_SUPPORT):
        page = markup(response)
        card, = page.select("div", role="alert")
        self.assertEqual([row["text"].strip() for row in page.select("p", within=card)],
                         [parts[0] + " " + parts[1], *parts[2:4], help_line],
                         "Show the five admitted parts in order.")

    def test_coordinator_lands_on_recorded_circle(self):
        """C01: only an explicit signed submission opens the named Circle and its real landing page."""
        lo, founder = ordinary_birth()
        before = counts()
        client, token = self.open_form(lo, founder)
        home = client.get(reverse("organisation_circles", args=[lo.organism_id]))
        self.assertEqual(len(markup(home).select("a", href=screen(lo))), 1, "Offer one admitted entry to Create Circle.")
        self.assertEqual(counts(), before, "Opening the page and reading the directory are inert.")
        writer = circles.form
        cuts = []

        def submit(**kwargs):
            cuts.append((connection.in_atomic_block, connection.get_autocommit()))
            return writer(**kwargs)

        with patch.object(circles, "form", side_effect=submit):
            result = client.post(screen(lo), answers() | {"command": token})
        self.assertEqual(cuts, [(False, True)], "Only the command may own the transaction.")
        row = models.CircleBirthDescription.objects.get(circle__parent_organism=lo, short_label="River")
        self.assertEqual((row.enterer_id, row.name, row.purpose, row.circle.kind),
                         (founder.pk, "River stewards", "Protect the stream.", "GENERIC"),
                         "The binding must reach the named ordinary opening.")
        self.assertEqual((result.status_code, result.url),
                         (303, reverse("circle_page", args=[lo.organism_id, row.circle.circle_uuid])),
                         "The redirect must identify this exact Circle.")
        self.assertContains(client.get(result.url), row.purpose, msg_prefix="The founder must reach the recorded purpose.")

    def test_member_cannot_open_or_submit(self):
        """C02: a member without the office sees neither the control nor another member's form or result."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        other = signed_in(add_member(lo))
        home = other.get(reverse("organisation_circles", args=[lo.organism_id]))
        self.assertFalse(markup(home).select("a", href=screen(lo)), "Membership alone gives no opening link.")
        before = counts()
        absent = other.get(reverse("circle_birth", args=[uuid4()]))
        refused = other.get(screen(lo))
        self.assertEqual((refused.status_code, refused.content), (404, absent.content),
                         "The private denial must not reveal an existing organisation.")
        self.assertFalse(markup(refused).select("nav", classes=("domain-nav",)),
                         "A private refusal must not offer any organisation-specific domain link.")
        submitted = other.post(screen(lo), answers() | {"command": token})
        self.assertEqual(submitted.status_code, 404, "Another person's token cannot open or submit this form.")
        self.assertNotContains(submitted, "River", status_code=404, msg_prefix="Withhold all attempted answers.")
        correction = client.post(screen(lo), answers(short_label="") | {"command": token})
        self.assertEqual(other.get(correction.url).status_code, 404, "The return locator cannot transfer access.")
        self.assertEqual(counts(), before, "These requests must create no record.")

    def test_session_and_owner_binding(self):
        """C03: a command is unusable in another session or under a substituted organisation."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        other = signed_in(founder)
        with patch.object(circles, "form", wraps=circles.form) as writer:
            for reader, org in ((other, lo.organism_id), (client, uuid4())):
                response = reader.post(reverse("circle_birth", args=[org]), answers() | {"command": token})
                self.assertEqual(response.status_code, 404, "Reject a command outside its signed scope.")
            self.assertFalse(writer.called, "A substituted scope must not reach the writer.")

    def test_csrf_and_preview(self):
        """C04: a signed form still requires a deliberate request with a valid CSRF check."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        data = answers() | {"command": token}
        with patch.object(circles, "form", wraps=circles.form) as writer:
            preview = client.post(screen(lo), data, HTTP_SEC_PURPOSE="prefetch;prerender")
            self.assertEqual(preview.status_code, 400, "A preview must never submit a choice.")
            client.handler.enforce_csrf_checks = True
            response = client.post(screen(lo), data)
            assert_private(self, response)
            self.assertEqual(response.status_code, 403, "A command cannot replace CSRF proof.")
            self.assertFalse(writer.called, "Neither request may start a governed act.")

    def test_empty_fields_cannot_open_unnamed_circle(self):
        """C05: missing or empty answers enter the named route and cannot create an unnamed Circle."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        for data in ({"purpose": "A purpose."}, answers(name="", short_label="")):
            with self.subTest(supplied=len(data)):
                with patch.object(circles, "form", wraps=circles.form) as writer:
                    response = self.refusal(client, lo, token, data)
                sent = writer.call_args.kwargs
                self.assertEqual((sent["name"], sent["short_label"]), ("", ""), "Never send null names.")
                self.notice(response, BirthRefused("R37").parts)
                self.kept(response, {"name": "", "short_label": "", "purpose": data["purpose"]})

    def test_field_boundaries(self):
        """C06: invalid birth inputs survive the return intact without a record or silent truncation."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        for code, change in (
            ("R38", {"name": "x" * 91}), ("R39", {"purpose": ""}), ("R40", {"purpose": "x" * 241}),
            ("R41", {"short_label": ""}), ("R42", {"short_label": "River Team"}),
            ("R43", {"short_label": "River--Team"}), ("R44", {"short_label": "x" * 15}),
        ):
            with self.subTest(code=code):
                data = answers(**change)
                response = self.refusal(client, lo, token, data)
                self.notice(response, BirthRefused(code).parts)
                self.kept(response, data)
                self.assertEqual(self.token(response), token, "Correction must preserve the command identity.")

    def test_reserved_answers(self):
        """C07: the exact reserved fields are refused without disclosing a protected-name list."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        for code, change in (
            ("R45", {"short_label": "CARE-Help"}), ("R45", {"short_label": "MyINTEVIA"}),
            ("R46", {"name": "The CARE Team"}), ("R46", {"name": "A Care Group"}),
            ("R46", {"name": "Our INTEVIA team"}), ("R49", {"name": "Care team", "short_label": "CARE"}),
        ):
            with self.subTest(change=change):
                data = answers(**change)
                response = self.refusal(client, lo, token, data)
                self.notice(response, BirthRefused(code).parts)
                self.kept(response, data)

    def test_clash_requires_further_submission(self):
        """C08: only a second explicit POST may record the visible alternative for an admitted clash."""
        lo, founder = ordinary_birth()
        circles.form(**request(lo, founder, "Finance", "Finance Committee"))
        client, token = self.open_form(lo, founder)
        data = answers(name="Finance Grants", short_label="finance")
        response = self.refusal(client, lo, token, data)
        self.notice(response, BirthRefused("R53", label="finance", full="Finance Committee",
                                          suggestion="Finance-Grants").parts)
        fixed = data | {"short_label": "Finance-Grants"}
        self.kept(response, fixed)
        result = client.post(screen(lo), fixed | {"command": self.token(response)})
        self.assertEqual(result.status_code, 303, "The accepted alternative must redirect.")
        self.assertTrue(models.CircleBirthDescription.objects.filter(
            circle__parent_organism=lo, name=data["name"], short_label="Finance-Grants").exists(),
            "Only the confirmed short label may be recorded.")

    def test_dormant_board_clash(self):
        """C09: a dormant fixed Board holds its short label against the new form."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        create_board(fx)
        client, token = self.open_form(fx.organism, fx.actor)
        data = answers(name="Board Grants", short_label="Board")
        response = self.refusal(client, fx.organism, token, data)
        self.notice(response, BirthRefused("R55", label="Board", full="Board of Trustees",
                                          suggestion="Board-Grants").parts)
        self.kept(response, data | {"short_label": "Board-Grants"})

    def end_office(self, fx):
        office = models.ContextualRoleAssignment.objects.get(
            membership=fx.founder_member, role_definition__code="COORDINATOR", circle__isnull=True)
        fx._appoint(office.role_definition, fx._member())
        fx.roles.transition_assignment(fx._transition_command(office, "END", fx.actor))

    def test_office_lost_before_post(self):
        """C10: ending an office closes its already signed form before any match can escape."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        client, token = self.open_form(fx.organism, fx.actor)
        self.end_office(fx)
        response = self.refusal(client, fx.organism, token, answers(), status=403)
        self.notice(response, BirthRefused("R59").parts)
        self.assertFalse(markup(response).select("form"), "A former holder cannot correct the submission.")
        self.assertNotIn("River", response.content.decode(), "Do not reveal submitted values after loss of office.")
        self.assertEqual(client.get(screen(fx.organism)).status_code, 404, "The next fresh request must be private.")

    def test_office_lost_before_return(self):
        """C11: a result locator cannot recover a clash or draft after the office ends."""
        fx = test_sr_office_actions.SROfficeActionTests()
        fx.setUp()
        circles.form(**request(fx.organism, fx.actor, "River", "Hidden bank team"))
        client, token = self.open_form(fx.organism, fx.actor)
        result = client.post(screen(fx.organism), answers() | {"command": token})
        self.assertEqual(result.status_code, 303, "The clash must return through the read.")
        self.end_office(fx)
        response = client.get(result.url)
        self.assertEqual(response.status_code, 403, "Check authority again before disclosing a correction.")
        for text in ("Hidden bank team", "River", "Protect the stream.", token):
            self.assertFalse(text in response.content.decode(), "No submitted or matching evidence may escape.")

    def test_free_allowance(self):
        """C12: a genuine Free election refuses the tenth Circle without changing existing records."""
        lo, founder = ordinary_birth(offering_choice="FREE")
        client, token = self.open_form(lo, founder)
        for index in range(9):
            circles.form(**request(lo, founder, f"Team-{index}", f"Working team {index}"))
        response = self.refusal(client, lo, token, answers())
        self.notice(response, BirthRefused("R60").parts)
        self.assertFalse(markup(response).select("input", name="command"), "Do not offer an over-limit retry.")
        self.kept(response, answers())
        self.assertFalse(markup(response).select("form"), "The retained answers are for reference only.")

    def test_unavailable_allowance(self):
        """C13: an unreadable allowance cannot confer capacity or report a false Free limit."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        with patch.object(circles, "check_allowance", side_effect=S015EntitlementTechnicalFailure("internal")):
            response = self.refusal(client, lo, token, answers())
        self.notice(response, BirthRefused("R61").parts)
        self.assertNotContains(response, "internal", msg_prefix="Never relay technical details.")
        self.kept(response, answers())
        self.assertFalse(markup(response).select("form"), "The retained answers are for reference only.")

    def test_exact_and_changed_replay(self):
        """C14: an exact repeat lands on the same record and a changed repeat cannot create a second one."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        data = answers() | {"command": token}
        first = client.post(screen(lo), data)
        self.assertEqual(first.status_code, 303, "First submission must complete.")
        self.assertEqual(models.CircleBirthDescription.objects.filter(circle__parent_organism=lo).count(), 1,
                         "Begin replay from a real committed birth.")
        before = counts()
        again = client.post(screen(lo), data)
        self.assertEqual((again.status_code, again.url), (303, first.url), "Replay must land on the original Circle.")
        self.assertEqual(counts(), before, "A repeat must not add a place, office, event or description.")
        changed = self.refusal(client, lo, token, answers(short_label="Banks"))
        self.notice(changed, BirthRefused("R62").parts)
        self.assertFalse(markup(changed).select("input", name="command"), "A changed replay must stop at a read.")

    def test_lost_commit_response(self):
        """C15: a lost response after the real commit never offers or performs another write."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        writer = circles.form

        def lose_response(**kwargs):
            writer(**kwargs)
            raise InterfaceError("private database detail")

        with patch.object(circles, "form", side_effect=lose_response) as command:
            result = client.post(screen(lo), answers() | {"command": token})
            self.assertEqual(result.status_code, 303, "A lost response needs a safe read.")
            for _ in range(2):
                response = client.get(result.url)
                self.assertContains(response, "The Circle may already have been created.",
                                    msg_prefix="A lost response cannot claim nothing changed.")
                self.assertNotContains(response, "private database detail", msg_prefix="Keep diagnostics private.")
                self.assertFalse(markup(response).select("form"), "The check route must carry no submission.")
            self.assertEqual(command.call_count, 1, "Refreshing the outcome must never repeat the command.")
        self.assertEqual(models.CircleBirthDescription.objects.filter(circle__parent_organism=lo).count(), 1,
                         "The protected act must actually have committed before the connection failure.")

    def test_escaped_correction(self):
        """C16: entered and matched text remain inert in both the notice and the returned controls."""
        lo, founder = ordinary_birth()
        full = '<img src=x onerror="alert(1)">'
        circles.form(**request(lo, founder, "River", full))
        client, token = self.open_form(lo, founder)
        data = answers(name='River "><script>bad()</script>', purpose="</textarea><script>bad()</script>")
        response = self.refusal(client, lo, token, data)
        page = markup(response)
        # The help line links to Support's form and shows no address (direction 163). What the person typed stays text.
        self.assertContains(response, '<a href="%s">ask INTEVIA Support</a>' % reverse("support_ask"),
                            msg_prefix="The help line must link to Support's form.")
        self.assertNotContains(response, "advice&care@example.invalid",
                               msg_prefix="A configured address must never reach the page unescaped.")
        self.assertFalse(page.select("img", src="x"), "A matched name cannot become an image element.")
        self.assertNotContains(response, "<script>bad()", msg_prefix="Submitted markup must stay text.")
        self.assertIn(full, page.select("div", role="alert")[0]["text"], "The authorised name must remain legible.")
        self.kept(response, data | {"short_label": "River-script"})

    def test_withheld_match(self):
        """C17: loss of match evidence on the return produces only the existing private denial."""
        from src.intevia.services import circle_short_labels

        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        circles.form(**request(lo, founder, "River", "River archive"))
        result = client.post(screen(lo), answers() | {"command": token})
        self.assertEqual(result.status_code, 303, "First obtain a genuine clash.")
        with patch.object(circle_short_labels, "clash", side_effect=BirthRefused("R63")):
            response = client.get(result.url)
        self.assertEqual(response.status_code, 404, "The return needs fresh disclosure authority.")
        self.assertContains(response, "This request changed nothing.", status_code=404,
                            msg_prefix="Use the submitted private refusal.")
        self.assertNotContains(response, "River", status_code=404, msg_prefix="Withhold both the match and the draft.")

    def test_confirmed_busy(self):
        """C18: a confirmed refresh rollback permits a read without an automatic resubmission."""
        from src.intevia.services import committee_refresh

        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        with patch.object(circles, "form", side_effect=circles.CircleAccessRefused(committee_refresh.BUSY)) as writer:
            response = self.refusal(client, lo, token, answers())
            self.assertEqual(writer.call_count, 1, "Do not repeat a refused request.")
        self.notice(response, (committee_refresh.TITLE, committee_refresh.REASON, committee_refresh.EFFECT,
                               committee_refresh.NEXT))
        self.assertFalse(markup(response).select("form"), "A confirmed rollback offers only a read.")

    def test_blank_support_address(self):
        """C19: with no support address set, the birth screen still offers INTEVIA Support, because the form needs no address (direction 168)."""
        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        with self.settings(INTEVIA_SUPPORT_ADDRESS=""):
            response = self.refusal(client, lo, token, answers(short_label=""))
        self.notice(response, BirthRefused("R41").parts,
                    help_line=_SUPPORT)

    def test_trimmed_birth_answers(self):
        """C20: a padded submission records one active Circle authorised for its exact stored purpose."""
        from hashlib import sha256

        lo, founder = ordinary_birth()
        client, token = self.open_form(lo, founder)
        data = answers(name="Garden team ", short_label="Garden",
                       purpose="Tend the cafe\u0301 garden.\nShare the harvest.\r\n")
        result = client.post(screen(lo), data | {"command": token})
        self.assertEqual(result.status_code, 303, "The signed submission must redirect to its new Circle.")
        self.assertFalse(result.url.startswith(screen(lo) + "?result="),
                         "Surrounding space and a final line break must not cause a form refusal.")
        rows = models.CircleBirthDescription.objects.filter(
            circle__parent_organism=lo, short_label="Garden",
        ).select_related("circle", "birth_event")
        self.assertEqual(len(rows), 1, "Exactly one Garden Circle must have been recorded.")
        row = rows[0]
        self.assertEqual(result.url, reverse("circle_page", args=[lo.organism_id, row.circle.circle_uuid]),
                         "The founder must land on the recorded Circle.")
        self.assertEqual((row.name, row.purpose), ("Garden team", "Tend the café garden.\nShare the harvest."),
                         "Store NFC text without surrounding space and keep the internal line break.")
        event = row.birth_event
        self.assertEqual((row.circle.state, event.circle_id, event.action, event.evidence_reference),
                         ("ACTIVE", row.circle_id, "CREATE_DORMANT", "circle-purpose:" + row.purpose),
                         "The active Circle must have opened with the stored purpose as its evidence.")
        act = "FORM:GENERIC:" + sha256(row.purpose.encode("utf-8")).hexdigest()
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT public.circle_office_decision(
                    public.circle_lo_office(%s, %s, %s, %s), %s, %s, %s, %s)
            """, [lo.pk, founder.pk, event.effective_at, event.recorded_at,
                  row.circle.circle_uuid, act, founder.pk, founder.pk])
            expected, = cursor.fetchone()
        self.assertEqual(event.authority_decision_reference, expected,
                         "The founder’s authority must cover the recorded purpose exactly.")
