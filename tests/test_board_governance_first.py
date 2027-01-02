from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse, resolve
from core import board_seats, models
from core.templatetags import f0_ui, sealed_links, account_links
from tests.test_f0_ui import Markup

ORG, CIRCLE, OFFICE, PERSON, EVENT = [UUID(int=n) for n in range(1,6)]
OWNER = dict(organism_uuid=ORG, full_name="Fennimere Meadow Trust", short_label="Fennimere Meadow Trust")

def fixture(role, state, mode="light", kind="GOVERNANCE"):
    name = {"trustee": "Rowan Vale", "coordinator": "Ellis Brook", "member": "Mara Fen"}[role]
    path = reverse("circle_page", args=(ORG,CIRCLE))
    request = RequestFactory().get(path)
    request.resolver_match = resolve(path)
    request.user = SimpleNamespace(is_authenticated=True, get_full_name=lambda:name)
    request.intevia_identity = SimpleNamespace(display_name=name, access_state="active", colour_mode=mode)
    names = ["Rowan Vale", "Imogen Reed", "Leila Moss"] if state != "cannot_vote" else ["Rowan Vale", "Imogen Reed"]
    circle = dict(circle_uuid=CIRCLE, kind=kind, full_name="Board of Trustees" if kind=="GOVERNANCE" else "Meadow Circle",
                  short_label="Board" if kind=="GOVERNANCE" else "Meadow")
    context = dict(organisation=OWNER,circle=circle, library_org=ORG, has_objectives=True,
                   description="To steward the trust, protect its purposes and make decisions together for the benefit of the meadow and its community.",
                   people=dict(members=names), events=dict(rows=[dict(uid=EVENT,title="Meadow care meeting",stamp="14 January 2027")]),
                   hide_membership_navigation=True, csrf_token="fixture-csrf")
    if kind != "GOVERNANCE":
        return request,context
    size=len(names)
    lines,press=board_seats.next_step(size,5,3,3,state!="cannot_vote",state!="cannot_vote",True)
    seat = dict(org=ORG,headline=board_seats.headline(size,5,3),lines=lines,
                size_line=board_seats.size_line(size,3),
                trustees=[dict(name=n,term=dict(text="Term ends 31 December 2028")) for n in names])
    if role=="coordinator":
        seat.update(coordinator=True,people=[dict(membership=PERSON,name="Tarin Vale")],apply_url=reverse("application_settings",args=[ORG]))
    context.update(board_seats=seat,board_offices=[dict(office_definition_uuid=OFFICE,label="Chair",
                     vacant=state!="chair",holder_name="Rowan Vale" if state=="chair" else "",
                     step=dict(words="Nominate a trustee to serve as Chair.",url=reverse("election_nominate",args=[ORG,OFFICE]),label="Nominate for Chair") if state!="chair" and role=="trustee" else None)],
                   board_offices_voting_on=state!="cannot_vote",
                   boards_coordinator=dict(line="Rowan Vale holds the office of Chair.") if state=="chair" else dict(line="Electing a Chair is the way on.",way=dict(url=reverse("election_nominate",args=[ORG,OFFICE]),label="Nominate for Chair")) if role=="trustee" else None,
                   discussion_available=role=="trustee" and state!="cannot_vote", discussion_can_start=role=="trustee" and state!="cannot_vote",
                   discussion_topic_count=0)
    # Non-trustees see the names but not trustee-only office actions or the Board's discussion.
    if role!="trustee":
        context["board_offices"][0].update(vacant=None,step=None)
    return request,context

def render(role,state,mode="light",kind="GOVERNANCE",template="core/circle_page.html"):
    req,ctx=fixture(role,state,mode,kind)
    with patch.object(models.Circle.objects,"filter",return_value=SimpleNamespace(first=lambda:None)), \
         patch.object(f0_ui,"_frame_memberships",return_value=[]), \
         patch.object(f0_ui,"_boards",return_value=[]), \
         patch.object(account_links,"pages_open",return_value=False), \
         patch.object(sealed_links.sealed_pages,"enabled",return_value=False):
        return render_to_string(template,ctx,request=req)



class BoardGovernanceFirstTests(SimpleTestCase):
    def test_only_the_board_puts_governance_before_activities_without_adding_actions(self):
        for role in ("trustee", "coordinator", "member"):
            for state in ("chair", "no_chair", "cannot_vote"):
                with self.subTest(role=role, state=state):
                    page = Markup(render(role, state))
                    headings = [n["text"].strip() for n in page.select("h2")]
                    expected = ["Purpose", "People in this Circle", "Trustees", "Board offices", "Courses", "Service"]
                    self.assertEqual([h for h in headings if h in expected], expected)
                    self.assertEqual(len(page.select("section", id="trustees")), 1)
                    self.assertEqual(bool(page.select("a", href=reverse("board_discussion", args=[ORG,CIRCLE])) or
                                          page.select("a", href=reverse("discussion_start_form", args=[ORG,CIRCLE]))),
                                     role == "trustee" and state != "cannot_vote")
                    self.assertEqual(bool(page.select("form", action=reverse("board_seat_offer_make", args=[ORG]))),
                                     role == "coordinator")
                    self.assertEqual(bool(page.select("a", href=reverse("election_nominate", args=[ORG,OFFICE]))),
                                     role == "trustee" and state != "chair")
        circle = Markup(render("member","chair",kind="TASK"))
        headings = [n["text"].strip() for n in circle.select("h2")]
        self.assertLess(headings.index("Courses"), headings.index("Purpose"))
        self.assertLess(headings.index("Service"), headings.index("Purpose"))
        self.assertNotIn("Trustees", headings)
