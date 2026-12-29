"""Check Glossary link isolation and escaping across template renders."""

from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.template import Context, Engine, Template
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse
from django.utils.html import escape

from core import glossary
from core.templatetags import f0_ui
from tests.glossary_read import ReadingMarkup
from tests.test_f0_ui import Markup


def _page(source, **includes):
    engine = Engine(
        libraries={"f0_ui": "core.templatetags.f0_ui"},
        loaders=[("django.template.loaders.locmem.Loader", includes)],
    )
    return engine.from_string(source)


class GlossaryBoundaries(SimpleTestCase):
    def test_response_reset(self):
        """U2B-01. Neither CARE nor ILC is spent by a previous render of the same page and context."""
        page = _page('{% load f0_ui %}{% glossary_term "CARE" %} {% glossary_term "ILC" %}')
        context = Context()
        for turn in ("first", "next"):
            html = page.render(context)
            for term in ("CARE", "ILC"):
                with self.subTest(response=turn, term=term):
                    target = f'href="{reverse("glossary")}#{term.lower()}"'
                    self.assertIn(target, html,
                                  f"The {turn} response needs its own {term} link. A previous page must not use it up.")

    def test_included_terms(self):
        """U2B-02. Normal and isolated includes share the parent page’s first CARE and ILC links."""
        page = _page(
            '{% extends "frame" %}{% load f0_ui %}{% block body %}'
            '{% include "first" only %}|{% include "again" %}|'
            '{% glossary_term "CARE" %}|{% glossary_term "ILC" %}{% endblock %}',
            frame='{% load f0_ui %}{% glossary_term "ILC" %}|{% block body %}{% endblock %}',
            first='{% load f0_ui %}{% glossary_term "CARE" %}|{% glossary_term "ILC" %}',
            again='{% load f0_ui %}{% glossary_term "CARE" %}',
        )
        parts = page.render(Context()).split("|")
        uses = ("ILC", "CARE", "ILC", "CARE", "CARE", "ILC")
        self.assertEqual(len(parts), len(uses), "Each marked location must still have its own output.")
        for position, (term, part) in enumerate(zip(uses, parts)):
            with self.subTest(location=position, term=term):
                if position == uses.index(term):
                    target = f'href="{reverse("glossary")}#{term.lower()}"'
                    self.assertEqual(part.count(target), 1,
                                     f"The first {term} needs exactly one definition link. Saw {part!r}.")
                else:
                    self.assertEqual(part, term,
                                     f"A later {term} must be plain. An include must not start a new page.")

    def test_escaped_text(self):
        """U2B-03. Definition text and neighbouring member words stay escaped in the rendered fragment."""
        definition = 'A "quoted" phrase & <example>'
        member = 'ILC & CARE <member wording>'
        entry = next(row for row in glossary.ENTRIES if row.term == "CARE")
        with patch.object(glossary, "ENTRIES", (entry._replace(expansion=definition),)):
            page = _page('{% load f0_ui %}{% glossary_term "CARE" %}<p>{{ words }}</p>')
            html = page.render(Context({"words": member}))
        self.assertNotIn(definition, html, "Unescaped definition text can change the link markup.")
        self.assertIn(f'aria-label="CARE — {escape(definition)}.', html,
                      "The quoted expansion must stay inside the accessible name.")
        self.assertIn(f'>{escape(definition)}</span>', html,
                      "The expansion must be text in the tooltip, even when it contains angle brackets.")
        self.assertIn(f'<p>{escape(member)}</p>', html,
                      "The member's own words must remain escaped text, including both terms.")

    def test_first_closed_care_reply(self):
        """U2B-04. Only an unspent CARE gets one introduction before closed replies, outside controls, leaving ILC available."""
        page = Template(
            '{% load f0_ui %}{% if prior %}<h2>{% glossary_term "CARE" %}</h2>{% endif %}'
            '{% for post in posts %}{% include "core/components/care_reply.html" %}{% endfor %}'
            '<p>{% glossary_term "CARE" %} {% glossary_term "ILC" %}</p>'
        )
        posts = [{"care_card": {"enabled": False, "label": "Observation"},
                  "post_uuid": uuid4(), "version_number": 1, "markdown": "An earlier observation."}
                 for _ in range(2)]
        for prior in (False, True):
            with self.subTest(earlier_definition=prior):
                html = page.render(Context({"prior": prior, "posts": posts, "topic": {"thread_uuid": uuid4()},
                                            "board_org": uuid4(), "board_circle": uuid4()}))
                dom = ReadingMarkup(html)
                summaries = dom.select("summary")
                self.assertEqual([n["text"] for n in summaries], ["CARE · Observation"] * 2,
                                 "Both replies must retain their own disclosure.")
                lines = [p for p in dom.select("p") if p["text"] == "This reply is from CARE."]
                self.assertEqual(len(lines), 0 if prior else 1,
                                 "Only the first unintroduced closed reply needs a line.")
                links = dom.select("a", href=reverse("glossary") + "#care")
                self.assertEqual(len(links), 1, "The page must spend CARE exactly once.")
                link = links[0]
                owner = dom.select("h2")[0] if prior else lines[0]
                self.assertTrue(any(p is owner for p in link["parents"]),
                                "The first use owns the link, never a later mention.")
                self.assertLess(dom.nodes.index(link), dom.nodes.index(dom.select("aside")[0]),
                                "The definition must precede the first closed reply.")
                self.assertFalse(any(p["tag"] in {"a", "button", "summary", "label", "select", "textarea"}
                                     or p["attrs"].get("role") in {"button", "link"} for p in link["parents"]),
                                 "A definition must never sit inside a control.")
                self.assertEqual(len(dom.select("a", href=reverse("glossary") + "#ilc")), 1,
                                 "Introducing CARE must leave the first ILC link available.")

    def test_closed_provision_cannot_spend_care(self):
        """U2B-05. An observation inside a closed citation cannot spend the next visible CARE link."""
        page = Template(
            '{% load f0_ui %}{% include "core/components/office_provisions.html" with groups=groups only %}'
            '<p>{% glossary_term "CARE" %}</p>'
        )
        row = {"label": "Provision", "provision": {"status": "cited_at_definition", "clause": "Earlier rule"},
               "observation": {"label": "CARE", "words": "Earlier observation"}}
        html = page.render(Context({"groups": [{"rows": [row]}]}))
        hidden, boundary, visible = html.partition("</section>")
        target = f'href="{reverse("glossary")}#care"'
        self.assertTrue(boundary and "<details" in hidden and ">CARE</p>" in hidden,
                        f"The earlier observation must be plain in its closed provision. Saw {hidden!r}.")
        self.assertNotIn(target, hidden, "A closed citation must not take the definition link.")
        self.assertIn(target, visible, "The first visible CARE after the citation needs its own link.")

    def test_only_the_setting_action_spends_the_care_link(self):
        """U2B-06. An unrelated CARE prefix stays escaped and leaves the first link for the setting."""
        page = Template('{% include "core/components/office_timeline.html" %}')
        at = datetime(2026, 12, 4, tzinfo=timezone.utc)
        other = "CARE <A & B>"
        rows = [
            {"action": other, "at": at},
            {"action": "CARE assistance turned on", "setting_change": True, "at": at},
        ]
        html = page.render(Context({"rows": rows, "total": 2, "paging": {"total": 2}}))
        self.assertIn(f"<strong>{escape(other)}</strong>", html,
                      "An unrelated action must remain plain escaped text even when it starts with CARE.")
        dom = Markup(html)
        actions = dom.select("strong")
        target = reverse("glossary") + "#care"
        links = [len(dom.select("a", within=node, href=target)) for node in actions]
        self.assertEqual(links, [0, 1],
                         "Only the real setting change should carry the first CARE link.")

    def test_definitions_outside_controls(self):
        """U2B-07. Adoption, Off observation and Off reply history keep definitions outside action controls."""
        # Parse the emitted source before browser error recovery can separate nested anchors.
        engine = Engine(
            libraries={"f0_ui": "core.templatetags.f0_ui", "tz": "django.templatetags.tz"},
            loaders=[
                ("django.template.loaders.locmem.Loader", {"core/base.html": "{% block content %}{% endblock %}"}),
                "django.template.loaders.app_directories.Loader",
            ],
        )
        org, office, binding, key = (uuid4() for _ in range(4))
        at = datetime(2026, 12, 4, tzinfo=timezone.utc)
        common = {"org": org, "office": office, "office_return": None, "read_at": at}
        times = {"effective_at": at, "recorded_at": at}
        target = reverse("ilc_office_entry", args=(org, office, "law_adoption", key))
        cases = (
            ("ilc_adoption_act", "ilc", "View in ILC", {
                "act": {"binding": binding, "version": 1}, "event": times, "key": key,
            }),
            ("ilc_office_entry", "care", "Show CARE observation", {
                "entry": dict(times, state="released", observation=True, enabled=False,
                              kind="CARE · Observation", binding=binding, version=1, clause="A rule"),
            }),
            ("care_version", "care", "CARE · Observation", {
                "topic": {"thread_uuid": uuid4()}, "board_org": org, "board_circle": uuid4(),
                "post": {"care_card": {"enabled": False, "label": "Observation"},
                         "post_uuid": uuid4(), "version_number": 1, "version_recorded_at": at},
            }),
        )
        for name, anchor, label, data in cases:
            with self.subTest(template=name):
                template = engine.get_template(f"core/{name}.html")
                dom = Markup(template.render(Context(common | data)))
                actions = dom.select("a", href=target) if anchor == "ilc" else dom.select("summary")
                self.assertEqual([node["text"].strip() for node in actions], [label],
                                 f"{name} must still offer its original action separately.")
                href = f'{reverse("glossary")}#{anchor}'
                definitions = dom.select("a", href=href)
                self.assertEqual(len(definitions), 1, f"{name} must exercise one real definition for #{anchor}.")
                for link in dom.select("a"):
                    if not (link["attrs"].get("href", "").startswith(reverse("glossary") + "#")
                            or "glossary-link" in link["attrs"].get("class", "").split()):
                        continue
                    parents = [p["tag"] for p in link["parents"]
                               if p["tag"] in {"a", "button", "summary", "label", "select", "textarea"}
                               or p["attrs"].get("role") in {"button", "link"}]
                    self.assertEqual(parents, [], f"{name} nests a definition inside {parents}. Keep each action independent.")


class LibraryBoundary(SimpleTestCase):
    def test_library_follows_only_the_readers_selected_organisation(self):
        """U2B-08. Library needs page admission, route and membership for the same organisation."""
        page = Template(
            '{% load f0_ui %}{% ui_frame as ui %}'
            '{% if ui.show_domains %}{% include "core/components/domains.html" %}{% endif %}'
        )
        first, selected, other = uuid4(), uuid4(), uuid4()
        mine = [first, selected]
        placeholder = reverse("f0-domain", args=["organisation", "library"])
        library = reverse("organisation_library", args=[selected])
        user = SimpleNamespace(is_authenticated=True)
        identity = SimpleNamespace(pk=uuid4(), display_name="Reader")
        cases = (
            ("organisation_home", [selected], mine, selected, library),
            ("organisation_law_version", [selected, uuid4(), 1], mine, selected, library),
            ("ilc_office_entry", [selected, uuid4(), "law_adoption", uuid4()], mine, selected, library),
            ("organisation_settings", [selected], mine, None, placeholder),
            ("discussion_reply", [selected, uuid4(), uuid4()], mine, None, placeholder),
            ("organisation_home", [selected], mine, first, placeholder),
            ("organisation_home", [other], mine, other, placeholder),
            ("ilc_office_entry", ["unknown", uuid4(), "law_adoption", uuid4()], mine, None, placeholder),
            ("organisation_home", [selected], [], selected, placeholder),
            ("event-list", [], [first], None, placeholder),
            ("f0-you", [], mine, None, reverse("f0-domain", args=["you", "library"])),
        )
        for route, args, memberships, admitted, expected in cases:
            with self.subTest(route=route, admitted=admitted, memberships=memberships):
                match = resolve(reverse(route, args=args))
                request = SimpleNamespace(user=user, intevia_identity=identity, resolver_match=match)
                context = Context({"request": request, "catalogue_domains": route == "organisation_law_version"})
                if admitted is not None:
                    context["library_org"] = admitted
                with patch.object(f0_ui, "_frame_memberships", return_value=memberships), \
                        patch.object(f0_ui, "_boards", return_value=[]), \
                        patch.object(f0_ui.organisation_chips, "read", return_value=([], False)), \
                        patch.object(f0_ui, "_discussion_url", return_value=None):
                    html = page.render(context)
                items = Markup(html).select("a", classes=("domain-item",))
                destinations = [n["attrs"]["href"] for n in items if n["text"].strip().startswith("Library")]
                self.assertEqual(destinations, [expected],
                                 "Only the admitted organisation may supply the Library destination.")

    def test_unseen_laws_and_offices_keep_the_same_response(self):
        """U2B-09. Refused law and office reads keep identical 404 bytes and a placeholder across membership matches."""
        from core import law_pages, ui_views
        from src.intevia.services import library_laws, office_record
        from src.intevia.services.care_assistance import SettingRefused

        org, other, key = uuid4(), uuid4(), uuid4()
        factory = RequestFactory()
        user = SimpleNamespace(is_authenticated=True, get_full_name=lambda: "Reader")
        identity = SimpleNamespace(pk=uuid4(), display_name="Reader")
        placeholder = reverse("f0-domain", args=["organisation", "library"])
        routes = (
            ("organisation_laws", [], law_pages, library_laws, "our_laws", library_laws.LawReadUnavailable()),
            ("organisation_law_version", [key, 1], law_pages, library_laws,
             "our_law_version_page", library_laws.LawReadUnavailable()),
            ("office_page", [key], ui_views, office_record, "office_record", SettingRefused("CARE_SETTING_UNAVAILABLE")),
        )
        for route, tail, view, service, method, denial in routes:
            baselines = {}
            cases = [
                ("unknown", uuid4(), tail, [], None), ("non-member", org, tail, [], None),
                ("foreign", org, tail, [other], None), ("member refused", org, tail, [org], None),
            ]
            if route == "office_page":
                parent = {"organism_uuid": org, "full_name": "River Trust"}
                cases.extend([("known parent", org, tail, [org], parent),
                              ("known parent, missing office", org, [uuid4()], [org], parent)])
            for reason, target, parts, memberships, back in cases:
                with self.subTest(route=route, reason=reason):
                    request = factory.get(reverse(route, args=[target, *parts]))
                    request.user = user
                    request.intevia_identity = identity
                    match = request.resolver_match = resolve(request.path)
                    # Hold the independently authorised Back and Discussion destinations fixed.
                    with patch.object(service, method, side_effect=denial), \
                            patch.object(law_pages, "transaction", SimpleNamespace(atomic=nullcontext)), \
                            patch("core.discussion_pages._back_organisation", return_value=back), \
                            patch.object(f0_ui, "_frame_memberships", return_value=memberships), \
                            patch.object(f0_ui, "_boards", return_value=[]), \
                            patch.object(f0_ui, "_discussion_url", return_value=None), \
                            patch.object(view, "render", wraps=view.render) as rendered:
                        response = match.func(request, **match.kwargs)
                        # The unavailable law page normally hides its bar. Check its destination too.
                        args = rendered.call_args.args
                        supplied = args[2] if len(args) > 2 else {}
                        frame = f0_ui.ui_frame(dict(supplied, request=request, catalogue_domains=True))
                    baseline = baselines.setdefault(bool(back), response.content)
                    self.assertEqual((response.status_code, response.content), (404, baseline),
                                     "A refused read must not reveal membership anywhere in the response.")
                    self.assertEqual([d["url"] for d in frame["domains"] if d["slug"] == "library"],
                                     [placeholder], "Even a matching membership cannot admit a refused page.")
