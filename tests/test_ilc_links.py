"""Exercise exact office history destinations through the signed-in reader’s real office page."""
from unittest.mock import patch
from urllib.parse import urlsplit

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from core import models
from src.intevia.services import discussion_posts, ilc_sources
from tests.glossary_read import ReadingMarkup, record_links
from tests import test_discussion_office_links as pins
from tests import test_c500_film_record as film_journey
from tests.test_f0_ui import Markup
from tests.test_ilc_care import observed_office
from tests.test_office_record_services import set_choice
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class HistoryLinkTests(TransactionTestCase):
    ISOLATION_FULL_CAPTURE = True

    def test_each_link_opens_its_record(self):
        """I25. Six months later Remy follows the six native office rows through the rendered links; follow each signed href and require its event’s heading, key and historical effective time."""
        film = film_journey.FilmRecordTests()
        self.addCleanup(film.doCleanups)
        film.setUp()
        owner = models.LivingOrganism.objects.get(organism_id=film.org)
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        category = pins.discussion_category(owner, film.rowan, board.circle_uuid)
        opened = discussion_posts.start_topic(**pins.public_start_args(owner, film.rowan, board, category),
                                              office_definition_uuid=film.office)
        film.six_months_later()
        client = signed_in(film.remy)
        with patch.object(ilc_sources, "_native_rows", wraps=ilc_sources._native_rows) as native:
            response = client.get(film.office_url, {"show": "50"})
        batches = [call.args[0] for call in native.call_args_list]
        self.assertCountEqual(batches, ["decision", "topic", "law_adoption", "setting_change", "care_observation"])
        self.assertTrue(any(len(call.args[1]) > 1 for call in native.call_args_list),
                        "At least two distinct source coordinates must share a native read.")
        self.assertEqual(response.status_code, 200)
        history = response.context["record"]["history"]
        adoption, = [r for r in history if r["kind"] == "law_adoption" and r["source_link"] == film.vote]
        publication, = [r for r in history if r["kind"] == "publication" and r["at"] == adoption["at"]]
        setting, = [r["ilc_link"] for r in history if r["kind"] == "setting_change" and not r["enabled"]]
        care, = [r for r in history if r["kind"] == "care_observation"]
        expected = [("decision", film.vote, "Board vote recorded"), ("publication", publication["ilc_link"], "Policy publication recorded"),
                    ("law_adoption", adoption["ilc_link"], "Policy adoption recorded"), ("topic", opened["act"], "Topic started"),
                    ("setting_change", setting, "CARE assistance turned off"), ("care_observation", care["ilc_link"], "CARE · Observation")]
        markup = Markup(response.content.decode())
        timeline, = markup.select("ol", classes=("office-timeline",))
        for kind, key, heading in expected:
            with self.subTest(kind=kind):
                row, = [r for r in history if (r["kind"], r["ilc_link"]) == (kind, key)]
                path = reverse("ilc_office_entry", args=(film.org, film.office, kind, key))
                links = [a for a in markup.select("a", within=timeline) if urlsplit(a["attrs"]["href"]).path == path]
                self.assertEqual([a["text"].strip() for a in links], ["View in ILC"], kind)
                entry = client.get(links[0]["attrs"]["href"])
                self.assertEqual(entry.status_code, 200)
                self.assertEqual((entry.context["entry"]["kind"], entry.context["entry"]["effective_at"]), (heading, row["at"]))

    def test_unproved_observation_has_no_office_link(self):
        """Withhold the observation’s role evidence and check the admitted On row, its absent record href and the checked pointer, the unproved native roles and the saved entry’s refusal."""
        owner, reader, office, _, _, stored = observed_office()
        client = signed_in(reader)
        home = reverse("office_page", args=(owner.organism_id, office))
        path = reverse("ilc_office_entry", args=(owner.organism_id, office, "care_observation", stored["ilc_link"]))
        self.assertIn(path, [urlsplit(a["attrs"]["href"]).path for a in Markup(client.get(home).content.decode()).select("a")])
        native_rows = ilc_sources._native_rows

        def unproved(kind, coordinates):
            rows = native_rows(kind, coordinates)
            if kind == "care_observation":
                for row in rows:
                    row.update(care_entered=False, legacy_enterer=None)
            return rows

        with patch.object(ilc_sources, "_native_rows", side_effect=unproved):
            address = ilc_sources.OfficeSourceAddress(owner.organism_id, office, "care_observation", stored["ilc_link"])
            source = ilc_sources.resolve_office_source(credential=reader.credential, address=address)
            self.assertEqual(source["state"], "unproved")
            page = Markup(client.get(home).content.decode())
            care, = [r for r in page.select("li") if page.select("span", within=r, classes=("office-care-label",))]
            self.assertIn(stored["words"], care["text"])
            self.assertIn("This ILC entry is unavailable to you.", care["text"])
            self.assertFalse(record_links(page, within=care), "Missing role evidence must withhold the observation link.")
            self.assertEqual(client.get(path).status_code, 404)
            set_choice(owner, reader, False)
            off = client.get(home)
            self.assertNotContains(off, stored["words"])
            self.assertNotContains(off, "CARE recorded an observation here.")
            self.assertNotContains(off, path)

    def test_facts_only_history_keeps_human_links(self):
        """A failure reading optional CARE history retries the real office page. Human rows retain their native links and the CARE observation disappears."""
        from django.db import DatabaseError
        from src.intevia.services import office_record

        owner, reader, office, _, _, _ = observed_office()
        home = reverse("office_page", args=(owner.organism_id, office))
        client = signed_in(reader)
        def timeline(response):
            self.assertEqual(response.status_code, 200)
            page = Markup(response.content.decode())
            history, = page.select("ol", classes=("office-timeline",))
            links = {urlsplit(a["attrs"]["href"]).path for a in page.select("a", within=history)
                     if a["text"].strip() == "View in ILC"}
            return links, history["text"]
        before, words = timeline(client.get(home, {"show": "all"}))
        self.assertIn("Observation recorded", words)
        human = {link for link in before if "/care_observation/" not in link}
        self.assertTrue(human and before - human)
        with patch.object(office_record, "_observation_history", side_effect=DatabaseError) as fault:
            after, words = timeline(client.get(home, {"show": "all"}))
        fault.assert_called_once()
        self.assertEqual(after, human)
        self.assertNotIn("Observation recorded", words)

    def test_office_return(self):
        """I28. Remy leaves page two of the Treasurer history, follows the £84 entry to its result and exact Policy, then returns to the same rows. Another admitted reader receives no return."""
        film = film_journey.FilmRecordTests()
        self.addCleanup(film.doCleanups)
        film.setUp()
        film.six_months_later()
        owner = models.LivingOrganism.objects.get(organism_id=film.org)
        board = models.Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        category = pins.discussion_category(owner, film.rowan, board.circle_uuid)
        for _ in range(20):
            discussion_posts.start_topic(**pins.public_start_args(owner, film.rowan, board, category),
                                         office_definition_uuid=film.office)
        client = signed_in(film.remy)
        home = client.get(film.office_url, {"show": "20", "page": "2"})
        home_page = Markup(home.content.decode())
        timeline, = home_page.select("ol", classes=("office-timeline",))
        decision = reverse("ilc_office_entry", args=(film.org, film.office, "decision", film.vote))
        entry_link, = [a["attrs"]["href"] for a in home_page.select("a", within=timeline)
                       if urlsplit(a["attrs"]["href"]).path == decision]
        back = film.office_url + "?show=20&page=2#office-history"
        provisions, = home_page.select("section", **{"aria-labelledby": "office-provisions"})
        version = next(a["attrs"]["href"] for a in home_page.select("a", within=provisions)
                       if a["text"].strip().startswith("Version "))
        self.assertEqual(client.get(version).context["office_return"]["url"], film.office_url + "#office-provisions")
        all_rows = Markup(client.get(film.office_url, {"show": "all", "page": "1"}).content.decode())
        all_history, = all_rows.select("ol", classes=("office-timeline",))
        all_link, = [a["attrs"]["href"] for a in all_rows.select("a", within=all_history)
                     if urlsplit(a["attrs"]["href"]).path == decision]
        self.assertEqual(client.get(all_link).context["office_return"]["url"],
                         film.office_url + "?show=all&page=1#office-history")
        route = entry_link
        for destination, onward in ((decision, film.vote_url), (film.vote_url, film.law_url), (film.law_url, None)):
            self.assertEqual(urlsplit(route).path, destination)
            opened = client.get(route + "&show=10&page=1")
            self.assertEqual(opened.status_code, 200)
            page = Markup(opened.content.decode())
            self.assertEqual([a["attrs"]["href"] for a in page.select("a") if a["text"].strip().startswith("Back to office")],
                             [back])
            foreign = signed_in(film.rowan).get(route)
            self.assertEqual(foreign.status_code, 200)
            other = Markup(foreign.content.decode())
            self.assertFalse([a for a in other.select("a") if a["text"].strip().startswith("Back to office")],
                             "A transferred return must not offer this reader an office destination.")
            if onward:
                if destination == film.vote_url:
                    film.check_card(opened)
                matches = [a["attrs"]["href"] for a in page.select("a") if urlsplit(a["attrs"]["href"]).path == onward]
                route, = matches
                other_links = [a["attrs"]["href"] for a in other.select("a") if urlsplit(a["attrs"]["href"]).path == onward]
                self.assertEqual(other_links, [onward])
            else:
                self.assertContains(opened, film_journey.VACANCY)
                self.assertNotContains(opened, film_journey.SUCCESSOR)
                returned = client.get(back)
                again = Markup(returned.content.decode())
                rows, = again.select("ol", classes=("office-timeline",))
                self.assertEqual(rows["text"], timeline["text"])

    def test_office_pin_cannot_open_superseded_board_adoption_from_history(self):
        """After a later Board adoption replaces version two, a trustee can still follow its history-only entry. A probationary Welcome pin admits the office and its Topic without offering the Board act."""
        from tests.test_ilc_entry import entry_url, welcome_pin

        film = film_journey.FilmRecordTests()
        self.addCleanup(film.doCleanups)
        film.setUp()
        film.six_months_later()
        owner = models.LivingOrganism.objects.get(organism_id=film.org)
        reader, opening = welcome_pin(owner, film.rowan, film.office)
        trustee_client = signed_in(film.rowan)
        trustee = trustee_client.get(film.office_url, {"show": "all"})
        self.assertEqual(trustee.status_code, 200)
        record = trustee.context["record"]
        version = (film.org, film.vote, 2)
        self.assertNotIn((film.vote, 2), [(p["binding"], p["version"]) for p in record["provisions"]])
        adoption, = [r for r in record["history"] if r["kind"] == "law_adoption" and r.get("law_address") == version]
        target = entry_url(owner, film.office, "law_adoption", adoption["ilc_link"])
        allowed = Markup(trustee.content.decode())
        history, = allowed.select("ol", classes=("office-timeline",))
        href, = [a["attrs"]["href"] for a in allowed.select("a", within=history)
                 if urlsplit(a["attrs"]["href"]).path == target]
        self.assertContains(trustee_client.get(href), "View adoption act")

        client = signed_in(reader)
        visit = client.get(film.office_url, {"show": "all"})
        self.assertEqual(visit.status_code, 200)
        pinned = visit.context["record"]
        view = Markup(visit.content.decode())
        timeline, = view.select("ol", classes=("office-timeline",))
        paths = [urlsplit(a["attrs"]["href"]).path for a in view.select("a", within=timeline)]
        self.assertIn(entry_url(owner, film.office, "topic", opening["act"]), paths)
        self.assertNotIn(target, paths, "The narrow office pin must not offer a superseded Board adoption.")
        self.assertFalse(pinned["office"].get("board_full_name"))
        self.assertFalse(any(r["kind"] == "law_adoption" and r.get("ilc_link") == adoption["ilc_link"]
                             for r in pinned["history"]))

    def test_probation_pin_is_narrow(self):
        """I29. Follow a Welcome Topic and independently readable citation through the office pin. The pin-only reader sees the ruled unavailable sentence on both the setting change and the withheld local adoption; the trustee retains the Board vote and tenure."""
        from tests.test_ilc_entry import welcome_pin

        film = film_journey.FilmRecordTests()
        self.addCleanup(film.doCleanups)
        film.setUp()
        owner = models.LivingOrganism.objects.get(organism_id=film.org)
        set_choice(owner, film.rowan, False)
        reader, opening = welcome_pin(owner, film.rowan, film.office)
        decision = reverse("ilc_office_entry", args=(film.org, film.office, "decision", film.vote))
        topic = reverse("ilc_office_entry", args=(film.org, film.office, "topic", opening["act"]))
        trustee = signed_in(film.rowan)
        self.assertContains(trustee.get(decision), "Board vote recorded")
        self.assertContains(trustee.get(film.office_url), "Office tenure")
        client = signed_in(reader)
        visit = client.get(film.office_url, {"show": "all"})
        self.assertEqual(visit.status_code, 200)
        page = ReadingMarkup(visit.content.decode())
        main, = page.select("main")
        links = {urlsplit(a["attrs"]["href"]).path: a["attrs"]["href"] for a in page.select("a", within=main)}
        self.assertIn(topic, links)
        self.assertNotIn(decision, links, "The office pin must not supply an unrelated Board decision destination.")
        self.assertNotIn(film.vote_url, links)
        self.assertNotIn("Office tenure", main["text"])
        self.assertFalse(page.select("section", **{"aria-labelledby": "tenure-heading"}))
        self.assertContains(client.get(links[topic]), "Topic started")
        self.assertEqual(client.get(decision).status_code, 404)
        record = visit.context["record"]
        self.assertFalse(record["decisions"])
        self.assertFalse(record["tenure"])
        citations = {reverse("ilc_office_entry", args=(film.org, film.office, "law_adoption", p["adoption_record"]))
                     for p in record["provisions"] if p["version_link"]}
        self.assertNotIn(reverse("office_adoption_act", args=(film.org, film.office, film.vote, 2)), links)
        version_links = {reverse("organisation_law_version", args=(film.org, p["binding"], p["version"]))
                         for p in record["provisions"] if p["version_link"]}
        self.assertIn(film.law_url, version_links.intersection(links))
        self.assertContains(client.get(links[film.law_url]), film_journey.VACANCY)
        board_provision, = [p for p in record["provisions"] if p["binding"] == film.vote]
        board_act = reverse("ilc_office_entry", args=(film.org, film.office, "law_adoption",
                                                     board_provision["adoption_record"]))
        self.assertEqual(client.get(board_act).context["entry"]["state"], "known")
        self.assertNotIn(board_act, links, "A readable citation alone must not offer the restricted Board act.")
        rows = page.select("li", within=page.select("ol", classes=("office-timeline",))[0])
        setting_row, = [r for r in rows if "CARE assistance turned off" in r["text"]]
        act_row, = [r for r in rows if "Office provision adopted" in r["text"]
                    and f"Version {board_provision['version']} of the office provision came into force." in r["text"]]
        for row in (setting_row, act_row):
            self.assertIn("This ILC entry is unavailable to you.", row["text"])
            self.assertFalse(any(a["text"].strip() == "View in ILC" for a in page.select("a", within=row)))
        for url in citations.intersection(links):
            entry = client.get(links[url])
            self.assertEqual(entry.status_code, 200)
            self.assertNotContains(entry, "Office tenure")
        for link in (a for a in page.select("a", within=main) if a["text"].strip() == "View in ILC"):
            entry = client.get(link["attrs"]["href"])
            self.assertEqual(entry.status_code, 200)
            self.assertIn(entry.context["entry"]["kind"], ("Topic started", "Policy adoption recorded", "Policy publication recorded"))
            self.assertNotContains(entry, film_journey.PAYMENT)

    def test_private_source_part(self):
        """I31. Store a unique title in the admitted Topic and open its ILC entry. Its allow-list excludes that title from visible text, collapsed content, URLs and accessibility attributes."""
        from html import unescape
        from urllib.parse import unquote
        from uuid import uuid4

        from src.intevia.services import circle_commands, discussion
        from tests.office_record_support import approved_office

        owner, reader, office, _, _, _ = approved_office(board_seats=0)
        scope = dict(credential=reader.credential, organism_uuid=owner.organism_id)
        circle = circle_commands.form(**scope, circle_uuid=uuid4(), kind="GENERIC",
                                      purpose="Office history", request_uuid=uuid4())
        category = pins.discussion_category(owner, reader, circle.circle_uuid)
        args = pins.public_start_args(owner, reader, circle, category)
        sentinel = "Source field " + uuid4().hex
        opened = discussion_posts.start_topic(**(args | {"title": sentinel}), office_definition_uuid=office)
        stored, = discussion._rows("SELECT title FROM public.core_discthread WHERE thread_uuid=%s", [args["thread_uuid"]])
        self.assertEqual(stored["title"], sentinel)
        client = signed_in(reader)
        home = client.get(reverse("office_page", args=(owner.organism_id, office)))
        self.assertContains(home, sentinel)
        entry = reverse("ilc_office_entry", args=(owner.organism_id, office, "topic", opened["act"]))
        home_page = Markup(home.content.decode())
        link, = [a for a in home_page.select("a") if urlsplit(a["attrs"]["href"]).path == entry]
        response = client.get(link["attrs"]["href"])
        self.assertContains(response, "A member started a Topic about this office.")
        raw = response.content.decode()
        page = Markup(raw)
        self.assertTrue(page.select("details"))
        self.assertNotIn(sentinel, unquote(unescape(raw)),
                         "The Topic title is outside the ILC entry allow-list, including collapsed markup.")
        for node in page.nodes:
            for key, value in node["attrs"].items():
                if key in ("href", "title", "alt") or key.startswith("aria-"):
                    self.assertNotIn(sentinel, unquote(unescape(value or "")))

    def test_provision_act_and_law_keep_the_origin(self):
        """Follow the Treasurer citation into the adoption act, its entry, its vote and an earlier Policy version. Each admitted read returns to the originating law section. On the act, Discussion links to the local Board and is not current."""
        film = film_journey.FilmRecordTests()
        self.addCleanup(film.doCleanups)
        film.setUp()
        client = signed_in(film.rowan)
        home = Markup(client.get(film.office_url).content.decode())
        provisions, = home.select("section", **{"aria-labelledby": "office-provisions"})
        act_path = reverse("office_adoption_act", args=(film.org, film.office, film.vote, 2))
        act_link = next(a["attrs"]["href"] for a in home.select("a", within=provisions)
                        if urlsplit(a["attrs"]["href"]).path == act_path)
        back = film.office_url + "#office-provisions"

        def follow(url):
            opened = client.get(url)
            self.assertEqual(opened.status_code, 200)
            page = Markup(opened.content.decode())
            self.assertEqual([a["text"].strip() for a in page.select("a", href=back)],
                             ["Back to office · Constitutional Law related to this office"])
            return page

        act = follow(act_link)
        discussion_tab, = [a for a in act.select("a", classes=("domain-item",))
                           if a["text"].strip() == "Discussion"]
        self.assertEqual(discussion_tab["attrs"]["href"],
                         reverse("board_discussion", args=(film.org, film.scope["circle_uuid"])))
        self.assertNotIn("aria-current", discussion_tab["attrs"])
        related = [a for a in act.select("a") if a["text"].strip().startswith("View in ILC")]
        entry, = related
        inside = follow(entry["attrs"]["href"])
        repeat, = [a for a in inside.select("a") if urlsplit(a["attrs"]["href"]).path == act_path]
        follow(repeat["attrs"]["href"])
        vote, = [a for a in act.select("a") if urlsplit(a["attrs"]["href"]).path == film.vote_url]
        follow(vote["attrs"]["href"])
        version, = [a for a in act.select("a") if urlsplit(a["attrs"]["href"]).path == film.law_url]
        law = follow(version["attrs"]["href"])
        for link in law.select("a"):
            if urlsplit(link["attrs"]["href"]).path == film.vote_url:
                follow(link["attrs"]["href"])
        earlier, = law.select("section", **{"aria-labelledby": "earlier-versions"})
        previous, = law.select("a", within=earlier)
        historic = follow(previous["attrs"]["href"])
        current, = [a for a in historic.select("a") if a["text"].strip().startswith("Current version:")]
        follow(current["attrs"]["href"])

    def test_off_observation_clause_keeps_the_history_return(self):
        """Open the collapsed Off observation through the paged office. Its signed clause link retains the clause fragment and returns to the same history."""
        owner, reader, office, _, _, stored = observed_office()
        set_choice(owner, reader, False)
        client = signed_in(reader)
        home = reverse("office_page", args=(owner.organism_id, office))
        dom = Markup(client.get(home, {"show": "10", "page": "1"}).content.decode())
        entry = reverse("ilc_office_entry", args=(owner.organism_id, office, "care_observation", stored["ilc_link"]))
        opened, = [a for a in dom.select("a") if urlsplit(a["attrs"]["href"]).path == entry]
        page = Markup(client.get(opened["attrs"]["href"]).content.decode())
        details, = page.select("details")
        clause, = page.select("a", within=details)
        url = clause["attrs"]["href"]
        self.assertEqual(urlsplit(url).fragment, "clause-" + stored["source_locator"])
        version = client.get(url)
        self.assertEqual(version.status_code, 200)
        self.assertEqual(version.context["office_return"]["url"], home + "?show=10&page=1#office-history")
