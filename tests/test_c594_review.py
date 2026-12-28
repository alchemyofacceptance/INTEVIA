"""Exercise the reviewed Policy form spacing, payment edit gate and stylesheet readers."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import RequestFactory, SimpleTestCase

from core import discussion_edit
from tests import test_c594_forms
from tests.test_f0_ui import installed_browser


class ReviewTests(SimpleTestCase):
    def test_payment_card_obeys_editor_gate(self):
        """An open editable payment gets a link. Hidden, locked, withheld and other-authored openings and discussion or navigation refusals get none."""
        org, circle, thread, post = [uuid4() for _ in range(4)]
        request = RequestFactory().get("/")
        for case, hidden, own, vote in (
            ("open", False, True, {}), ("hidden", True, True, {}),
            ("locked", False, True, {"phase": "VOTING"}), ("withheld", False, True, None),
            ("other author", False, False, {}),
        ):
            def target(request, org, circle, thread, post, context):
                context.update(topic={"topic_type": "SUGGESTION"}, vote=vote)
                return ({"post_uuid": post, "post_number": 1, "hidden": hidden, "thread_uuid": thread,
                         "markdown": "Approve one payment."}, {"own": {post} if own else set()})

            # A real post carries its Topic and words. No record decides this payment; it is no seat or review vote.
            with self.subTest(case=case), patch.object(discussion_edit, "_target", target), \
                    patch("core.vote_words.fixed_by_record", return_value=False), \
                    patch.object(discussion_edit.discussion_posts, "seat_vote_words", return_value=False), \
                    patch.object(discussion_edit.discussion_posts, "review_vote_words", return_value=False), \
                    patch.object(discussion_edit.discussion_posts, "law_vote_words", return_value=False), \
                    patch.object(discussion_edit.forms, "issue_form", return_value="reviewed"):
                link = discussion_edit.payment_edit_link(request, org, circle, thread, post, None, None)
                self.assertEqual(bool(link), case == "open", f"Opening the Policy form for the {case} payment should offer Edit wording only when its editor admits it. Got {link!r}.")

        for refusal in (discussion_edit.discussion.DiscussionUnavailable, discussion_edit.member_navigation.NavigationUnavailable):
            with self.subTest(refusal=refusal.__name__), patch.object(discussion_edit, "_target", side_effect=refusal()):
                link = discussion_edit.payment_edit_link(request, org, circle, thread, post, None, None)
                self.assertIsNone(link, f"Opening the payment editor after {refusal.__name__} should offer no link. Got {link!r}.")

    def test_compiled_stylesheet_reads_use_utf8(self):
        """Stylesheet, template and F0 script reads explicitly use UTF-8 for literal paths, ordinary and typed assignments, and template iterators."""
        def missing_encodings(source):
            def asset_path(expr, names):
                for part in ast.walk(expr):
                    if isinstance(part, ast.Name) and part.id in names:
                        return True
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        if part.value.endswith((".css", ".html", "f0.js")):
                            return True
                return False

            misses = []

            class AssetReads(ast.NodeVisitor):
                def __init__(self):
                    self.names = set()

                def visit_FunctionDef(self, node):
                    outer = self.names
                    self.names = outer.copy()
                    self.generic_visit(node)
                    self.names = outer

                visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

                def bind(self, target, value):
                    if isinstance(target, ast.Name):
                        if asset_path(value, self.names):
                            self.names.add(target.id)
                        else:
                            self.names.discard(target.id)

                def visit_Assign(self, node):
                    self.visit(node.value)
                    for target in node.targets:
                        self.bind(target, node.value)

                def visit_AnnAssign(self, node):
                    if node.value is not None:
                        self.visit(node.value)
                        self.bind(node.target, node.value)

                def visit_For(self, node):
                    self.bind(node.target, node.iter)
                    self.generic_visit(node)

                def visit_Call(self, node):
                    if (isinstance(node.func, ast.Attribute) and node.func.attr == "read_text"
                            and asset_path(node.func.value, self.names)):
                        encoding = next((kw.value for kw in node.keywords if kw.arg == "encoding"), None)
                        if not isinstance(encoding, ast.Constant) or encoding.value != "utf-8":
                            misses.append(node.lineno)
                    self.generic_visit(node)

            AssetReads().visit(ast.parse(source))
            return misses

        for declaration in ("sheet", "sheet: Path"):
            example = f"def sample():\n    {declaration} = Path('f0.css')\n    sheet.read_text()"
            missing = missing_encodings(example)
            self.assertEqual(missing, [3], f"Checking {declaration} without an encoding should flag its read on line 3. Got {missing}.")
        offenders = []
        for path in sorted((Path(settings.BASE_DIR) / "tests").glob("*.py")):
            source = path.read_text(encoding="utf-8")
            if "read_text" in source:
                offenders.extend((path.name, line) for line in missing_encodings(source))
        self.assertEqual(offenders, [], f"Reading stylesheets, templates or the F0 script in tests should explicitly decode UTF-8. Found {offenders}.")

    def test_browser_measures_clause_and_notice_gaps(self):
        """Both real form templates separate errors and clauses by 24px and follow 24/8/24/24 at Contributors. Terminal CARE uses 20/20 and CARE before help keeps 21 above."""
        browser = installed_browser()
        self.assertTrue(browser, "Measuring the Policy forms requires an installed Chrome, Chromium or Edge browser.")
        sheet = Path(finders.find("core/f0.css")).resolve().as_uri()
        data = dict(policy=True, selected=True, fields=[dict(name="text_0", key="approval"), dict(name="text_1", key="notice")],
                    authors=[dict(name="Mira Alder")], error="Check the wording.", declaration="I wrote these changes.")
        forms = []
        for template in ("bundle_edit", "policy_suggestion"):
            rendered = test_c594_forms.FilmFormTests().form(template, data)
            form = re.search(r'<form[^>]*class="discussion-form field-stack contributors-form".*?</form>', rendered, re.S)
            self.assertIsNotNone(form, f"Opening {template} should give a Contributors form to measure. It was absent.")
            forms.append(form.group())
        care = '<aside class="notice care"><p>Policy</p><div class="link-row"><a class="button" href="#">Open</a></div>'
        script = """const gap = (a,b) => Math.round(b.getBoundingClientRect().top-a.getBoundingClientRect().bottom);
        const values = [...document.forms].map(f => {
            const error = f.querySelector('.notice'), field = f.querySelectorAll('label:has(textarea)');
            const head = f.querySelector('.contributors-heading'), list = head.nextElementSibling;
            const group = head.parentElement, declaration = group.nextElementSibling;
            return [gap(error,error.nextElementSibling),gap(field[0],field[1]),gap(group.previousElementSibling,head),
                    gap(head,list),gap(list,declaration),gap(declaration,declaration.nextElementSibling),
                    ...Array.from(field, label => gap(label.querySelector('span'),label.querySelector('textarea')))];
        });
        const notice = [...document.querySelectorAll('aside.care')].map(n => [getComputedStyle(n.querySelector('.link-row')).marginBlockStart,getComputedStyle(n).paddingBlockEnd]);
        document.querySelector('output').textContent = JSON.stringify({values,notice});"""
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory, "forms.html")
            page.write_text(f'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="{sheet}"><main>'
                            + "".join(forms) + care + "</aside>" + care + "<p>Help</p></aside></main><output></output><script>" + script + "</script>", encoding="utf-8")
            args = [browser, "--headless", "--disable-gpu", "--disable-dev-shm-usage", "--dump-dom", f"--user-data-dir={directory}/profile"]
            if hasattr(os, "getuid") and os.getuid() == 0:
                args.append("--no-sandbox")
            output = subprocess.run([*args, page.as_uri()], capture_output=True, check=True, timeout=25).stdout
        values = json.loads(re.search(rb"<output>([^<]+)</output>", output)[1])
        for form, gaps in zip(("payment Policy edit", "Policy suggestion"), values["values"], strict=True):
            self.assertEqual(gaps, [24,24,24,8,24,24,8,8], f"Under OA1, the {form} should separate errors, both clauses and Contributors by the specified pixels. Got {gaps}.")
        self.assertEqual(values["notice"][0], ["20px", "20px"], f"Measuring the final CARE command should give equal 20px above and below. Got {values['notice'][0]}.")
        self.assertEqual(values["notice"][1][0], "21px", f"Measuring CARE's command before help should retain 21px above. Got {values['notice'][1]}.")

    def test_phone_domain_labels_and_ordinary_editor_spacing(self):
        """With Discussion, Events or no domain current at 360 and 375px, all five 12px labels fit one line inside their tabs, the phone bar drops 14px and the ordinary editor keeps 24px from field to commands."""
        from django.template.loader import render_to_string

        browser = installed_browser()
        self.assertTrue(browser, "Measuring the narrow domain bar requires Chrome, Chromium or Edge.")
        sheet = Path(finders.find("core/f0.css")).resolve().as_uri()
        names = ("Library", "Education", "Events", "Service", "Discussion")
        states = ("Discussion", "Events", "none")
        cases = [(width, current) for width in (360, 375) for current in states]
        editor = test_c594_forms.FilmFormTests().form("bundle_edit", {"back": "/", "policy": False})
        form = re.search(r'<form[^>]*class="discussion-form field-stack".*?</form>', editor, re.S)[0]
        with tempfile.TemporaryDirectory() as directory:
            for current in states:
                domains = [dict(slug=name.lower(), label=name, url="#", enabled=True, current=name == current)
                           for name in names]
                nav = render_to_string("core/components/domains.html", {"ui": {"domains": domains}})
                Path(directory, current + ".html").write_text(
                    f'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="{sheet}">{nav}<main>{form}</main>',
                    encoding="utf-8")
            frames = "".join(f'<iframe width="{width}" src="{current}.html"></iframe>' for width, current in cases)
            parent = Path(directory, "measure.html")
            parent.write_text('<!doctype html><meta charset="utf-8">' + frames + """<output></output><script>
                window.addEventListener('load',async()=>{
                    const rows=[];
                    for(const frame of document.querySelectorAll('iframe')){
                        const doc=frame.contentDocument,win=frame.contentWindow,bar=doc.querySelector('.domain-nav');
                        await doc.fonts.ready;
                        const items=[...bar.querySelectorAll('.domain-item')].map(tab=>{
                            const label=tab.querySelector('span:not(.sr-only)'), range=doc.createRange();
                            range.selectNodeContents(label);
                            const box=range.getBoundingClientRect(),tabBox=tab.getBoundingClientRect();
                            return [label.textContent,range.getClientRects().length,win.getComputedStyle(label).fontSize,
                                    box.left>=tabBox.left && box.right<=tabBox.right];
                        });
                        const edit=doc.querySelector('textarea'),first=doc.querySelector('.discussion-actions .button');
                        const bottom=bar.getBoundingClientRect().bottom;
                        bar.style.bottom='calc(var(--bar) + var(--safe))';
                        rows.push([items,Math.round(bottom-bar.getBoundingClientRect().bottom),
                             Math.round(first.getBoundingClientRect().top-edit.getBoundingClientRect().bottom)]);
                    }
                    document.querySelector('output').textContent=JSON.stringify(rows);
                });
                </script>""", encoding="utf-8")
            args = [browser,"--headless","--disable-gpu","--disable-dev-shm-usage","--allow-file-access-from-files",
                    "--virtual-time-budget=3000","--dump-dom",f"--user-data-dir={directory}/profile"]
            if hasattr(os,"getuid") and os.getuid()==0:
                args.append("--no-sandbox")
            raw = subprocess.run([*args,parent.as_uri()],capture_output=True,check=True,timeout=25).stdout
        result = re.search(rb"<output>(\[.*?\])</output>",raw)
        self.assertIsNotNone(result, "Opening all narrow frame states should produce measured labels, tab drop and field gap. Browser returned no measurements.")
        for (width, current), (labels, drop, gap) in zip(cases, json.loads(result[1]), strict=True):
            expected = [[name, 1, "12px", True] for name in names]
            self.assertEqual(labels, expected, f"Opening the domain bar with {current} current at {width}px should keep every full-size label on one line within its own tab. Got {labels}.")
            self.assertEqual((drop,gap),(14,24),f"Under OA1, measuring the frame and payment form at {width}px should give 14px of tab drop and 24px from field to commands. Got {drop}, {gap}.")
