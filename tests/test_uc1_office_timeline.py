"""Office history at the presentation boundary. The service supplies the order and the audience."""
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from uuid import UUID, uuid4

from django.contrib.staticfiles import finders
from django.template import Context, Template
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from tests.glossary_read import ReadingMarkup, definition, record_links
from tests.test_f0_ui import Markup
from tests.test_uc1_render import contrast, declarations
from tests.test_uc1_office_page import assert_private, office_path, signed_in


ILC_NOTICE = "This ILC entry is unavailable to you."


class TimelineTests(SimpleTestCase):
    def setUp(self):
        self.at = datetime(2026, 11, 26, 16, 45, tzinfo=timezone.utc)
        self.template = Template("{% load f0_ui %}{% office_timeline record %}")

    def entry(self, kind, label, **fields):
        event = fields.get("ilc_link", uuid4())
        source = event if kind in ("decision", "setting_change") else uuid4()
        return dict(kind=kind, label=label, at=self.at, source_link=source,
                    ilc_link=event, ilc_label="View in ILC") | fields

    def render(self, history, **parts):
        record = {"office": {"current_version": 77}, "care": {"enabled": True}, "history": history} | parts
        return self.template.render(Context({"record": record}))

    def sentences(self, raw):
        page = Markup(raw)
        return [p["text"] for item in page.select("li") for p in page.select("p", within=item)]

    def test_law_adoption_names_only_its_own_version(self):
        entry = self.entry("law_adoption", "Office provision adopted")
        match = dict(binding=entry["source_link"], adoption_record=entry["ilc_link"], version=3)
        other = match | {"adoption_record": uuid4(), "version": 81}
        foreign = match | {"binding": uuid4(), "version": 92}
        raw = self.render([entry], provisions=[other, foreign, match])
        self.assertEqual(self.sentences(raw), ["Version 3 of the office provision came into force."],
                         "The history sentence must use the version belonging to this adoption.")
        self.assertEqual(self.sentences(self.render([entry], provisions=[other, foreign])), ["The office provision came into force."],
                         "An unmatched adoption must not borrow a neighbouring provision version.")

    def test_adoption_vote_names_the_adopted_version(self):
        entry = self.entry("decision", "Board vote carried")
        match = dict(result_uuid=entry["ilc_link"], result_link=entry["source_link"], purpose="standing_adoption",
                     label="adopted the Policy in force", adopted_version=2)
        other = match | {"result_uuid": uuid4(), "adopted_version": 8}
        raw = self.render([entry], decisions=[other, match])
        self.assertEqual(self.sentences(raw), ["The Board voted to adopt version 2 of the Policy in force."],
                         "The adoption vote must name the version its own result adopted.")
        self.assertEqual(self.sentences(self.render([entry], decisions=[other])), ["The Board carried the vote."],
                         "The history action alone cannot identify a version or turn it into a payment.")

    def test_payment_uses_its_own_purpose(self):
        entry = self.entry("decision", "Board vote carried")
        payment = dict(result_uuid=entry["ilc_link"], result_link=entry["source_link"], purpose="one_payment",
                       label="cited by the Policy in force")
        adoption = payment | {"result_link": uuid4(), "result_uuid": uuid4(), "purpose": "standing_adoption",
                              "label": "adopted the Policy in force", "adopted_version": 2}
        raw = self.render([entry], decisions=[adoption, payment])
        self.assertEqual(self.sentences(raw), ["The Board approved the one payment cited by the Policy in force."],
                         "The payment history must describe the one payment identified by its own result.")
        self.assertNotIn("version 2", raw, "The payment row must not inherit the standing adoption's version.")

    def test_publication_requires_its_subject(self):
        """F1. A publication row missing its subject cannot attribute the decision to the Board."""
        incomplete = self.entry("publication", "Policy version published", version=1)
        with self.assertRaisesMessage(KeyError, "subject"):
            self.render([incomplete])

    def test_withheld_law_address_links_no_version(self):
        """A publication row returned without its law address shows its sentence and links no law version."""
        entry = self.entry("publication", "Policy version published", version=2, subject="The Board")
        raw = self.render([entry])
        self.assertEqual((self.sentences(raw), [a["text"] for a in record_links(Markup(raw))]),
                         (["The Board published version 2 of the Policy."], []),
                         "A row without a released law address must name its version in plain words and link no record.")

    def test_linked_version_words_keep_the_subject_as_text(self):
        """A publication row's subject stays human text when its version words carry the law link."""
        org, binding = uuid4(), uuid4()
        entry = self.entry("publication", "Policy version published", version=2,
                           subject="Board <b>&</b> Friends", law_address=(org, binding, 2))
        raw = self.render([entry])
        page = Markup(raw)
        links = [(a["text"], a["attrs"]["href"]) for a in record_links(page)]
        self.assertEqual((self.sentences(raw), links, page.select("b")),
                         (["Board <b>&</b> Friends published version 2 of the Policy."],
                          [("version 2 of the Policy", reverse("organisation_law_version", args=(org, binding, 2)))], []),
                         "The linked words must lead to the row's own version and the subject must stay escaped text.")

    def test_version_one_is_linked_exactly_when_its_own_policy_has_a_successor(self):
        """A Policy's shown version 1 takes a version link only once that same Policy has a later version, whatever binding it carries."""
        from core.templatetags.f0_ui import office_version_link
        org, first, second, other, other_second = (uuid4() for _ in range(5))
        shown = [{"binding": first, "version": 1, "library_reference": "reserves-policy"}]
        v1, v2 = (org, first, 1), (org, second, 2)
        alone = {"provisions": shown, "history": [{"law_address": v1}], "decisions": []}
        self.assertFalse(office_version_link(alone, v1),
                         "A single version whose words are shown must take no version link (capture I).")
        succeeded = {"provisions": shown, "history": [{"law_address": v1}, {"law_address": v2}], "decisions": [],
                     "law_families": {first: "reserves-policy", second: "reserves-policy"}}
        self.assertEqual((office_version_link(succeeded, v1), office_version_link(succeeded, v2)), (True, True),
                         "Once version 2 is adopted under its own binding, version 1 must be linked again (capture H).")
        cards = {"provisions": [*shown, {"binding": second, "version": 2, "library_reference": "reserves-policy"}],
                 "history": [{"law_address": v1}], "decisions": []}
        self.assertTrue(office_version_link(cards, v1),
                        "Two provision cards of one Policy under two bindings must also link version 1.")
        unrelated = {"provisions": [*shown, {"binding": other, "version": 1, "library_reference": "travel-policy"}],
                     "history": [{"law_address": v1}, {"law_address": (org, other_second, 2)}], "decisions": [],
                     "law_families": {first: "reserves-policy", other: "travel-policy", other_second: "travel-policy"}}
        self.assertEqual((office_version_link(unrelated, v1), office_version_link(unrelated, (org, other, 1))), (False, True),
                         "A different Policy's version 2 must not link this Policy's version 1, and must link its own.")

    def test_the_office_record_names_the_policy_of_each_admitted_version(self):
        """The office record joins a cited Policy's later version to it, so version 1 is linked once version 2 is admitted."""
        from unittest.mock import patch
        from core.templatetags.f0_ui import office_version_link
        from src.intevia.services import office_policy_history
        org, first, second = uuid4(), uuid4(), uuid4()

        def page_after(*versions):
            origin = dict(relationship="OFFICE_BASIS", class_name="POLICY", binding=first, adoption_record=uuid4(),
                          version=1, status="cited_at_definition", library_reference="reserves-policy")
            page = dict(office={"board_full_name": "Board of Trustees"}, provisions=[origin], decisions=[], history=[])
            records = [dict(binding=binding, version_number=number, act=uuid4(), at=self.at, status="In force now", adoption={})
                       for binding, number in versions]
            with patch.object(office_policy_history, "cited_policy_records", return_value=records):
                office_policy_history.attach_to_office(None, org, page, owner_id=1)
            return page

        self.assertFalse(office_version_link(page_after((first, 1)), (org, first, 1)),
                         "The control: with version 1 alone and its words shown, the record must link no version.")
        self.assertTrue(office_version_link(page_after((second, 2), (first, 1)), (org, first, 1)),
                        "With version 2 admitted under its own binding, the record must link version 1 again.")

    def test_history_links_follow_each_released_result(self):
        """L12-history. Adoption, payment and publication keep their own result links at a shared time; a withheld sibling has none."""
        org, board = uuid4(), uuid4()
        history, decisions, expected = [], [], []
        for purpose in ("one_payment", "standing_adoption", "publication", "withheld"):
            address = (org, board, uuid4(), uuid4())
            if purpose == "publication":
                entry = self.entry("publication", "Policy version published", version=2, subject="The Board", result_address=address)
            else:
                entry = self.entry("decision", "Board vote carried", ilc_link=address[-1])
                if purpose != "withheld":
                    decisions.append(dict(purpose=purpose, label="cited by the Policy in force", adopted_version=2,
                                          result_uuid=address[-1], result_link=address[-1], result_address=address))
            history.append(entry)
            expected.append([] if purpose == "withheld" else [reverse("discussion_result", args=address)])
        page = Markup(self.render(history, decisions=list(reversed(decisions))))
        urls = [[a["attrs"]["href"] for a in page.select("a", within=row)] for row in page.select("li")]
        self.assertEqual(urls, expected, "L12-history exact destinations")
        self.assertNotIn(str(history[-1]["ilc_link"]), page.select("ol")[0]["text"])
        self.assertIn(ILC_NOTICE, page.select("ol")[0]["text"])
        self.assertNotIn("Each entry links", self.render(history, decisions=decisions))

    def test_topic_uses_the_verbatim_title(self):
        title = "CARE & Board <minutes> — Do we need £84?"
        entry = self.entry("topic", "Topic started: " + title)
        raw = self.render([entry], topics=[dict(thread_link=uuid4(), title="Unrelated opening"),
                                           dict(thread_link=entry["source_link"], title=title)])
        self.assertEqual(self.sentences(raw), [title], "The Topic sentence must preserve the complete returned title.")
        self.assertEqual([n["text"] for n in Markup(raw).select("strong")], [entry["label"]],
                         "The bold action must preserve the opening's delivered label.")
        self.assertFalse(Markup(raw).select("minutes"), "Angle brackets in a human title must remain human text.")

    def test_setting_history_reports_each_human_choice(self):
        """Render both recorded choices under the current Off setting and require each original state and sentence."""
        on = self.entry("setting_change", "CARE assistance turned on", enabled=True)
        off = self.entry("setting_change", "CARE assistance turned off", enabled=False)
        raw = self.render([off, on], care={"enabled": False})
        self.assertEqual(self.sentences(raw), ["The organisation turned CARE (AI assistance) off.", "The organisation turned CARE (AI assistance) on."],
                         "Each human switch sentence must use the setting recorded at that change.")
        page = ReadingMarkup(raw)
        self.assertEqual([n["text"] for n in page.select("strong")], [off["label"], on["label"]],
                         "Turning CARE Off must keep both human switch actions.")
        self.assertFalse(page.select("span", classes=("office-care-label",)), "A human switch must not carry CARE authorship.")

    def test_observation_uses_its_stored_words_and_source(self):
        """On, the history carries its own saved words and clause. Off, only an admitted summary can appear."""
        words = 'Earlier <guidance> & its "wording".'
        entry = self.entry("care_observation", "CARE", words=words, source_locator="original-source", source_version=4)
        live = dict(words="Different current guidance.", source_locator="different", source_version=7)
        raw = self.render([entry], care={"enabled": True, "observation": live})
        self.assertEqual(self.sentences(raw), [words], "A CARE history row must show its own stored words verbatim.")
        page = ReadingMarkup(raw)
        self.assertEqual([n["text"] for n in page.select("span", classes=("office-care-label",))], ["CARE"],
                         "The observation needs an explicit visible CARE label.")
        self.assertEqual([n["text"].strip() for n in page.select("span", classes=("office-timeline-note",))],
                         ["Source: clause \u201coriginal-source\u201d, version 4", ILC_NOTICE],
                         "Historic guidance must keep its own stored clause and version, in its own words.")
        self.assertNotIn("\u201cdifferent\u201d", raw, "The current observation's clause must not appear in a history row.")
        self.assertFalse(page.select("guidance"), "Stored words must not create HTML elements.")
        self.assertNotIn(live["words"], raw, "Today's observation must not replace the historic sentence.")
        stored_only = self.render([entry], care={"enabled": True}, provisions=[])
        self.assertEqual(self.sentences(stored_only), [words],
                         "An independently readable historical observation needs no current live card or current clause.")
        self.assertIn("Source: clause \u201coriginal-source\u201d, version 4", stored_only,
                      "A history row must show its stored source with no current card or current clause.")
        awkward = self.entry("care_observation", "CARE", words="Stored guidance.", source_locator='a<b>&"c', source_version=4)
        self.assertIn("Source: clause \u201ca&lt;b&gt;&amp;&quot;c\u201d, version 4", self.render([awkward]),
                      "A history row must escape its stored clause identifier.")
        off = self.render([entry], care={"enabled": False, "observation": live})
        self.assertEqual(Markup(off).select("li"), [], "With assistance Off, a CARE row without an admitted history summary must be omitted.")
        self.assertNotIn("Source: clause", off, "Off must leave no source line.")
        self.assertEqual(off, self.render([], care={"enabled": False}), "A stale unprojected row must stay absent.")
        summary = self.render([self.entry("care_observation", "CARE", summary_only=True)], care={"enabled": False})
        self.assertEqual(self.sentences(summary), ['CARE recorded an observation here. You can read it in the ILC while assistance is off.'])
        self.assertNotIn("Source: clause", summary)

    def test_timeline_keeps_the_delivered_order_including_ties(self):
        """Render supplied rows with a tied instant and require the delivered sequence and numbering."""
        # These two tied rows follow the service's descending ILC reference order.
        law = self.entry("law_adoption", "Office provision adopted", ilc_link=UUID(int=12))
        vote = self.entry("decision", "Board vote carried", ilc_link=UUID(int=13))
        newest = self.entry("setting_change", "CARE assistance turned off", enabled=False, at=self.at + timedelta(microseconds=1))
        oldest = self.entry("topic", "Topic started: Earlier", at=self.at - timedelta(days=1))
        history = [newest, vote, law, oldest]
        page = ReadingMarkup(self.render(history))
        lists = page.select("ol", classes=("office-timeline",))
        self.assertEqual(len(lists), 1, "Office history must be one ordered list in the reading order.")
        items = [n for n in page.select("li") if n["parents"][-1] is lists[0]]
        self.assertEqual([n["text"] for item in items for n in page.select("strong", within=item)],
                         [e["label"] for e in history], "Timeline ties must keep the sequence delivered by the office read.")
        times = [n for item in items for n in page.select("time", within=item)]
        self.assertEqual([n["attrs"].get("datetime") for n in times], [e["at"].isoformat() for e in history],
                         "Each action must retain its own exact instant, including fractions of a second.")
        self.assertEqual(times[0]["text"], times[2]["text"], "The control needs distinct instants in the same displayed minute.")
        self.assertIn("UTC", times[0]["text"], "The readable timestamp must name its time zone.")

    def test_history_has_no_enterer(self):
        """Render five admitted kinds and require their rows without private enterer fields."""
        chooser, private_id = uuid4(), uuid4()
        observation = dict(words="Recorded guidance.", source_locator="approval", source_version=1)
        history = [self.entry(kind, label, enterer=private_id, enterer_name="Private fixture name",
                              requester_id=private_id, **extras) for kind, label, extras in (
            ("law_adoption", "Office provision adopted", {}), ("decision", "Board vote carried", {}),
            ("topic", "Topic started: Minutes", {}), ("setting_change", "CARE assistance turned on", {"enabled": True}),
            ("care_observation", "CARE", observation))]
        raw = self.render(history, care={"enabled": True, "switched_by": chooser, "switched_by_name": "Named fixture chooser"})
        self.assertFalse(any(value in raw for value in (str(chooser), str(private_id), "Private fixture name", "Named fixture chooser")),
                         "The history row must contain action and time without an Enterer.")
        self.assertEqual(len(Markup(raw).select("li")), len(history), "Privacy must preserve all five admitted history kinds.")
        self.assertFalse(any(word in raw.lower() for word in ("enterer", "requester", "switched_by")),
                         "History must omit attribution field names from text, attributes, comments and hidden markup.")

    def test_ilc_link_requires_a_released_destination(self):
        """I26. Only the released row links to its record. Withheld notices stay inert and leak no keys."""
        history = [self.entry("law_adoption", "Office provision adopted"),
                   self.entry("setting_change", "CARE assistance turned off", enabled=False)]
        raw = self.render(history)
        page = Markup(raw)
        timeline, = page.select("ol", classes=("office-timeline",))
        self.assertFalse(record_links(page, within=timeline), "The withheld ILC notice must have no destination.")
        self.assertFalse(any(n["tag"] in ("button", "input") or
                             any(k in n["attrs"] for k in ("href", "tabindex", "onclick", "contenteditable"))
                             for n in page.nodes if not definition(n) and any(p is timeline for p in n["parents"])),
                         "Only a Glossary definition may add a keyboard stop here.")
        controls = [node["tag"] for node in page.nodes if not definition(node)
                    if node["tag"] in ("a", "button", "input", "select", "textarea", "details", "summary", "iframe")
                    or any(key in node["attrs"] for key in ("href", "tabindex", "onclick", "contenteditable"))
                    or (node["tag"] in ("audio", "video") and "controls" in node["attrs"])]
        self.assertEqual(controls, [], "Two entries must introduce neither a pager nor an ILC destination.")
        items = page.select("li")
        self.assertEqual(len(items), len(history), "Both permitted entries must have their own withheld notice.")
        for item, entry in zip(items, history):
            children = [n for n in page.nodes if n["parents"] and n["parents"][-1] is item]
            last = children[-1]
            self.assertEqual((last["tag"], last["text"]), ("span", ILC_NOTICE), "Every entry must end with the same unavailable notice.")
            self.assertEqual(item["text"].count(ILC_NOTICE), 1, "The withheld notice must occur exactly once per entry.")
            self.assertEqual(set(last["attrs"]), {"class"}, "The withheld notice must have no focus, action, target or hidden data.")
            self.assertFalse(any(p["tag"] in ("a", "button") or "tabindex" in p["attrs"] or "onclick" in p["attrs"]
                                 for p in last["parents"]), "No ancestor may turn the withheld notice into a control.")
            for key in ("ilc_link", "source_link"):
                self.assertNotIn(str(entry[key]), raw, "Internal history references must not appear anywhere in timeline markup.")


        from src.intevia.services.ilc_sources import OfficeSourceAddress

        org, office = uuid4(), uuid4()
        history[1]["ilc_address"] = OfficeSourceAddress(org, office, "setting_change", history[1]["ilc_link"])
        page = Markup(self.render(history))
        withheld, admitted = page.select("li")
        self.assertFalse(record_links(page, within=withheld), "The first row still has no released record.")
        self.assertIn(ILC_NOTICE, withheld["text"])
        links = record_links(page, within=admitted)
        expected = reverse("ilc_office_entry", args=(org, office, "setting_change", history[1]["ilc_link"]))
        self.assertEqual([(a["text"], a["attrs"]["href"]) for a in links], [("View in ILC", expected)])

    def test_path_line_and_markers_match_the_foundation(self):
        """The office line, markers, pager inset and colours retain their foundation geometry. Adjacent history links place the second action on its own line with the small spacing token."""
        css = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        row = declarations(css, ".office-timeline>li")
        second_link = declarations(css, ".office-timeline>li>a+a")
        self.assertEqual((second_link.get("display"), second_link.get("margin-block-start")),
                         ("block", "var(--space-sm)"), "Adjacent office actions need a new line and the ruled gap.")
        marker = declarations(css, ".office-timeline>li:before")
        end = declarations(css, ".office-timeline>li:last-child")
        cap = declarations(css, ".office-timeline>li:last-child:after")
        self.assertEqual((marker.get("width"), marker.get("height"), marker.get("border-radius")), ("9px", "9px", "50%"),
                         "Each timeline marker must be the foundation's nine-pixel circle.")
        self.assertEqual((row.get("border-inline-start"), row.get("padding-inline-start")),
                         ("1px solid var(--color-control)", "28px"), "The timeline needs a one-pixel line and 28-pixel text inset.")
        self.assertEqual((marker.get("top"), marker.get("inset-inline-start"), marker.get("background")),
                         ("7px", "-5px", "var(--color-accent)"), "Every marker must sit on its line and follow the mode's accent.")
        self.assertIn(end.get("border-inline-start-color"), ("transparent", "#0000"), "The line must stop at the final marker.")
        self.assertEqual((cap.get("height"), cap.get("border-inline-start")), (marker["top"], row["border-inline-start"]),
                         "The last entry needs only the short line down to its circle.")
        pager = declarations(css, ".list-pages")
        self.assertEqual(declarations(css, "nav.list-pages").get("margin-top"), "var(--space-md)",
                         "Item 355 places the shared paging row 16px below its list, including the picker.")
        inset = declarations(css, ".office-path .list-pages")
        count = declarations(css, ".list-pages>span")
        self.assertEqual((pager.get("justify-content"), inset.get("margin-inline-start")), ("safe center", "36px"),
                         "OI centres the group on the entry text and keeps its start reachable on narrow screens.")
        self.assertEqual((pager.get("flex-wrap"), pager.get("gap"),
                          declarations(css, ".list-pages>.button").get("inline-size"),
                          count.get("white-space"), count.get("flex")),
                         ("nowrap", "var(--space-xl)", "var(--touch)", "nowrap", "none"),
                         "OI keeps the count at its text width, with a 32px gap to each chevron on the same row.")
        number = declarations(css, ".office-entry-number")
        self.assertEqual(number.get("color"), "var(--color-accent)",
                         "Entry numbers must use the timeline’s teal accent.")
        label = declarations(css, ".office-care-label")
        self.assertEqual((label.get("color"), label.get("background")),
                         ("var(--color-accent)", "var(--color-accent-soft)"), "The CARE label must use its two approved colour roles.")
        for selector in (":root,:host", "html[data-mode=dark]"):
            palette = declarations(css, selector)
            self.assertGreaterEqual(contrast(palette["--color-accent"], palette["--color-accent-soft"]), 4.5,
                                    "The CARE label must retain readable contrast in each saved mode.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class TimelinePageTests(TransactionTestCase):
    def test_off_keeps_human_content_verbatim(self):
        """Switch CARE off on the live office page and compare human rows and their admitted native destinations."""
        from core import models
        from core.management.commands.setup_alpha_trustee import DUTIES_TEXT
        from src.intevia.services import circle_commands, cq, discussion_posts
        from src.intevia.services.care_assistance import set_assistance
        from tests import cq_authority_support as boards
        from tests.office_record_support import a1_adopt_policy, a1_definition, observation_footprint, read_source_candidate
        from tests.test_discussion_office_links import discussion_category, public_start_args, record_office

        owner, scope, trustees, board = boards.ordinary(3, board=True)
        founder, coordinator, reader = trustees
        resource = "timeline-duties-" + uuid4().hex
        version, _, receipt = a1_adopt_policy(owner, founder, resource, DUTIES_TEXT)
        self.assertEqual(receipt.status, "ADOPT", "The timeline needs a real adopted Treasurer provision.")
        office = record_office(owner, founder, a1_definition(resource, version.version_number))
        from tests.cq_settings_support import record_outside_answer
        record_outside_answer(scope["organism_uuid"])
        cq.change_settings(**scope, predecessor=None, changes={"enabled": True, "clarity_stage": False}, request_uuid=uuid4())
        circle_commands.activate(**scope, circle_uuid=board.circle_uuid, request_uuid=uuid4())
        boards.appoint_board_coordinator(owner, board, founder, coordinator)
        category = discussion_category(owner, coordinator, board.circle_uuid)
        title = 'Does the Board agree with CARE about the <repair> & its cost?'
        args = public_start_args(owner, coordinator, board, category) | {"title": title}
        discussion_posts.start_topic(**args, office_definition_uuid=office)
        source = read_source_candidate(owner, reader, office)
        self.assertTrue(source["may_create"], "On must start with an eligible reader and a qualifying office.")
        self.assertEqual(observation_footprint(owner)[:2], ([], []), "The first On visit needs an office without a prior observation.")
        url = office_path(owner, office)
        client = signed_in(reader)

        def read():
            response = client.get(url)
            self.assertEqual(response.status_code, 200, "The bound member must be able to read the office in either setting.")
            assert_private(self, response)
            page = ReadingMarkup(response.content.decode())
            lists = page.select("ol", classes=("office-timeline",))
            self.assertEqual(len(lists), 1, "The live office page must include its permitted history as one timeline.")
            rows = []
            for item in page.select("li", within=lists[0]):
                actions = page.select("strong", within=item)
                sentences = page.select("p", within=item)
                times = page.select("time", within=item)
                self.assertEqual((len(actions), len(sentences), len(times)), (1, 1, 1),
                                 "Every history entry needs one bold action, one sentence and one time.")
                self.assertEqual([a["text"] for a in page.select("a", within=item) if a["text"] == "View in ILC"],
                                 ["View in ILC"], "Each admitted row in this history must link to its own native entry.")
                is_care = bool(page.select("span", within=item, classes=("office-care-label",)))
                rows.append((actions[0]["text"], sentences[0]["text"], times[0]["attrs"]["datetime"], is_care))
            return response, rows

        _, on = read()
        self.assertIn(f"Version {version.version_number} of the office provision came into force.",
                      [sentence for _, sentence, _, _ in on],
                      "The real adoption must identify its fixture provision version in the timeline sentence.")
        words = source["sentence"]
        self.assertEqual([sentence for _, sentence, _, care in on if care], [words],
                         "The On timeline must show the recorded CARE words with a visible CARE label.")
        self.assertIn(title, [sentence for _, sentence, _, _ in on], "The Topic must actually be in this reader's permitted history.")
        detail_ids, event_ids, _ = observation_footprint(owner)
        self.assertTrue(len(detail_ids) == 1 and detail_ids == event_ids, "The On control must commit a matched observation pair.")
        key = uuid4()
        set_assistance(**scope, enabled=False, predecessor=None, request_uuid=key)
        off, rows = read()
        self.assertEqual([sentence for action, sentence, _, _ in rows if action == "Topic started: " + title], [title],
                         "The human’s complete Topic title must survive the switch.")
        self.assertEqual([r for r in rows if not r[3] and r[0] != "CARE assistance turned off"], [r for r in on if not r[3]],
                         "Off must preserve the exact human actions, sentences, times and order.")
        self.assertEqual([(r[1], r[3]) for r in rows if r[0] == "CARE assistance turned off"],
                         [("The organisation turned CARE (AI assistance) off.", False)], "The Off switch must remain a human history entry.")
        raw = off.content.decode()
        page = Markup(raw)
        self.assertFalse(any(words in (v or "") for node in page.nodes for v in node["attrs"].values()),
                         "Off must omit CARE's words from every HTML attribute, including accessible names.")
        self.assertNotIn(words, unescape(raw), "Off must omit CARE's words from all returned HTML, including comments and hidden content.")
        self.assertFalse(any(words in value for value in off.headers.values()), "Off must omit CARE's words from response headers.")
        fragment = "this clause does not say who approves them"
        self.assertIn(fragment, words, "The fragment control must belong to the genuine stored sentence.")
        self.assertNotIn(fragment, source["clause_text"], "The guidance fragment must be distinct from the permitted human clause.")
        for response in (off, client.get(url, headers={"Sec-Purpose": "prefetch"}), client.head(url)):
            self.assertEqual(response.status_code, 200, "Each admitted Off read must keep the office available.")
            assert_private(self, response)
            channels = [unescape(response.content.decode()), *response.headers.values(), response.cookies.output()]
            self.assertFalse(any(fragment in value for value in channels),
                             "Off must omit the distinctive guidance fragment from every response channel.")
        self.assertContains(off, reverse("ilc_office_entry", args=(owner.organism_id, office, "care_observation", detail_ids[0])))
        self.assertEqual([r[1] for r in rows if r[3]], ['CARE recorded an observation here. You can read it in the ILC while assistance is off.'])
        self.assertEqual(len(page.select("span", classes=("office-care-label",))), 1)
        switch_head = models.LivingOrganismEvent.objects.get(living_organism=owner, event_uuid=key).pk
        self.assertEqual(observation_footprint(owner), (detail_ids, event_ids, switch_head),
                         "The Off display must preserve the stored pair and leave the human switch at the organisation head.")
