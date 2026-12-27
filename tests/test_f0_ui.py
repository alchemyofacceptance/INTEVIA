"""F0 presentation contracts. No database or authority claim is made here.

Real Django client dispatch/templates run. Authentication's existing middleware
is supplied an explicit identity double; event reads/writes are service doubles.
The unchanged governed paths still require the PostgreSQL rehearsal before peek 0.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from django.contrib.auth.models import AnonymousUser
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from core.ui import participation
from core import views

class Markup(HTMLParser):
    """Small test-only element reader, independent of attribute order and spacing."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, source):
        super().__init__()
        self.nodes = []
        self.stack = []
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "parents": tuple(self.stack), "text": ""}
        self.nodes.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        for node in self.stack:
            node["text"] += data

    def select(self, tag, *, within=None, classes=(), **attrs):
        return [node for node in self.nodes if node["tag"] == tag
                and (within is None or any(parent is within for parent in node["parents"]))
                and set(classes).issubset(node["attrs"].get("class", "").split())
                and all(key in node["attrs"] and node["attrs"][key] == value for key, value in attrs.items())]

@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies", ALLOWED_HOSTS=["testserver"])
class F0PresentationTests(SimpleTestCase):
    def setUp(self):
        self.user=SimpleNamespace(is_authenticated=True,is_active=True,get_full_name=lambda:"Alex Morgan")
        self.identity=SimpleNamespace(display_name="Alex Morgan",access_state="active")
        self.auth=patch("django.contrib.auth.middleware.get_user",return_value=self.user)
        memberships = patch("src.intevia.services.organism_membership_service.OrganismMembershipReader.list_own_memberships", return_value=[])
        memberships.start()
        self.addCleanup(memberships.stop)
        self.binding=patch("core.session.IdentityAccessMiddleware._valid_identity",return_value=self.identity)
        self.auth.start();self.binding.start();self.addCleanup(self.auth.stop);self.addCleanup(self.binding.stop)
        self.event=SimpleNamespace(event_id="event:f0",title="Fictional event",description="An example.",resources=[],
            registration=SimpleNamespace(message="Your registration message stays intact.",history_available=False),
            attendance=SimpleNamespace(message="Your attendance message stays intact.",history_available=True))
        self.home=SimpleNamespace(display_name="Alex Morgan",events=[self.event])
        self.history=SimpleNamespace(heading="Registration record",entries=[SimpleNamespace(message="A registration record was created.",occurred_at="2026-11-02")],event_id=self.event.event_id,event_title=self.event.title)

    def test_01_existing_pages_keep_records_forms_and_messages(self):
        """Existing pages retain service content, read-only routes and registration POST/CSRF contracts."""
        with patch.object(views.EventReadService,"home",return_value=self.home),patch.object(views.EventReadService,"present_event",return_value=self.event),patch.object(views.EventReadService,"registration_history",return_value=self.history),patch.object(views.EventReadService,"attendance_history",return_value=self.history):
            cases=[("shell",[],"Alex Morgan"),("event-list",[],self.event.title),("event-detail",[self.event.event_id],self.event.registration.message),("attendance-detail",[self.event.event_id],self.event.attendance.message),("registration-history",[self.event.event_id],self.history.entries[0].message),("attendance-history",[self.event.event_id],self.history.entries[0].message),("registration-detail",[self.event.event_id,"registration:f0"],self.history.entries[0].message)]
            for route,args,expected in cases:
                with self.subTest(route=route):
                    response=self.client.get(reverse(route,args=args))
                    self.assertContains(response,expected,msg_prefix="The moved page must retain its service-provided content.")
                    self.assertIn("no-store",response.headers.get("Cache-Control",""),"Personal pages must remain uncacheable.")
                    self.assertEqual(self.client.post(reverse(route,args=args)).status_code,405,"Reading a page must not accept a write.")
            page=self.client.get(reverse("event-detail",args=[self.event.event_id]))
            self.assertContains(page,'action="'+reverse("event-register-self",args=[self.event.event_id])+'"',msg_prefix="Registration must retain its original POST destination.")
            self.assertContains(page,'name="csrfmiddlewaretoken"',msg_prefix="The registration form must keep CSRF protection.")
            self.event.registration.history_available=True
            page=self.client.get(reverse("event-detail",args=[self.event.event_id]))
            self.assertNotContains(page,"Create my registration record",msg_prefix="An existing registration must not gain another create button.")
            self.assertContains(page,reverse("registration-history",args=[self.event.event_id]),msg_prefix="The original history link must remain available.")
            with patch.object(views.EventReadService,"present_event",side_effect=views.EventNotVisible):
                self.assertEqual(self.client.get(reverse("event-detail",args=[self.event.event_id])).status_code,404,"A hidden Event must still be hidden.")
            for outcome,message in views.REGISTRATION_OUTCOME_MESSAGES.items():
                with self.subTest(outcome=outcome),patch.object(views.EventSelfRegistrationService,"attempt",return_value=outcome) as attempt:
                    response=self.client.post(reverse("event-register-self",args=[self.event.event_id]),follow=True)
                    self.assertContains(response,message,msg_prefix="Service outcome wording must not change during the visual move.")
                    attempt.assert_called_once_with(credential=self.user,identity=self.identity,event_id=self.event.event_id)

    def test_02_navigation_identity_and_honest_destinations(self):
        """Unrestricted pages retain five tabs; restricted pages retain sign-out and plain title without navigation loops."""
        for route in ["f0-explore","f0-organisation","f0-history","f0-you"]:
            response=self.client.get(reverse(route));self.assertEqual(response.status_code,200,"Every navigation destination must open.")
            body=response.content.decode();markup=Markup(body)
            navs=markup.select("nav", **{"aria-label": "Primary navigation"})
            self.assertEqual(len(navs),1,"Each F0 destination must expose one labelled primary navigation region.")
            links=markup.select("a",within=navs[0],classes=("nav-item",))
            self.assertEqual(len(links),5,"The five main navigation positions must remain stable.")
            self.assertEqual(links[0]["text"].strip(),"Home","The first primary navigation slot must remain Home.")
            profiles=markup.select("a",classes=("profile-link",))
            self.assertEqual(len(profiles),1,"The signed-in identity bar must retain one account initials link.")
            self.assertEqual(profiles[0]["text"].strip(),"AM","The account badge must use first and last initials.")
            headers=markup.select("header")
            self.assertEqual(len(headers),1,"Each F0 destination must retain one identity header.")
            self.assertNotIn('Sign out',headers[0]["text"],"Sign out belongs inside You, not the identity bar.")
            mains=markup.select("main",id="main-content")
            self.assertEqual(len(mains),1,"The destination must retain its main content region.")
            self.assertTrue(markup.select("a",within=mains[0],classes=() if route == "f0-you" else ("button",),href=reverse("event-list")),"The signed-in page must offer an Events action in its content, not only in the domain bar.")
        for route in ("f0-organisation", "f0-explore"):
            landing = self.client.get(reverse(route))
            page = Markup(landing.content.decode())
            main = page.select("main", id="main-content")[0]
            expected = "You can see which events are available to you."
            if route == "f0-organisation":
                expected = "There's no organisation to open with this account. " + expected
                self.assertEqual([h["text"] for h in page.select("h1", within=main)], ["Organisation"],
                                 "The empty Organisation page must identify the destination.")
            self.assertIn(expected, main["text"], "Give the signed-in reader the correct Events guidance.")
            self.assertNotIn("peek 1", main["text"], "Do not expose internal delivery stages.")
            with patch("django.contrib.auth.middleware.get_user",return_value=AnonymousUser()):
                visitor = self.client.get(reverse(route))
                self.assertContains(visitor, "Sign in to see the organisations and events available to you.",
                                    count=1, msg_prefix="Give one sign-in invitation on each public landing.")
                self.assertNotContains(visitor, "peek 1", msg_prefix="Public readers need no delivery stage.")
        you = Markup(self.client.get(reverse("f0-you")).content.decode())
        disclosure, = you.select("details", id="you")
        self.assertNotIn("open", disclosure["attrs"])
        form, = you.select("form", within=disclosure, method="post", action=reverse("logout"))
        self.assertTrue(you.select("input", within=form, name="csrfmiddlewaretoken"))
        self.assertEqual(you.select("button", within=form)[0]["text"].strip(), "Sign out")
        self.identity.access_state="restricted"
        response=self.client.get(reverse("restricted"))
        self.assertContains(response,"<title>Access restricted | INTEVIA</title>",html=False,msg_prefix="The restricted page title must contain only its label, without sign-out markup or a CSRF token.")
        markup=Markup(response.content.decode())
        self.assertEqual(markup.select("nav",**{"aria-label":"Primary navigation"}),[],"The restricted page must hide the tab bar rather than offer links that bounce back.")
        self.assertEqual(markup.select("nav",**{"aria-label":"Domains"}),[],"The restricted page must hide the domain row.")
        self.assertEqual(markup.select("a",classes=("brand",)),[],"The restricted page brand must not link back to Home.")
        self.assertTrue(markup.select("span",classes=("brand",)),"The restricted page must retain the unlinked INTEVIA brand.")
        self.assertContains(response,"Your access is restricted. This page cannot show the reason. Your access has not changed. You can sign out on this device.",msg_prefix="The restriction must not expose the reason or claim an access change.")
        self.assertContains(response,'id="you"',msg_prefix="A restricted person must still reach their account's sign-out section.")
        card, = markup.select("div", classes=("notice", "refusal"))
        form, = markup.select("form", within=card, method="post", action=reverse("logout"))
        self.assertTrue(markup.select("input", within=form, name="csrfmiddlewaretoken"),
                        "Restricted sign-out must retain a protected confirmation inside the card.")
        self.assertEqual(self.client.get(reverse("f0-you")).url,reverse("restricted"),"F0 must not open a new route through restricted access.")

    def test_03_login_retains_entry_and_visitor_limits(self):
        """Failed sign-in retains accessible input errors; visitors get a sign-in action and restricted account access."""
        with patch("django.contrib.auth.middleware.get_user",return_value=AnonymousUser()):
            # The failed sign-in counter is a database read with tests of its own. Here nobody is held.
            with patch.object(views,"wrong_passwords_held",return_value=False):
                response=self.client.post(reverse("login"),{"username":"FictionalName","password":""})
            self.assertContains(response,'value="FictionalName"',msg_prefix="A failed form must keep the entered username.")
            self.assertContains(response,'aria-invalid="true"',msg_prefix="The failed field must be marked for assistive technology.")
            self.assertContains(response,'aria-describedby="id_password_errors"',msg_prefix="A field must identify its error message.")
            self.assertContains(response,"This field is required.",msg_prefix="The original form error must survive the presentation change.")
            self.assertContains(response,'name="csrfmiddlewaretoken"',msg_prefix="Sign-in must retain its CSRF field.")
            markup=Markup(response.content.decode())
            navs=markup.select("nav", **{"aria-label": "Primary navigation"})
            self.assertEqual(len(navs),1,"The visitor sign-in page must expose one primary navigation region.")
            self.assertIn("Sign in",navs[0]["text"],"The visitor's account slot must invite sign-in.")
            response=self.client.get(reverse("f0-history"))
            # TEMPORARY F0-TEMP-03: VC retires this prose assertion when the privacy slice lands.
            self.assertContains(response,"public-marked records",msg_prefix="Visitor history must explain its future boundary.")
            self.assertNotContains(response,"A registration record was created.",msg_prefix="A visitor placeholder must not show a personal record.")
            self.assertEqual(self.client.get(reverse("f0-you")).status_code,302,"Personal account access must require sign-in.")
            for route in ["f0-explore","f0-organisation","f0-history"]:
                markup=Markup(self.client.get(reverse(route)).content.decode())
                actions=markup.select("a",classes=("button","primary"),href=reverse("login"))
                self.assertEqual(len(actions),1,"A visitor placeholder must offer one primary Sign in action.")
                self.assertEqual(actions[0]["text"].strip(),"Sign in","The visitor's primary action must say Sign in.")
                self.assertEqual(markup.select("a",classes=("button",),href=reverse("event-list")),[],"A visitor must not be offered the signed-in Events action.")

    def test_04_catalogue_is_opt_in_and_has_every_state(self):
        """The catalogue is absent when disabled and renders actual component-state markup when enabled."""
        with self.settings(INTEVIA_DESIGN_CATALOGUE=False):
            self.assertEqual(self.client.get(reverse("f0-catalogue")).status_code,404,"The catalogue must be absent when disabled.")
        with self.settings(INTEVIA_DESIGN_CATALOGUE=True):
            response=self.client.get(reverse("f0-catalogue"))
            markup=Markup(response.content.decode())
            self.assertTrue([node for node in markup.select("button",disabled=None) if "aria-busy" not in node["attrs"]],"The catalogue must render a disabled non-loading button; a loading button cannot stand in for it.")
            self.assertTrue(markup.select("button",disabled=None,**{"aria-busy":"true"}),"The enabled catalogue must render a loading button with aria-busy=true.")
            self.assertTrue(markup.select("aside",classes=("notice","refusal"),role="alert"),"The enabled catalogue must render a refusal alert with its notice and refusal classes.")
            self.assertTrue(markup.select("div",classes=("participation-ring",)),"The enabled catalogue must render a participation ring element.")
            self.assertTrue(markup.select("input",**{"aria-invalid":"true"}),"The enabled catalogue must render an invalid field for its error state.")
            tables=markup.select("table")
            self.assertEqual(len(tables),2,"The catalogue must render both the theme-role and contrast tables.")
            for caption in ["Values from the single theme input","Foreground against background"]:
                self.assertTrue(any(node["text"].strip()==caption for table in tables for node in markup.select("caption",within=table)),"The catalogue is missing its named table: "+caption)
            for text in ["FICTIONAL DATA","Abstained","Anonymous participation","Control boundary","Your selection is kept."]:
                self.assertContains(response,text,msg_prefix="The catalogue must retain its fictional-data, answer, contrast and retained-entry explanations.")

    def test_05_anonymous_counts_never_render_people(self):
        """Anonymous participation discards names and retains counts with all four labelled answer symbols."""
        secret_names=[{"name":"Fictional Private Person","answer":"consented"}]
        vote=participation(secret_names,counts={"consented":1,"declined":1,"abstained":1,"pending":1},anonymous=True)
        markup=render_to_string("core/components/participation.html",{"vote":vote})
        self.assertNotIn("Fictional Private Person",markup,"Anonymous output must contain no names, even hidden ones.")
        self.assertEqual(vote["people"],[],"Anonymous presentation data must discard member objects before rendering.")
        for label in ["✓ Consented","✕ Declined","— Abstained","… Not yet"]:
            self.assertIn(label,markup,"Every answer needs a visible word and a non-colour symbol.")
        self.assertIn('participation-ring',markup,"Anonymous voting must use counts, even below the orbit threshold.")

    def test_06_threshold_is_configurable_and_names_remain_in_list(self):
        """The configurable orbit threshold preserves full-name lists and default Voting vocabulary."""
        people=[{"name":f"Fictional Long-Surname {i}","answer":"pending"} for i in range(10)]
        self.assertEqual(participation(people[:9])["mode"],"orbit","Nine participants must retain the orbit.")
        self.assertEqual(participation(people)["mode"],"ring","Ten participants must use the participation ring.")
        with self.settings(INTEVIA_ORBIT_MAX_MEMBERS=2):
            self.assertEqual(participation(people[:3])["mode"],"ring","The threshold must be a setting, not a fixed template decision.")
        markup=render_to_string("core/components/participation.html",{"vote":participation(people[:9])})
        self.assertIn(people[0]["name"],markup,"The list must retain full names when public participant data is supplied.")
        self.assertIn("Voting",markup,"Default interface vocabulary must come from the central lookup.")

    def test_07_refusal_stays_whole_and_next_action_precedes_retained_entry(self):
        """Refusals retain their full message and secondary-link URL before retained-entry detail."""
        message="You cannot change or retire the Coordinator office here. No changes have been made to the office."
        markup=render_to_string("core/components/notice.html",{"kind":"refusal","message":message,"next_url":"/history/","next_label":"Read history","retained":"Your selection is kept."})
        self.assertIn(message,markup,"A refusal must be shown in full without a softened substitute.")
        self.assertIn('notice refusal',markup,"A refusal must use its dedicated error presentation.")
        links=Markup(markup).select("a",classes=("button","primary"),href="/history/")
        self.assertEqual(len(links),1,"The refusal next step must render one primary-button link to its supplied history URL (WS2).")
        self.assertEqual(links[0]["text"].strip(),"Read history","The refusal next-action link must retain its supplied label.")
        self.assertLess(markup.index("Read history"),markup.index("Your selection is kept."),"The actionable next step must come before retained-entry detail.")

    def test_08_domain_variants_and_local_assets_only(self):
        """Both domain scopes omit the obsolete off class, enforce sign-in and retain Event routing/current state. Templates, CSS and JS stay local without network or storage."""
        for scope,route in [("organisation","f0-organisation"),("you","f0-you")]:
            body=self.client.get(reverse(route)).content.decode()
            self.assertNotIn('domain-item off',body,f'Reading the {scope} domains should omit the retired off class.')
            if scope == "organisation":
                events=Markup(body).select("a",classes=("domain-item",),href=reverse("event-list"))
                self.assertEqual(len(events),1,"The organisation domain row must contain one enabled Events link.")
                self.assertNotIn("off",events[0]["attrs"].get("class","").split(),"Enabled Events must not be greyed out with unavailable domains.")
            for domain in ["library","education","events","service","discussion"]:
                response=self.client.get(reverse("f0-domain",args=[scope,domain]))
                if scope == "organisation" and domain == "events":
                    self.assertRedirects(response,reverse("event-list"),fetch_redirect_response=False,msg_prefix="The organisation Events domain must redirect to its existing Event list.")
                else:
                    self.assertEqual(response.status_code,200,"An unfinished signed-in domain must explain its next stage: "+scope+"/"+domain)
        with patch("django.contrib.auth.middleware.get_user",return_value=AnonymousUser()):
            for domain in ["library","education","events","service","discussion"]:
                url=reverse("f0-domain",args=["you",domain])
                self.assertRedirects(self.client.get(url),reverse("login")+"?next="+url,fetch_redirect_response=False,msg_prefix="A visitor must sign in before opening a You-scoped domain: "+domain)
        with patch.object(views.EventReadService,"home",return_value=self.home),patch.object(views.EventReadService,"present_event",return_value=self.event):
            for route,args in [("event-list",[]),("event-detail",[self.event.event_id])]:
                markup=Markup(self.client.get(reverse(route,args=args)).content.decode())
                current=markup.select("a",classes=("domain-item",),**{"aria-current":"page"})
                self.assertEqual(len(current),1,"An Event page must mark exactly one current domain.")
                self.assertEqual(current[0]["attrs"].get("href"),reverse("event-list"),"The current domain on an Event page must be Events.")
        root=Path(__file__).resolve().parents[1]
        for path in sorted((root/"core/templates/core").rglob("*.html")):
            self.assertNotRegex(path.read_text(encoding="utf-8"),r"https?://|(?:href|src)=[\"']\s*//","Templates must not fetch external resources: "+str(path))
        css=(root/"core/static/core/f0.css").read_text(encoding="utf-8")
        self.assertNotRegex(css,r"https?://|url\([\"']?//","CSS must not fetch external resources.")
        js=(root/"core/static/core/f0.js").read_text(encoding="utf-8")
        self.assertNotRegex(js,r"https?://|fetch\s*\(|XMLHttpRequest|WebSocket|sendBeacon","F0 JavaScript must not reference external URLs or initiate network requests.")
        self.assertNotRegex(js,r"localStorage|sessionStorage|indexedDB|document\.cookie|caches\.","F0 must not add browser storage.")

    def test_keyboard_scrolling_reserves_space_for_fixed_navigation(self):
        """Check the served breakpoint rules. Chromium measures actual Tab positions."""
        css = (Path(__file__).resolve().parents[1] / "core/static/core/f0.css").read_text(encoding="utf-8")
        phone, breakpoint, desktop = css.partition("@media (min-width:64rem){")
        self.assertTrue(breakpoint, "The served shell must have its wide navigation breakpoint.")
        self.assertIn("html:has(.main-nav){scroll-padding-bottom:calc(var(--bar) + var(--safe) + var(--space-sm))}",
                      phone, "Phone keyboard scrolling must reserve the bottom navigation and focus gap.")
        self.assertIn("html:has(.domain-nav){scroll-padding-bottom:calc(var(--bar) + var(--domains) + var(--safe) + var(--space-sm))}",
                      phone, "Phone focus must reserve the domain bar even while scrolling has collapsed it.")
        self.assertIn("html:has(.main-nav){scroll-padding-bottom:0}", desktop,
                      "A wide side rail alone must not reserve space below the viewport.")
        self.assertIn("html:has(.domain-nav){scroll-padding-bottom:calc(var(--domains) + var(--space-sm))}",
                      desktop, "Wide keyboard scrolling must reserve the domain bar and focus gap.")


class LinkTargetTests(SimpleTestCase):
    """C1-297. Read the served rule; the VC measures the rendered pixel positions."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")

    def inline_rule(self):
        # Match the complete selector. An added :only-child would also match
        # the single anchor in "Read <a>the result</a> here".
        pattern = (
            r"(?:^|[{}])main :where\(([^()]*)\) "
            r"a:not\(\.button\):not\(\.nav-item\):not\(\.domain-item\)"
            r":not\(:where\(([^()]*)\)\)\{([^{}]*)\}"
        )
        match = re.search(pattern, self.sheet)
        self.assertIsNotNone(match, "Expected the inline content rule in the served sheet.")
        containers, standalone, body = match.groups()
        return set(containers.split(",")), set(standalone.split(",")), dict(
            declaration.split(":", 1) for declaration in body.split(";")
        )

    def test_fact_links_share_label_line(self):
        containers, _, style = self.inline_rule()
        self.assertTrue({"dt", "dd"} <= containers, "Fact labels and values must admit inline links.")
        self.assertEqual(style.get("display"), "inline")
        self.assertEqual(style.get("padding-block"), "0")
        self.assertEqual(style.get("min-height"), "0")

    def test_sentence_links_follow_the_text(self):
        containers, _, style = self.inline_rule()
        self.assertTrue({"p", "li", "blockquote"} <= containers, "Prose must admit inline links.")
        self.assertEqual(style.get("display"), "inline")
        self.assertEqual(style.get("padding-block"), "0")
        self.assertEqual(style.get("text-decoration-line"), "underline")

    def test_standalone_links_keep_the_touch_target(self):
        _, standalone, _ = self.inline_rule()
        self.assertSetEqual(standalone, {
            ".link-row a",
            ".discussion-topics>li>a", ".circle-list>li>a", ".history-row>a", "nav a",
        }, "Only the standalone action and navigation rows are exempt from inline prose styling.")
        self.assertIn(
            "main a:not(.button):not(.nav-item):not(.domain-item)"
            "{min-height:var(--touch);padding-block:var(--space-sm);display:inline-block}",
            self.sheet,
        )
        self.assertIn("--touch:2.75rem", self.sheet)

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        event = {"event_id": "event:sample", "attendance": {"history_available": True}}
        history = {"event_id": event["event_id"]}
        for template, context, routes in (
            ("event_list", {}, [reverse("shell")]),
            ("event_detail", {"event": event}, [reverse("event-list")]),
            ("attendance_detail", {"event": event}, [
                reverse("attendance-history", args=[event["event_id"]]),
                reverse("event-detail", args=[event["event_id"]]),
            ]),
            ("record_history", {"history": history}, [reverse("event-detail", args=[event["event_id"]])]),
        ):
            with self.subTest(template=template):
                page = Markup(render_to_string(f"core/{template}.html", context, request=request))
                targets = [node["attrs"]["href"] for node in page.select("a")
                           if "link-row" in node["parents"][-1]["attrs"].get("class", "").split()]
                self.assertCountEqual(targets, routes, "Each standalone Event action needs its target.")

    def test_link_only_paragraphs_have_action_containers(self):
        root = Path(__file__).resolve().parents[1]
        from os import walk
        templates = []
        for folder, directories, names in walk(root):
            directory = Path(folder)
            directories[:] = [name for name in directories if not name.startswith(".")
                              and name not in {"node_modules", "__pycache__"}
                              and not (directory / name / "pyvenv.cfg").is_file()]
            if "templates" in directory.relative_to(root).parts:
                templates.extend(directory / name for name in names if name.endswith(".html"))
        templates.sort()
        self.assertTrue(templates, "The check must discover project templates.")
        by_name = {path.as_posix().split("/templates/", 1)[1]: path for path in templates}
        include = re.compile(r"""{%\s*include\s+["']([^"']+)["']([^%]*)%}""")

        def expand(path, parents=()):
            source = path.read_text(encoding="utf-8")
            source = re.sub(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|{#.*?#}",
                            "", source, flags=re.DOTALL)

            def fragment(match):
                name, arguments = match.groups()
                if name == "core/components/button.html":
                    return "<a>action</a>" if re.search(r"\bhref=", arguments) else "<button>action</button>"
                child = by_name.get(name)
                if child and child not in (*parents, path):
                    return expand(child, (*parents, path))
                return ""

            return include.sub(fragment, source)

        def unmarked_rows(source):
            page = Markup(source)
            missing = []
            for tag in ("p", "li"):
                for row in page.select(tag):
                    links = page.select("a", within=row)
                    link_text = "".join(link["text"] for link in links)
                    if not links or "".join(row["text"].split()) != "".join(link_text.split()):
                        continue
                    def protected(link):
                        parents = link["parents"]
                        if any(n["tag"] == "nav" or "link-row" in n["attrs"].get("class", "").split() for n in parents):
                            return True
                        if "history-row" in parents[-1]["attrs"].get("class", "").split():
                            return True
                        return (parents[-1]["tag"] == "li" and len(parents) >= 2
                                and bool({"discussion-topics", "circle-list"} & set(parents[-2]["attrs"].get("class", "").split())))
                    if not all(protected(link) for link in links):
                        missing.append((tag, row["text"].strip()))
            return missing

        probe = '<p><a>First</a></p><li><a>Second</a></li><li>See <a>also</a>.</li>'
        self.assertEqual(unmarked_rows(probe), [("p", "First"), ("li", "Second")])
        missing = []
        for path in templates:
            source = re.sub(r"{%.*?%}", "", expand(path), flags=re.DOTALL)
            missing.extend((str(path.relative_to(root)), tag, text) for tag, text in unmarked_rows(source))
        self.assertEqual(missing, [], "Link-only paragraphs and list items need standalone action targets.")


class PreparationPromptStyleTests(SimpleTestCase):
    def test_prompt_has_teal_stripe_and_surface_in_served_css(self):
        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        from tests.test_uc1_render import declarations

        style = declarations(sheet, ".card.prompt")
        self.assertEqual(style.get("border-left-color"), "var(--color-accent)",
                         "The prompt must keep INTEVIA's teal edge.")
        self.assertEqual(style.get("background-color"), "var(--color-accent-soft)",
                         "The prompt must set its teal surface as a colour only, so the shared glass stays on it.")
        self.assertNotIn("background", style, "A background shorthand on the prompt would remove the shared glass.")

    def test_card_final_action_row_has_no_bottom_margin(self):
        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        self.assertIn(".card>.discussion-actions:last-child{margin-block-end:0}", sheet)
        rule = re.search(r"\.discussion-actions\{([^}]+)\}", sheet)
        self.assertIn("margin-block:32px", rule[1])
        self.assertIn("flex-wrap:wrap", rule[1])


class BoardVoteStyleTests(SimpleTestCase):
    def test_speech_glass_and_response_row_in_the_served_theme(self):
        from tests.test_uc1_render import declarations

        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        glass = declarations(sheet, ".panel,.event-item,.card,.notice,.circle-list,.org-chip")
        self.assertIn("linear-gradient", glass.get("background-image", ""), "The shared glass needs a face highlight.")
        self.assertIn("inset", glass.get("box-shadow", ""), "The shared glass needs a rim and shadow.")
        self.assertEqual(glass.get("--glass-ink"), "var(--color-primary)", "A card's glass is tinted with the human's purple.")
        self.assertEqual(declarations(sheet, ".card.prompt,.notice").get("--glass-ink"), "var(--color-accent)",
                         "INTEVIA's and CARE's voice box is tinted with teal.")
        row = declarations(sheet, ".clarity-responses")
        self.assertEqual((row.get("display"), row.get("flex-wrap")), ("flex", "wrap"), "The closed controls share a wrapping row.")
        self.assertEqual(declarations(sheet, ".notice.refusal,.notice.error").get("--glass-ink"), "var(--color-danger)",
                         "Stop confirmations use the danger colour in both themes.")
        self.assertEqual(declarations(sheet, "#vote .vote-reason").get("background-color"), "var(--color-primary-soft)",
                         "A member's declaration uses the violet surface.")


class DesignLanguageStyleTests(SimpleTestCase):
    """C1-378. One corner, one glass and one voice box, all from the shared styles (HG captures CC, CB, CA, CT, CY)."""

    def sheet(self):
        return Path(finders.find("core/f0.css")).read_text(encoding="utf-8")

    def template(self, name):
        root = Path(__file__).resolve().parents[1] / "core/templates/core"
        return (root / name).read_text(encoding="utf-8")

    def rules_naming(self, selector):
        """Read the declarations of every rule whose selector list names this selector.

        The pinned compiler may write one rule alone or merge it into a list with others
        that share its declarations; a comma inside brackets, as in :is(a,b), does not split a list.
        """
        found = {}
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", self.sheet()):
            names, depth, start = [], 0, 0
            for index, char in enumerate(match[1]):
                depth += (char == "(") - (char == ")")
                if char == "," and depth == 0:
                    names.append(match[1][start:index].strip())
                    start = index + 1
            names.append(match[1][start:].strip())
            if selector in names:
                for declaration in match[2].split(";"):
                    name, sep, value = declaration.partition(":")
                    if sep:
                        found[name.strip()] = value.strip()
        return found

    def test_dl_01_cards_lists_and_voice_boxes_share_the_one_corner(self):
        from tests.test_uc1_render import declarations

        sheet = self.sheet()
        for selector, what in ((".panel,.event-item,.card", "Cards and panels"), (".notice", "INTEVIA's voice box"),
                               (".circle-list", "The Circle and office lists")):
            self.assertEqual(declarations(sheet, selector).get("border-radius"), "var(--radius-sm)",
                             what + " must take the one 8 px corner.")
        self.assertNotIn("--radius-card", sheet, "The 20 px corner token must be gone, so one corner remains.")

    def test_dl_02_the_glass_is_shared_and_no_vote_only_copy_remains(self):
        sheet = self.sheet()
        self.assertNotIn("vote-glass", sheet, "The vote section must have no glass rule of its own.")
        self.assertNotIn("--vote-", sheet, "The vote section must have no glass variables of its own.")
        self.assertIn("--glass-shine:#ffffff18", sheet, "Dark mode must set the shared glass's softer shine.")
        root = Path(__file__).resolve().parents[1] / "core/templates/core"
        users = sorted(str(path.relative_to(root)) for path in root.rglob("*.html")
                       if "vote-glass" in path.read_text(encoding="utf-8"))
        self.assertEqual(users, [], "No template may still ask for the vote-only glass class.")

    def test_dl_03_a_notice_kind_keeps_the_shared_glass(self):
        from tests.test_uc1_render import declarations

        sheet = self.sheet()
        for selector in (".notice.success", ".notice.warning", ".notice.refusal,.notice.error", ".notice.pending"):
            style = declarations(sheet, selector)
            self.assertNotIn("background", style,
                             selector + " must not use the background shorthand: it would remove the shared glass.")
            self.assertTrue(style.get("background-color"), selector + " must still set its own surface colour.")

    def test_dl_04_cares_observation_and_condition_boxes_are_the_voice_box(self):
        from tests.test_uc1_render import declarations

        self.assertIn('<aside class="notice care office-observation" aria-label="CARE observation">',
                      self.template("components/office_provision.html"),
                      "CARE's observation must be the teal voice box, marked as CARE's voice.")
        self.assertIn('<section class="notice care" aria-labelledby="settings-assistance">', self.template("organisation_settings.html"),
                      "The CARE assistance box must be the teal voice box, marked as CARE's voice.")
        self.assertIn('<section class="notice" aria-labelledby="status-heading">', self.template("circle_page.html"),
                      "The Operating status box states a condition, so it must be the teal voice box.")
        own = declarations(self.sheet(), ".office-observation")
        self.assertEqual(set(own), {"overflow-wrap"},
                         "The observation must take its box from .notice and keep only its own wrapping.")
        self.assertEqual(self.rules_naming(".notice :is(h3,.meta,.help,.lede,dt)").get("color"), "inherit",
                         "Every word in the voice box must take the box's ink, whichever rule list the compiler writes it in.")

    def test_dl_05_cares_headings_are_sans_and_other_box_headings_keep_the_serif(self):
        care = self.rules_naming(".notice.care :is(h2,h3)")
        self.assertEqual((care.get("font-family"), care.get("font-size"), care.get("font-weight")),
                         ("var(--font-sans)", "var(--text-base)", "var(--weight)"),
                         "Where CARE speaks, the box heading must be bold sans at body size.")
        self.assertNotIn("color", care, "CARE's heading must take the box's teal ink, not a colour of its own.")
        plain = self.rules_naming(".notice h2")
        self.assertEqual(plain.get("color"), "inherit", "A heading in any INTEVIA box must take the box's ink.")
        for own in ("font-family", "font-size", "font-weight"):
            self.assertNotIn(own, plain, "Outside CARE's boxes a box heading must keep the page's serif heading: no " + own + ".")

    def test_dl_06_unavailable_pages_speak_in_the_red_refusal_box(self):
        """AN. Each private alert contains the explanation and its one authorised return."""
        from uuid import uuid4

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        owner = {"full_name": "Alder Beck Trust", "organism_uuid": uuid4()}
        for template, context, way_back in (
            ("discussion_unavailable", {"back_organisation": owner}, "Back to Alder Beck Trust"),
            ("discussion_unavailable", {}, "Your organisations in INTEVIA"),
            ("office_unavailable", {"back_organisation": owner}, "Back to Alder Beck Trust"),
            ("office_unavailable", {}, "Your organisations in INTEVIA"),
            ("organisation_unavailable", {}, "Your organisations in INTEVIA"),
        ):
            with self.subTest(template=template, way_back=way_back):
                page = Markup(render_to_string(f"core/{template}.html", context, request=request))
                main, = page.select("main")
                boxes = page.select("div", within=main, classes=("notice", "refusal"), role="alert")
                self.assertEqual(len(boxes), 1, "An unavailable page must say its words in one red refusal box.")
                said = [p for p in page.select("p", within=main) if "link-row" not in p["attrs"].get("class", "").split()]
                self.assertTrue(said, "The page must still say why it is unavailable.")
                for paragraph in said:
                    self.assertTrue(any(parent is boxes[0] for parent in paragraph["parents"]),
                                    "INTEVIA's words must sit inside the refusal box: " + paragraph["text"].strip())
                links = page.select("a", within=main)
                ways = [(a["text"].strip(), a["attrs"].get("class")) for a in links]
                self.assertEqual(ways, [(way_back, "button secondary")],
                                 "The private page must have just one secondary return.")
                self.assertTrue(any(parent is boxes[0] for parent in links[0]["parents"]),
                                "The way back must sit inside the same red alert as the explanation.")
                expected = (reverse("organisation_home", args=(owner["organism_uuid"],))
                            if context.get("back_organisation") else reverse("f0-organisation"))
                self.assertEqual(links[0]["attrs"].get("href"), expected,
                                 "Only a released organisation may replace the neutral destination.")


class PostQuoteStyleTests(SimpleTestCase):
    def test_served_quote_rule_disclosure_and_touch_target(self):
        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        def declarations(selector):
            match = re.search(re.escape(selector) + r"\{([^}]+)\}", sheet)
            self.assertIsNotNone(match, selector)
            return dict(pair.split(":", 1) for pair in match[1].split(";"))

        quote = declarations(".post-quote")
        self.assertEqual(quote.get("border-inline-start"), "3px solid var(--color-line)")
        self.assertEqual(quote.get("padding-inline-start"), "var(--space-md)")
        self.assertEqual(declarations(".post-quote summary").get("min-height"), "var(--touch)")
        self.assertIn("--touch:2.75rem", sheet)
        self.assertEqual(declarations(".post-quote summary").get("grid-row"), "2")
        hidden = ".post-quote:has(>details[open])>.quote-preview,.post-quote details[open] .quote-more,.post-quote details:not([open]) .quote-less"
        self.assertIn(hidden + "{display:none}", sheet)

    def test_quote_summary_uses_a_pointer(self):
        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        rule = re.search(r"\.post-quote summary\{([^}]+)\}", sheet)
        self.assertIsNotNone(rule, "The served stylesheet must style the quote control.")
        declarations = dict(pair.split(":", 1) for pair in rule[1].split(";"))
        self.assertEqual(declarations.get("cursor"), "pointer", "The quote control must show the pointer.")


class CardFootStyleTests(SimpleTestCase):
    def test_last_text_has_no_extra_margin_in_served_cards(self):
        sheet = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        selector = "@scope(.card){:is(p,blockquote):last-child:not(:where(:scope :not(:last-child) *))"
        rule = re.search(re.escape(selector) + r"\{([^}]+)\}", sheet)
        self.assertIsNotNone(rule, "The served rule must reach only the final text branch of each card.")
        declarations = dict(pair.split(":", 1) for pair in rule[1].split(";"))
        self.assertEqual(declarations.get("margin-block-end"), "0", "Final text must end at the card padding.")


def installed_browser():
    browser_names = ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge")
    browser = os.environ.get("CHROME_BIN") or next(
        (path for name in browser_names if (path := shutil.which(name))), None)
    if not browser:
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            directory = os.environ.get(variable)
            if directory:
                for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                    path = Path(directory) / relative
                    if path.is_file():
                        browser = str(path)
                        break
            if browser:
                break
    return browser


class CareReplyLinkStyleTests(SimpleTestCase):
    def test_content_links_buttons_and_navigation_frames_in_both_modes(self):
        """Both modes keep content and notice links violet, buttons distinct, inactive domains muted, matching frame surfaces and borders, and both current tabs in secondary glass with a thick top edge."""
        sheet = Path(finders.find("core/f0.css")).resolve().as_uri()
        browser = installed_browser()
        self.assertTrue(browser, "Reading compiled link colours needs Chrome, Chromium or Edge. Set CHROME_BIN to its executable.")
        kinds = ("info", "success", "warning", "refusal", "error", "pending", "care")
        notices = "".join(
            f'<aside class="notice {kind}"><a id="{kind}" href="#law">Policy</a></aside>' for kind in kinds)
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory, "colours.html")
            page.write_text(f"""<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="{sheet}">
                <nav class="main-nav"><a href="#" class="nav-item" id="nav">Home</a>
                <a href="#" class="nav-item" id="nav-current" aria-current="page" aria-label="Organisation"><span class="org-full">Organisation</span><span class="org-short" aria-hidden="true">Org.</span></a></nav>
                <main><a href="#" id="content">Law</a>{notices}
                <a class="button secondary" href="#" id="glass">Secondary</a><a class="button" href="#" id="button">Back</a>
                <aside class="notice care"><a class="button" href="#" id="care-button">Back</a></aside></main>
                <nav class="domain-nav"><a href="#" class="domain-item" id="domain">Events</a>
                <a href="#" class="domain-item" id="domain-current" aria-current="page">Events</a>
                <a href="#" class="domain-item" id="off">Library</a></nav>
                <pre id="observed"></pre><script>
                const root = document.documentElement;
                const read = () => Object.fromEntries([...document.querySelectorAll('a[id]')]
                    .map(a => [a.id, getComputedStyle(a).color]));
                const modes = {{}};
                for (const mode of ['light','dark']) {{
                    root.dataset.mode = mode;
                    modes[mode] = read();
                    const paint = id => {{
                        const s = getComputedStyle(document.getElementById(id));
                        return [s.backgroundImage, s.boxShadow, s.borderLeftColor];
                    }};
                    modes[mode].glass = ['glass','nav-current','domain-current'].map(paint);
                    const band = sel => getComputedStyle(document.querySelector(sel));
                    const side = band('.main-nav'), domains = band('.domain-nav');
                    modes[mode].frames = [domains.backgroundColor, domains.borderTopColor, side.backgroundColor, side.borderRightWidth==='0px' ? side.borderTopColor : side.borderRightColor];
                    modes[mode].outlines = ['nav-current', 'domain-current'].map(id => {{
                        const tab = getComputedStyle(document.getElementById(id));
                        return [tab.borderTopStyle, tab.borderTopWidth, tab.borderTopColor];
                    }});
                    root.style.setProperty('--color-primary', 'rgb(10, 20, 30)');
                    modes[mode].withChangedPrimary = read();
                    root.style.removeProperty('--color-primary');
                }}
                document.getElementById('observed').textContent = JSON.stringify(modes);
                </script>""", encoding="utf-8")
            args = [browser, "--headless", "--disable-gpu", "--disable-dev-shm-usage",
                    "--disable-extensions", "--no-first-run", "--dump-dom",
                    f"--user-data-dir={Path(directory, 'profile')}"]
            if hasattr(os, "getuid") and os.getuid() == 0:
                args.append("--no-sandbox")
            result = subprocess.run([*args, page.as_uri()], capture_output=True, timeout=25, check=True)
        payload = re.search(rb'<pre id="observed">(\{[^<]+\})</pre>', result.stdout)
        self.assertIsNotNone(payload, "Loading the served stylesheet should report browser-computed link colours for both modes.")
        observed = json.loads(payload[1])
        for mode, muted, primary in (("light", "rgb(102, 92, 112)", "rgb(75, 0, 130)"),
                                     ("dark", "rgb(167, 169, 196)", "rgb(201, 178, 255)")):
            colours = observed[mode]
            for item in ("nav", "nav-current", "domain", "domain-current", "off"):
                expected = primary if item in ("nav-current", "domain-current") else muted
                with self.subTest(mode=mode, item=item):
                    self.assertEqual(colours[item], expected,
                                     f"Opening the {mode} shell should show {item} in {expected}; got {colours[item]}.")
            for tab, edge in zip(("Organisation", "current domain"), colours["outlines"], strict=True):
                self.assertEqual(edge, ["solid", "4px", primary], f"Opening the {mode} shell should mark {tab} with a 4px violet top edge. Got {edge}.")
            self.assertEqual(colours["frames"][:2], colours["frames"][2:], f"Opening {mode} should give both frames the same surface and border. Got {colours['frames']}.")
            button, side, domain = colours["glass"]
            self.assertEqual((side, domain), (button, button), f"Opening {mode} should paint both current tabs as secondary glass. Got {side} and {domain}.")
            for item in ("content", *kinds):
                with self.subTest(mode=mode, item=item):
                    self.assertEqual(colours[item], primary,
                                     f"Reading the {mode} {item} link should show {primary}; got {colours[item]}.")
                    changed = colours["withChangedPrimary"][item]
                    self.assertEqual(changed, "rgb(10, 20, 30)",
                                     f"Changing --color-primary should recolour the {mode} {item} link; got {changed}.")
            self.assertEqual(colours["withChangedPrimary"]["button"], colours["button"],
                             f"Changing the content-link colour in {mode} should preserve the button ink "
                             f"{colours['button']}; got {colours['withChangedPrimary']['button']}.")
            self.assertEqual(colours["care-button"], colours["button"],
                             f"Rendering a button link inside CARE in {mode} should retain {colours['button']}; "
                             f"got {colours['care-button']}.")

    def test_care_command_row_spaces_visible_ink_equally_on_both_sides(self):
        """A CARE row before help retains its ink adjustment, leaving terminal rows to the general card rule."""
        css = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        self.assertIn(".notice.care .link-row:has(>.button):not(:last-child){margin-block-start:1.3125rem}", css)


class CircleReasonPresentationTests(SimpleTestCase):
    def fragment(self, **changes):
        from core.circle_join import _GUIDANCE, AskForm

        context = {
            "organisation": {"organism_uuid": "11111111-1111-4111-8111-111111111111"},
            "circle": {"circle_uuid": "22222222-2222-4222-8222-222222222222"},
            "organisation_url": "/organisation/",
            "applications": {"ask": "fixture", "form": AskForm(), "guidance": _GUIDANCE},
        }
        return render_to_string("core/components/circle_applications.html", context | changes,
                                request=RequestFactory().get("/"))

    def test_reason_help(self):
        """JR01: the required question explains its audience before the folded retention and phone advice."""
        tree = Markup(self.fragment())
        area, = tree.select("textarea", name="message")
        label, = tree.select("label", **{"for": area["attrs"]["id"]})
        self.assertEqual(label["text"].strip(), "Why do you want to join this Circle?", "Ask the ruled question.")
        shown, = tree.select("p", id=area["attrs"]["aria-describedby"])
        self.assertFalse(any(p["tag"] == "details" for p in shown["parents"]), "Show readers before expansion.")
        self.assertIn("You and this Circle’s Coordinators can read your reason, including future Coordinators.",
                      shown["text"], "State the audience beside the question.")
        details, = tree.select("details", classes=("field-guidance",))
        self.assertNotIn("open", details["attrs"], "Keep the longer advice folded initially.")
        for line in (
            "Read more",
            "After a decision, only you and this Circle’s Coordinators, including future Coordinators, can read your reason.",
            "If you withdraw, your reason stays in the record but no one is shown it.",
            "On a phone, you can tap the microphone on your keyboard and speak your reason.",
        ):
            self.assertIn(line, details["text"], "Read more must carry the agreed reader and retention guidance.")

    def test_return_label(self):
        """JR02: the Circle return follows the last section independently of the notice’s own return."""
        from tests.test_uc1_organisation_pages import (
            OrganisationPresentationTests,
            member_url,
        )

        self.assertFalse(Markup(self.fragment()).select("a", href="/organisation/"),
                         "The normal requests panel must not own the page return.")
        notice = Markup(self.fragment(parts=("a", "b", "c", "d", "e"), receipt="closed"))
        self.assertEqual([n["text"].strip() for n in notice.select("a", href="/organisation/")],
                         ["Back to organisation"], "Keep the closed notice’s own return.")
        fixture = OrganisationPresentationTests()
        fixture.setUp()
        destination = member_url(fixture.owner["organism_uuid"])
        # The page's Support link asks whether this Circle is a Support team's (support_ui.py l.14). This test has
        # no database: no Circle is found, so no team link is drawn.
        lookup = patch("core.templatetags.support_ui.models.Circle.objects")
        lookup.start().filter.return_value.first.return_value = None
        self.addCleanup(lookup.stop)
        for detail in (None, {"state": "ACTIVE", "deadline": None}):
            tree = Markup(fixture.read(detail=detail).content.decode())
            main, = tree.select("main")
            buttons = tree.select("a", within=main, href=destination, classes=("button", "secondary"))
            self.assertEqual([b["text"].strip() for b in buttons], ["Back to organisation"],
                             "Even without a requests panel the page needs one secondary return.")
            sections = tree.select("section", within=main)
            self.assertGreater(tree.nodes.index(buttons[0]), tree.nodes.index(sections[-1]),
                               "The return belongs after the final section, including Operating status.")

    def measure(self, probe):
        browser = installed_browser()
        self.assertTrue(browser, "Set CHROME_BIN to a Chromium browser to measure the rendered form.")
        sheet = Path(finders.find("core/f0.css")).resolve().as_uri()
        script = Path(finders.find("core/f0.js")).resolve().as_uri()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, "form.html")
            target.write_text(
                '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="' + sheet + '">'
                + self.fragment() + '<pre id="observed"></pre><script src="' + script + '"></script>'
                + '<script>const field = document.querySelector("textarea");'
                + 'document.querySelector("#observed").textContent = JSON.stringify((() => {'
                + probe + '})());</script>', encoding="utf-8",
            )
            args = [browser, "--headless", "--disable-gpu", "--disable-extensions", "--no-first-run",
                    "--window-size=390,844", "--dump-dom", f"--user-data-dir={Path(directory, 'profile')}"]
            if hasattr(os, "getuid") and os.getuid() == 0:
                args.append("--no-sandbox")
            result = subprocess.run([*args, target.as_uri()], check=True, capture_output=True, timeout=25)
        observed = re.search(rb'<pre id="observed">([^<]+)</pre>', result.stdout)
        self.assertIsNotNone(observed, "The browser must return a measurement from the real form.")
        return json.loads(observed[1])

    def test_live_reason_count(self):
        """JR03: editing the reason updates the trimmed character count and reveals the approaching maximum."""
        counts = self.measure(r"""
            const counter = field.nextElementSibling;
            const samples = [counter.textContent];
            for (const value of ["  🌱\nx\t", "x".repeat(899), "x".repeat(900), "x".repeat(1000), ""]) {
                field.value = value;
                field.dispatchEvent(new Event("input", {bubbles:true}));
                samples.push(counter.textContent);
            }
            return samples;
        """)
        self.assertEqual(counts, [
            "0 of at least 180 characters", "3 of at least 180 characters", "899 of at least 180 characters",
            "900 of at least 180 characters (maximum 999)", "1000 of at least 180 characters (maximum 999)",
            "0 of at least 180 characters",
        ], "Count Unicode characters on each edit, including paste and removal.")

    def test_last_row_gap(self):
        """JR04: the Ask row starts one 24 px gap below the field whether its guidance is folded or open."""
        gaps = self.measure("""
            const block = field.closest(".field");
            const row = block.nextElementSibling;
            return [false, true].map(open => {
                block.querySelector("details").open = open;
                return row.getBoundingClientRect().top - block.getBoundingClientRect().bottom;
            });
        """)
        for gap in gaps:
            self.assertAlmostEqual(gap, 24, delta=1, msg="OA1 keeps 24px between the guided field and the Ask row.")


class CircleActivityPresentationTests(SimpleTestCase):
    def test_month_disclosures(self):
        """MR01: only the latest month opens and earlier years enclose their own collapsed months."""
        from datetime import date

        years = [
            {"year": "2027", "months": [
                {"month": date(2027, 2, 1), "size": 5, "answered": 3, "has_votes": True},
                {"month": date(2027, 1, 1), "size": 4, "answered": 0, "has_votes": False},
            ]},
            {"year": "2026", "months": [{"month": date(2026, 12, 1), "size": 1, "answered": 0, "has_votes": True}]},
        ]
        tree = Markup(render_to_string("core/components/circle_activity.html",
                                      {"activity": {"years": years}}))
        panels = tree.select("details")
        labels = [s["text"].strip() for s in tree.select("summary")]
        self.assertEqual(labels, ["February 2027 · 5 members", "January 2027 · 4 members",
                                  "2026", "December 2026 · 1 member"],
                         "Keep month sizes visible at the right level, newest first.")
        self.assertEqual(["open" in panel["attrs"] for panel in panels], [True, False, False, False],
                         "Only the current month starts open.")
        self.assertIs(panels[-1]["parents"][-1], panels[-2], "The previous year must own its months.")
        facts = [dd["text"].strip() for dd in tree.select("dd", within=panels[0])]
        self.assertEqual(facts, [
            "3 of 5 members", "We can't yet show this. Events are not yet linked to Circles.",
            "We can't yet show this. Completed work is not yet recorded.",
        ], "Keep the two unavailable sources distinct from a measured share.")

    def test_no_vote_and_no_answers(self):
        """MR02: an empty voting month is distinct from a closed vote with no respondents."""
        from datetime import date

        rows = [
            {"month": date(2027, 2, 1), "size": 5, "answered": 0, "has_votes": False},
            {"month": date(2027, 1, 1), "size": 5, "answered": 0, "has_votes": True},
            {"month": date(2026, 12, 1), "size": 0, "answered": 0, "has_votes": False},
        ]
        years = [{"year": "2027", "months": rows[:2]}, {"year": "2026", "months": rows[2:]}]
        tree = Markup(render_to_string("core/components/circle_activity.html", {"activity": {"years": years}}))
        facts = [dd["text"].strip() for dd in tree.select("dd")]
        self.assertEqual(facts[::3], ["No Circle votes closed this month.", "0 of 5 members",
                                     "No Circle votes closed this month."],
                         "Only a vote that closed can show zero turnout.")
