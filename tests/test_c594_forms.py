"""Pin the film's shared command and form presentation before and after division."""
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from core.bundle_pages import _quote_payment
from tests.test_f0_ui import Markup
from tests.test_uc1_render import declarations


class FilmFormTests(SimpleTestCase):
    def form(self, name, context):
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        return render_to_string("core/" + name + ".html", context, request=request)

    def test_closing_punctuation(self):
        """A quoted payment ends its sentence exactly once for each supported terminal mark."""
        for mark in ("", ".", "!", "?", "…"):
            with self.subTest(mark=mark):
                words = "Approve the repair" + mark
                expected = "“" + words + "”" + ("" if mark else ".")
                actual = _quote_payment(words + " ")
                self.assertEqual(actual, expected, f"Quoting {words!r} on the split form should give {expected!r}. Got {actual!r}.")

    def test_split_confirmation(self):
        """The split form describes fresh preparation, quotes the payment with one terminal mark and submits with the shared primary command."""
        html = self.form("bundle_split", {"back": "/", "quoted_payment": _quote_payment("Approve £84.")})
        self.assertIn("fresh preparation.", html, "Reading split confirmation should describe fresh preparation in sentence case. The phrase was absent.")
        self.assertIn("“Approve £84.” Splitting", html, "Reading the split payment should show the quoted, once-terminated sentence. It was absent.")
        self.assert_command(html, "Split into two Suggestions")

    def assert_command(self, html, label):
        buttons = Markup(html).select("button", type="submit")
        actual = [(b["attrs"].get("class"), b["text"].strip()) for b in buttons]
        self.assertIn(("button command primary", label), actual,
                      f"Rendering the form should offer a primary submit command labelled {label!r}. Got {actual!r}.")

    def test_edit_submit(self):
        """Both edit intentions use a glass submit command with their own label."""
        for independent, label in ((True, "Start my Suggestion"), (False, "Save this change")):
            html = self.form("bundle_edit", {"independent": independent, "back": "/"})
            self.assert_command(html, label)

    def test_division_commands(self):
        """Both child kinds use the shared command for a vote or a personal Suggestion."""
        for kind, part in (("PAYMENT", "the payment"), ("POLICY", "the Policy change")):
            html = render_to_string("core/components/independent_suggestion.html", {
                "board_org": uuid4(), "board_circle": uuid4(), "topic": {"thread_uuid": uuid4()},
                "independent": {"purpose": kind, "forward": "test", "copy_review": "test"}})
            self.assert_command(html, f"Put {part} to a Board vote")
            self.assert_command(html, "Suggest this in my name")

    def test_clause_names(self):
        """One clause retains its accessible label, while multiple clauses each show theirs."""
        for keys in (["approval"], ["approval", "notice"]):
            fields = [{"name": f"text_{i}", "key": key} for i, key in enumerate(keys)]
            html = self.form("bundle_edit", {"policy": True, "fields": fields})
            attr = ' class="sr-only"' if len(keys) == 1 else ""
            for key in keys:
                expected = f"<label><span{attr}>Clause “{key}”</span>"
                self.assertIn(expected, html, f"Rendering {len(keys)} Policy fields should give {key} its labelled textarea. Expected {expected!r} was absent.")

    def test_contributor_layout(self):
        """Both Policy forms keep the Contributors heading and list 8px apart within the shared 24px stack."""
        for template, data in (("bundle_edit", {"policy": True}), ("policy_suggestion", {"selected": True})):
            page = Markup(self.form(template, dict(data, authors=[{"name":"Mira Alder"}])))
            form, = page.select("form", classes=["discussion-form", "field-stack", "contributors-form"])
            heading, = page.select("h2", within=form, classes=["contributors-heading"])
            group = heading["parents"][-1]
            self.assertIs(group["parents"][-1], form, f"Opening {template} should put Contributors in the form grid.")
            self.assertIn("field", group["attrs"].get("class", "").split(),
                          f"Opening {template} should keep the heading and authors in one field.")
            children = [n for n in page.nodes if n["parents"] and n["parents"][-1] is group]
            order = [(n["tag"], n["text"].strip()) for n in children if n["tag"] in ("h2", "ul")]
            self.assertEqual(order, [("h2","Contributors"),("ul","Mira Alder")], f"Opening {template} should show the heading then the contributor list. Got {order}.")
        css = (Path(settings.BASE_DIR) / "core/static/core/f0.css").read_text(encoding="utf-8")
        for selector, name, size in (
            (".field-stack", "gap", "var(--space-lg)"),
            (".field-stack>.field", "gap", "8px"),
            (".field-stack>.field", "margin", "0"),
            (".field-stack>.field>*", "margin", "0"),
            (".field-stack>fieldset>.field-stack", "padding-block-start", "8px"),
        ):
            actual = declarations(css, selector).get(name)
            self.assertEqual(actual, size, f"Under OA1, {selector} should give {name} {size}. Got {actual!r}.")

    def test_inline_declaration(self):
        """Both declaration labels remain clickable over a full touch target around the inline checkbox."""
        for template, data in (("bundle_edit", {"policy": True}), ("policy_suggestion", {"selected": True})):
            html = self.form(template, dict(data, declaration="I wrote the changes."))
            expected = 'required> <span>I wrote the changes.</span></label>'
            self.assertIn(expected, html, f"Rendering {template} should keep the declaration text in its checkbox label. Expected {expected!r} was absent.")

        css = (Path(settings.BASE_DIR) / "core/static/core/f0.css").read_text(encoding="utf-8")
        actual = declarations(css, ".field-stack .policy-declaration label").get("min-block-size")
        self.assertEqual(actual, "44px", f"Rendering either declaration should give its label a 44px touch target. Got {actual!r}.")

    def test_terminal_card_command(self):
        """A terminal command row uses 20px above and at the inner bottom edge of a card or notice."""
        css = (Path(settings.BASE_DIR) / "core/static/core/f0.css").read_text(encoding="utf-8")
        for selector, rule in ((":is(.card,.notice):has(>:last-child>.button)", "padding-block-end:20px"),
                               (":is(.card,.notice)>:last-child:has(>.button)", "margin-block:20px 0")):
            found = css.partition(selector+"{")[2].partition("}")[0]
            self.assertIn(rule, found, f"Reading {selector} should find {rule} for the terminal command. Found {found!r}.")

    def test_following_section_spacing(self):
        """A section following a standalone command row or a section ending with commands gets the same 2px heading inset."""
        css = (Path(settings.BASE_DIR) / "core/static/core/f0.css").read_text(encoding="utf-8")
        selectors = (":is(.link-row,.discussion-actions,.button-row):has(>.button)+.record-section,"
                     ".record-section:has(>:last-child>.button)+.record-section")
        actual = declarations(css, selectors).get("padding-block-start")
        self.assertEqual(actual, "2px", f"Reading both section successors should find their 2px heading correction. Got {actual!r}.")

    def test_card_command_before_help(self):
        """A command between prose in a non-CARE card or notice keeps a 20px inset on each side."""
        css = (Path(settings.BASE_DIR) / "core/static/core/f0.css").read_text(encoding="utf-8")
        root = ":is(main,.record-section,.card,.notice,.panel,article,section):not(.care)>"
        before = root + ":is(p,h1,h2,h3,.post-text,.office-clause):not(:has(>.button))"
        row = ":is(.link-row,.button-row,.discussion-actions,.clarity-responses,form:not(.discussion-form,.panel))"
        command = before + "+" + row + ":has(>.button,>form>.button)"
        after = ":is(p,h2,h3,.office-clause)"
        middle = command + ":has(+" + after + "):not(:has(+*>.button))"
        above = (before + ":has(+" + row + ">.button,+.clarity-responses>form>.button)"
                 + ":has(+*+" + after + "):not(:has(+*+*>.button))")
        below = command + "+" + after + ":not(:has(>.button))"
        for selector, name, expected in (
            (":root", "--action-text-gap", "20px"),
            (middle, "padding-block", "var(--action-text-gap)"),
            (middle, "margin-block", "0"),
            (above, "margin-block-end", "0"),
            (above, "text-box-trim", "trim-end"),
            (below, "margin-block-start", "0"),
            (below, "text-box-trim", "trim-start"),
        ):
            actual = declarations(css, selector).get(name)
            self.assertEqual(actual, expected, f"Reading {selector} around a middle command should give {name} {expected}. Got {actual!r}.")

    def test_policy_page_titles_match_the_heading(self):
        """The joint and Policy-only forms each use their own heading in the browser title on the chooser and selected Policy."""
        for bundle, heading in ((True, "Add a Policy change to this vote"), (False, "Suggest a Policy revision")):
            for selected in (False, True):
                page = Markup(self.form("policy_suggestion", dict(bundle=bundle, selected=selected)))
                actual = [n["text"].strip() for tag in ("title", "h1") for n in page.select(tag)]
                self.assertEqual(actual, [heading+" | INTEVIA", heading], f"Opening {heading}, selected={selected}, should name this form in the tab and page. Got {actual}.")

    def test_bundle_edit_titles_and_error_alert(self):
        """Policy and payment edits and both independent forms name their heading in the tab and announce validation errors."""
        for independent in (False, True):
            for policy in (False, True):
                prefix = "Suggest different wording for the" if independent else "Edit the"
                heading = prefix + (" Policy change" if policy else " payment")
                page = Markup(self.form("bundle_edit", dict(independent=independent, policy=policy, error="Check the wording.")))
                actual = [n["text"].strip() for tag in ("title", "h1") for n in page.select(tag)]
                self.assertEqual(actual, [heading + " | INTEVIA", heading], f"Opening {heading} should name the exact edit in the tab and heading. Got {actual}.")
                alerts = page.select("div", classes=("notice", "refusal"), role="alert")
                self.assertEqual(len(alerts), 1, f"{heading} should announce one correction card. Found {len(alerts)}.")
                paragraphs = [node["text"].strip() for node in page.select("p", within=alerts[0])]
                self.assertEqual(paragraphs.count("Check the wording."), 1,
                                 f"{heading} should announce the exact error once inside the alert. Got {paragraphs!r}.")

    def test_proposal_labels_and_return_command(self):
        """Both proposal variants retain accessible clause names and group Go back after the other commands."""
        for bundle, submit in ((True, "Add this Policy change"), (False, "Start the Suggestion")):
            for keys in (["approval"], ["approval", "notice"]):
                fields = [dict(name=f"text_{i}", key=k) for i, k in enumerate(keys)]
                html = self.form("policy_suggestion", dict(selected=True, fields=fields, back="/from/", bundle=bundle))
                page = Markup(html)
                labels = [l for l in page.select("label") if page.select("textarea", within=l)]
                actual = [(l["text"].strip(), page.select("span", within=l)[0]["attrs"].get("class")) for l in labels]
                expected = [(f"Clause “{k}”", "sr-only" if len(keys) == 1 else None) for k in keys]
                self.assertEqual(actual, expected, f"Opening {submit} with {len(keys)} clauses should label each field. Got {actual!r}.")
                row, = page.select("div", classes=["discussion-actions"])
                actual = [(n["tag"], n["text"].strip()) for n in page.nodes if any(x is row for x in n["parents"]) and n["tag"] in ("a","button")]
                self.assertEqual(actual, [("button", submit), ("button", "Choose another Policy"), ("a", "Go back")],
                                 f"Opening the selected Policy should put Go back last in its command row. Got {actual!r}.")
                link, = page.select("a", within=row, classes=["button", "secondary"])
                self.assertEqual(link["attrs"]["href"], "/from/", f"Go back should keep the original destination. Got {link['attrs']!r}.")

    def test_payment_editor_uses_the_form_gap(self):
        """Reply, opening and payment editors use the discussion form with a 24px grid and zero field and command margins."""
        page = Markup(self.form("bundle_edit", {"back": "/", "policy": False}))
        forms = page.select("form", classes=["discussion-form", "field-stack"])
        self.assertEqual(len(forms), 1, f"Opening the payment editor should select its measured layout. Got {len(forms)} forms.")
        org, circle, thread = uuid4(), uuid4(), uuid4()
        for template, context in (("discussion_edit", {"edit": {"save_url": "/save/", "cancel_url": "/"}}),
                                  ("components/reply_form", {"board_org": org, "board_circle": circle, "topic": {"thread_uuid": thread}})):
            form, = Markup(self.form(template, context)).select("form", classes=["discussion-form", "field-stack"])
            self.assertNotIn("contributors-form", form["attrs"]["class"].split(), f"Opening {template} should use the ordinary 24px discussion grid. Got {form['attrs']}.")
        css = (Path(settings.BASE_DIR) / "core/static/core/f0.css").read_text(encoding="utf-8")
        for selector, prop, expected in (
            (".field-stack", "gap", "var(--space-lg)"),
            (".field-stack>.field", "margin", "0"),
            (".field-stack>.field>*", "margin", "0"),
            (".field-stack>.discussion-actions", "margin-block", "0"),
        ):
            self.assertEqual(declarations(css, selector).get(prop), expected,
                             f"Under OA1, the payment editor needs {prop} of {expected} on {selector}.")

    def test_discard_confirmation_keeps_only_the_two_wording_choices(self):
        """Both proposal variants group Keep editing and Discard changes in one shared button row, omit Go back there and retain it in the chooser."""
        for bundle in (False, True):
            html = self.form("policy_suggestion", dict(bundle=bundle, selected=True, confirm_discard=True, back="/return/"))
            page = Markup(html)
            decisions = [n["text"].strip() for n in page.select("button")]
            self.assertEqual(decisions, ["Keep editing", "Discard changes"], f"Reviewing discard should require one of two choices. Got {decisions!r}.")
            grouped = [n["text"].strip() for row in page.select("div", classes=["button-row"]) for n in page.select("button", within=row)]
            self.assertEqual(grouped, decisions, f"Confirming discard should group both decisions with the standard row gap. Got {grouped}.")
            self.assertNotIn("Go back", [a["text"].strip() for a in page.select("a")], "Reviewing discard should keep the offered wording until an explicit choice. Found Go back.")
            chooser = Markup(self.form("policy_suggestion", dict(bundle=bundle, back="/return/")))
            links = [(a["text"].strip(), a["attrs"]["href"]) for a in chooser.select("a")]
            self.assertIn(("Go back", "/return/"), links, f"Opening the chooser should retain the way back. Got {links!r}.")
