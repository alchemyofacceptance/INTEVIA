"""Navigation grants, current domains and film frame layout for C1-594."""
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from core.templatetags import f0_ui
from tests.test_uc1_render import declarations


class FrameTests(SimpleTestCase):
    def setUp(self):
        self.org, self.circle, self.other = uuid4(), uuid4(), uuid4()
        self.reader = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Trustee")
        self.identity = SimpleNamespace(pk=1, display_name="Trustee")

    def frame(self, url, organisations, boards, *, read_board=True):
        request = RequestFactory().get(url)
        request.resolver_match = resolve(request.path)
        request.user, request.intevia_identity = self.reader, self.identity
        with patch.object(f0_ui, "_frame_memberships", return_value=organisations), patch.object(
                f0_ui.discussion_posts, "visible_boards", return_value=boards) as visible, patch.object(
                f0_ui.organisation_chips, "read", return_value=([], False)):
            frame = f0_ui.ui_frame({"request": request})
        if organisations and read_board:
            visible.assert_called_once_with(credential=self.reader, governance_only=True)
        else:
            visible.assert_not_called()
        return frame

    def test_discussion_and_events_have_their_own_current_domain(self):
        """Board, Topic, start, reply, edit, vote, Clarity, result, bundle, split, independent action, restart and Policy entries (new, alternative, withdrawal and result) select Discussion. Events list, registration and attendance history and detail select Events. History and detail use the History side tab."""
        org, circle, thread, post = self.org, self.circle, uuid4(), uuid4()
        board = dict(organism_uuid=org, circle_uuid=circle)
        board_url = reverse("board_discussion", args=(org,circle))
        for route, extra in (("board_discussion", ()), ("discussion_start_form", ()), ("discussion_topic",(thread,)),
                             ("discussion_reply",(thread,)), ("discussion_edit_form",(thread,post)), ("discussion_answer",(thread,)),
                             ("discussion_clarity_conflict",(thread,)), ("discussion_result",(thread,post)),
                             ("bundle_policy",(thread,)), ("bundle_edit",(thread,"payment")), ("bundle_split",(thread,)),
                             ("independent_action",(thread,"change")), ("restart_payment",(thread,post)),
                             ("alternative_policy_suggestion",(thread,)), ("withdraw_policy_suggestion",(thread,)),
                             ("result_policy_suggestion",(thread,post))):
            frame = self.frame(reverse(route,args=(org,circle,*extra)), [org], [board])
            current = [(d["slug"],d["url"]) for d in frame["domains"] if d["current"]]
            self.assertEqual(current, [("discussion",board_url)], f"Opening {route} should select its admitted Board discussion. Got {current}.")
            self.assertTrue(frame["show_domains"] and frame["active"]=="organisation", f"Opening {route} should display both relevant frames. Got {frame['active']}.")
        for route, args, expected in (("event-list", (), "events"), ("registration-history", ("film",), "events"),
                                      ("attendance-history", ("film",), "events"), ("attendance-detail", ("film",), "events"),
                                      ("registration-detail", ("film","registration"), "events"),
                                      ("policy_suggestion", (org,), "discussion")):
            frame = self.frame(reverse(route,args=args),[org],[board])
            actual = [d["slug"] for d in frame["domains"] if d["current"]]
            self.assertEqual(actual, [expected], f"Opening {route} should select {expected}. Got {actual}.")
            side = "organisation" if route in ("event-list", "policy_suggestion") else "history"
            self.assertEqual(frame["active"], side, f"Opening {route} should select the {side} side tab. Got {frame['active']}.")

    def test_only_an_admitted_discussion_can_supply_the_destination(self):
        """An exact Circle, an organisation's Board and a multi-organisation chooser are reachable; foreign, unrelated and withheld Boards give no link. One membership says Organisation and several say Organisations."""
        one = dict(organism_uuid=self.org,circle_uuid=self.circle)
        other = dict(organism_uuid=self.other,circle_uuid=uuid4())
        board_url = reverse("board_discussion",args=(self.org,self.circle))
        for route,args,members,rows,want in [
            ("organisation_home",(self.org,),[self.org],[one,other],board_url),
            ("circle_page",(self.org,self.circle),[self.org],[one],board_url),
            ("circle_page",(self.org,uuid4()),[self.org],[one],None),
            ("organisation_home",(self.other,),[self.org],[one],None),
            ("organisation_home",(self.org,),[self.org],[],None),
            ("event-list",(),[self.org,self.other],[one,other],reverse("f0-organisation"))]:
            frame = self.frame(reverse(route,args=args),members,rows)
            actual = next(d["url"] for d in frame["domains"] if d["slug"]=="discussion")
            self.assertEqual(actual, want, f"Opening {route} with {len(rows)} admitted Boards should give {want!r}. Got {actual!r}.")
            name = next(t["label"] for t in frame["tabs"] if t["id"]=="organisation")
            expected = "Organisations" if len(members)>1 else "Organisation"
            self.assertEqual(name,expected,f"Opening the side frame with {len(members)} memberships should say {expected}. Got {name}.")

    def test_personal_domains_do_not_read_organisation_boards(self):
        """You and its domain placeholders keep Events and Discussion switched off without reading the reader's Boards."""
        board = dict(organism_uuid=self.org, circle_uuid=self.circle)
        for url in (reverse("f0-you"), reverse("f0-domain", args=("you", "discussion"))):
            frame = self.frame(url, [self.org], [board], read_board=False)
            for name in ("events", "discussion"):
                item = next(d for d in frame["domains"] if d["slug"] == name)
                expected = (False, False, reverse("f0-domain", args=("you", name)))
                actual = item["enabled"], item["current"], item["url"]
                self.assertEqual(actual, expected, f"Opening {url} should keep personal {name} on its inactive destination. Got {actual}.")

    def test_destination_filters_membership_organisation_and_circle_separately(self):
        """An unscoped page excludes foreign memberships. An organisation route selects its own Board and a Circle route selects its exact Board. UUID and text coordinates select the same Board. No memberships skip the read."""
        one = dict(organism_uuid=self.org, circle_uuid=self.circle)
        other = dict(organism_uuid=self.other, circle_uuid=uuid4())
        alternate = dict(organism_uuid=self.org, circle_uuid=uuid4())
        expected = reverse("board_discussion", args=(self.org, self.circle))
        for case, url, memberships, rows, want in (
            ("membership", reverse("event-list"), [self.org], [one, other], expected),
            ("organisation", reverse("organisation_home", args=(self.org,)), [self.org,self.other], [one,other], expected),
            ("circle", reverse("circle_page", args=(self.org,self.circle)), [self.org], [one,alternate], expected),
            ("text identifiers", reverse("circle_page", args=(self.org,self.circle)), [self.org],
             [dict(organism_uuid=str(self.org), circle_uuid=str(self.circle))], expected),
            ("no memberships", reverse("event-list"), [], [one], None),
        ):
            frame = self.frame(url, memberships, rows)
            actual = next(d["url"] for d in frame["domains"] if d["slug"] == "discussion")
            self.assertEqual(actual, want, f"Opening the {case} route should select {want!r} from the admitted Boards. Got {actual!r}.")

    def test_phone_labels_and_frame_geometry(self):
        """The Organisation tab exposes its full accessible name and contains both visual label spans. The base rules shorten the label, lower the domain bar 14px and allow zero side padding. At 64rem the full label, zero offset and desktop padding return."""
        from django.contrib.staticfiles import finders
        css = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        base_path = Path(settings.BASE_DIR) / "core/templates/core/base.html"
        base = base_path.read_text(encoding="utf-8")
        for fragment in ('aria-label="{{ tab.label }}"', '<span class="org-full">{{ tab.label }}</span>',
                         '<span class="org-short" aria-hidden="true">Org.</span>'):
            self.assertIn(fragment, base, f"Rendering the Organisation tab should include {fragment}. The binding was missing.")

        # Read each selector within its actual enclosing media queries.
        scopes, rules = [], {}
        for token in re.finditer(r"([^{}]+)\{|\}", css):
            if token[1]:
                scopes.append((token[1].strip(), token.end()))
            else:
                selector, start = scopes.pop()
                if selector in (".org-full", ".org-short", ".domain-nav", ".domain-item"):
                    media = tuple(scope for scope, _ in scopes if scope.startswith("@media"))
                    props = rules.setdefault((media, selector), {})
                    props.update(declarations(selector + "{" + css[start:token.end()], selector))
        desktop = ("@media (min-width:64rem)",)
        for media, selector, prop, want in (
            ((), ".org-full", "display", "none"), ((), ".org-short", "display", None),
            ((), ".domain-nav", "bottom", "calc(var(--bar) + var(--safe) - 14px)"),
            ((), ".domain-item", "padding-inline", "0"),
            (desktop, ".org-short", "display", "none"), (desktop, ".org-full", "display", "inline"),
            (desktop, ".domain-nav", "bottom", "0"), (desktop, ".domain-item", "padding-inline", "var(--space-xs)"),
        ):
            actual = rules.get((media, selector), {}).get(prop)
            self.assertEqual(actual, want, f"Reading {selector} in {media or 'the base style'} should give {prop}={want!r}. Got {actual!r}.")
