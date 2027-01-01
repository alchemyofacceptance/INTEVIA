"""Fly A · protected identity, privacy, exact acknowledgement and local recovery."""
from copy import deepcopy
from html import unescape
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.session import SESSION_ACCESS_EPOCH_KEY
from intevia import fly_warning
from intevia.fly_drafts import NONCE
from tests.test_f0_ui import installed_browser
from tests.test_personal_library_records import published_source
from tests.test_personal_study_notes import _write, _save
from tests.test_personal_study_notes_access import _leave
from tests import test_law_acts as members
from tests.test_uc1_office_page import signed_in


class MemberTests(TransactionTestCase):
    def setUp(self):
        middleware = list(settings.MIDDLEWARE)
        middleware.insert(1, "intevia.fly_warning.Warning")
        middleware.insert(middleware.index("django.middleware.csrf.CsrfViewMiddleware") + 1,
                          "intevia.fly_drafts.Submission")
        engines = deepcopy(settings.TEMPLATES)
        engines[0]["OPTIONS"]["context_processors"].append("intevia.fly_warning.presentation")
        for part in (override_settings(MIDDLEWARE=middleware, TEMPLATES=engines, ALLOWED_HOSTS=["testserver"],
                                       SESSION_SAVE_EVERY_REQUEST=True,
                                       SESSION_ENGINE="django.contrib.sessions.backends.db"),
                     patch.dict(os.environ, INTEVIA_MODE="live")):
            part.__enter__()
            self.addCleanup(part.__exit__, None, None, None)

    def test_no_session_extension_and_no_public_schedule(self):
        _, member, _, _ = published_source()
        client = signed_in(member)
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        sample = dict(now=1770000001, target=1770000480, expiry=1770000840)
        with patch.object(fly_warning.NOTICE, "display", return_value=sample):
            page = client.get(reverse("my_study_notes"), secure=True)
            self.assertContains(page, 'id="intevia-maintenance"', count=1)
            self.assertContains(page, "Save your work before then.")
            self.assertNotContains(self.client.get(reverse("login"), secure=True), "intevia-maintenance")
            before = Session.objects.get(pk=key)
            with CaptureQueriesContext(connection) as queries:
                poll = client.get("/_update-status", secure=True)
            self.assertEqual(poll.json(), sample)
            self.assertFalse(poll.cookies)
            self.assertIn("no-store", poll["Cache-Control"])
            for query in queries:
                self.assertNotRegex(query["sql"], r"(?i)^\s*(INSERT|UPDATE|DELETE|MERGE)\b")
            after = Session.objects.get(pk=key)
            self.assertEqual((after.expire_date, after.session_data), (before.expire_date, before.session_data))
            session = client.session
            session[SESSION_ACCESS_EPOCH_KEY] += 1
            session.save()
            for caller in (client, self.client):
                refused = caller.get("/_update-status", secure=True)
                self.assertEqual((refused.status_code, refused.content), (401, b""))
                self.assertFalse(refused.cookies)

    def test_non_editor_rechecks_scope_across_session_and_departure(self):
        org, owner, source, _ = published_source()
        author = members.add_member(org)
        client = signed_in(author)
        page = client.get(_write(source), secure=True)
        scope = unescape(re.search(r'data-scope="([^"]+)"', page.content.decode())[1])
        headers = {"HTTP_X_DRAFT_SCOPE": scope}
        self.assertContains(client.get(reverse("my_study_notes"), secure=True), "core/drafts.js")
        fresh = signed_in(author)
        allowed = fresh.get("/_draft-scope", secure=True, **headers)
        self.assertEqual(set(allowed.json()["fields"]), {"content"})
        self.assertFalse(allowed.cookies)
        self.assertEqual(signed_in(owner).get("/_draft-scope", secure=True, **headers).json()["fields"], {})
        self.assertEqual(self.client.get("/_draft-scope", secure=True, **headers).status_code, 401)
        self.assertFalse(fresh.get("/_draft-scope", secure=True, HTTP_X_DRAFT_SCOPE=scope+"x").content)
        _leave(org, author)
        denied = fresh.get("/_draft-scope", secure=True, **headers)
        self.assertEqual(denied.json()["fields"], {})
        self.assertIs(denied.json()["denied"], True)
        self.assertFalse(denied.cookies)

    def test_preview_cannot_clear_or_supply_a_save_receipt(self):
        _, author, source, _ = published_source()
        client = signed_in(author)
        path = _write(source)
        form = client.get(path, secure=True)
        words = "Last word · **one**"
        preview = client.post(path, {"state": form.context["state"], "content": words,
                                    "action": "preview", NONCE: "a"*32}, secure=True)
        self.assertNotIn("__Host-iv-"+"a"*32, preview.cookies)
        response = client.post(path, _save(preview) | {NONCE: "b"*32}, secure=True)
        self.assertEqual(response.status_code, 302)
        for nonce, expected in (("a"*32, False), ("b"*32, True)):
            proof = client.get("/_draft-scope", secure=True, HTTP_X_DRAFT_SUBMISSION=nonce)
            self.assertIs(proof.json()["confirmed"], expected)
            self.assertNotIn(words.encode(), proof.content)
            self.assertFalse(proof.cookies)

    def test_editor_reuses_original_render_and_defers_both_scripts(self):
        _, author, source, _ = published_source()
        client = signed_in(author)
        with patch("intevia.fly_drafts._read", side_effect=AssertionError("second render")) as probe:
            page = client.get(_write(source), secure=True)
        probe.assert_not_called()
        html = page.content.decode()
        for name in ("drafts", "release"):
            self.assertRegex(html, rf'<script defer src="[^"]*/core/{name}\.js"></script>')
        raw = unescape(re.search(r'data-draft-baseline="([^"]+)"', html)[1])
        fields = json.loads(raw)
        self.assertEqual(set(fields), {"content"})
        self.assertRegex(fields["content"], r"^[a-f0-9]{64}$")
        scope = unescape(re.search(r'data-scope="([^"]+)"', html)[1])
        read = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=scope, secure=True)
        self.assertEqual(read.json()["fields"], fields)
        self.assertFalse(read.cookies)

    def test_unreadable_baseline_leaves_the_original_editor_and_preview(self):
        _, author, source, _ = published_source()
        client = signed_in(author)
        path = _write(source)
        with patch("intevia.fly_drafts.field_versions", side_effect=ValueError("ambiguous")):
            page = client.get(path, secure=True)
            self.assertContains(page, 'data-draft-baseline=""')
            self.assertContains(page, 'name="content"')
            self.assertContains(page, 'value="preview"')
            scope = unescape(re.search(r'data-scope="([^"]+)"', page.content.decode())[1])
            result = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=scope, secure=True)
            self.assertEqual((result.status_code, result.content), (502, b""))
            self.assertFalse(result.cookies)
            response = client.post(path, {"state": page.context["state"], "content": "My new words",
                                          "action": "preview"}, secure=True)
        self.assertContains(response, "My new words")
        self.assertContains(response, 'value="save"')

    def test_unavailable_locator_cannot_block_the_page(self):
        _, author, source, _ = published_source()
        client = signed_in(author)
        with patch("intevia.fly_drafts.scope", side_effect=ValueError("unavailable")):
            page = client.get(_write(source), secure=True)
        self.assertContains(page, "Draft recovery could not identify this form.")
        self.assertContains(page, 'name="content"')
        self.assertContains(page, 'value="preview"')

    def _clearance(self, client, address, field, *, via=None, current=False):
        """A real GET must offer the field. Its probe must return the same opaque baseline."""
        from django.test import RequestFactory
        from django.urls import resolve
        from intevia.fly_drafts import scope
        from src.intevia.services import _draft_snapshot

        page = client.get(address, secure=True)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        baseline = re.search(r'data-draft-baseline="([^"]+)"', html)
        self.assertIsNotNone(baseline, page.wsgi_request.resolver_match.url_name)
        expected = json.loads(unescape(baseline[1]))
        self.assertIn(field, expected)
        locator = unescape(re.search(r'data-scope="([^"]+)"', html)[1])
        locators = [locator]
        if via:
            # Exercise the separate POST-to-GET mapping without submitting anything.
            original = page.wsgi_request
            path = reverse(via, kwargs=original.resolver_match.kwargs)
            post = RequestFactory().post(path, secure=True)
            post.resolver_match = resolve(path)
            mapped = scope(post, fly_warning.member_key(original.intevia_identity))
            self.assertEqual(mapped, locator)
            locators.append(mapped)
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        before = Session.objects.get(pk=key)
        for value in locators:
            with CaptureQueriesContext(connection) as seen:
                result, failure = self._probe(client, value)
            self.assertEqual(result.status_code, 200, failure)
            self.assertEqual(result.json()["fields"], expected)
            self.assertNotIn("denied", result.json())
            self.assertFalse(result.cookies)
            after = Session.objects.get(pk=key)
            self.assertEqual((after.expire_date, after.session_data), (before.expire_date, before.session_data))
            self.assertTrue(all(re.fullmatch("[a-f0-9]{64}", v) for v in expected.values()))
            self.assertFalse(_draft_snapshot.active())
            sql = [q["sql"].strip().upper() for q in seen]
            self.assertTrue(any(q.startswith("SET TRANSACTION READ ONLY") for q in sql))
            self.assertEqual(any("ISOLATION LEVEL REPEATABLE READ" in q for q in sql), not current)
            self.assertFalse(any(re.search(
                r"^\s*(INSERT|UPDATE|DELETE|MERGE)\b|\bFOR (NO KEY )?UPDATE\b|"
                r"S015_(LOCK_ORGANISMS|REGISTER_ORGANISM_LOCK)|LIBRARY_BIND_PERSONAL_LOGIN", q)
                for q in sql), "A scope read requested a write or lock.")
        return locator

    def test_note_scope_snapshot_and_return_to_ordinary_locking(self):
        from uuid import uuid4
        from src.intevia.services import personal_library
        from tests.test_personal_library_records import request_for

        org, _, saved, source = published_source()
        actor = members.add_member(org)
        link = reverse("library_document", args=[saved.document_key])
        key = personal_library.create_note(request_for(actor), note_key=uuid4(),
                                           words=f"Private note [Source]({link})", **source)
        client = signed_in(actor)
        self._clearance(client, _write(saved), "content")
        edit = reverse("study_note_edit", args=[key])
        locator = self._clearance(client, edit, "content")
        with CaptureQueriesContext(connection) as seen:
            ordinary = client.get(_write(saved), secure=True)
        self.assertEqual(ordinary.status_code, 200)
        self.assertTrue(any("FOR NO KEY UPDATE" in q["sql"].upper() for q in seen))
        self.assertTrue(any("S015_LOCK_ORGANISMS" in q["sql"].upper() for q in seen))

        # Departure ends source admission, but never ownership of a surviving note.
        _leave(org, actor)
        self.assertEqual(self._clearance(client, edit, "content"), locator)
        personal_library.remove_note(request_for(actor), note_key=key)
        lost = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=locator, secure=True)
        self.assertIs(lost.json()["denied"], True)
        self.assertEqual(lost.json()["fields"], {})
        self.assertNotIn(b"Private note", lost.content)

    def test_document_author_and_exact_draft(self):
        from tests import test_library_document_publication as publication

        lo, actor = members.ordinary_birth()
        client = signed_in(actor)
        self._clearance(client, reverse("library_document_add", args=[lo.organism_id]), "content")
        draft = publication._add(publication._args(lo, actor))
        args = [lo.organism_id, draft.document_key, draft.version_number]
        self._clearance(client, reverse("library_document_edit", args=args), "title")

    def test_circle_creation_and_application_scope(self):
        from src.intevia.services import circle_commands
        from tests.test_circle_short_labels import request

        lo, actor = members.ordinary_birth()
        self._clearance(signed_in(actor), reverse("circle_birth", args=[lo.organism_id]), "purpose")
        circle = circle_commands.form(**request(lo, actor))
        page = reverse("circle_page", args=[lo.organism_id, circle.circle_uuid])
        self._clearance(signed_in(members.add_member(lo)), page, "message", via="circle_join")

    def test_education_course_lineage_and_session_scope(self):
        """The draft probe matches the field baseline of each Course and Session editor."""
        from core.education_pages import address
        from tests import test_education_curriculum as curriculum

        lo, actor = members.ordinary_birth()
        owner = curriculum.circle(lo, actor)
        curriculum.grant(lo, actor, owner)
        place, _ = curriculum.placed_course(lo, actor, owner)
        client = signed_in(actor)
        where = dict(circle=owner.circle_uuid, group=place.introduced_in.curriculum.curriculum_uuid,
                     course=place.course.course_id)
        for task in ("edit", "write"):
            with self.subTest(task=task):
                self._clearance(client, address(lo.organism_id, task, **where), "title")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_discussion_start_reply_and_author_edit(self):
        from tests.test_board_discussion_audience import topic_at
        from tests.test_uc2_pages import seated_board

        owner, board, _, _, trustee = seated_board()
        _, _, topic = topic_at(owner, board, trustee)
        client = signed_in(trustee)
        base = [owner.organism_id, board.circle_uuid]
        thread = base + [topic["thread"]]
        for route, args, via in (
            ("discussion_start_form", base, "discussion_start"),
            ("discussion_topic", thread, "discussion_reply"),
            ("discussion_edit_form", thread + [topic["post"]], "discussion_edit"),
        ):
            with self.subTest(route=route):
                self._clearance(client, reverse(route, args=args), "markdown", via=via)

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_policy_origin_result_and_alternative(self):
        from src.intevia.services import policy_proposals
        from tests.test_c500_followups import case_at_result

        scope, signature = case_at_result(self)
        client = signed_in(scope["credential"].intevia_identity)
        base = [scope["organism_uuid"], scope["circle_uuid"]]
        query = "?policy=" + str(signature["binding"])
        self._clearance(client, reverse("policy_suggestion", args=base[:1]) + query, "title")
        origin = base + [signature["origin_thread"], signature["origin_result"]]
        self._clearance(client, reverse("result_policy_suggestion", args=origin) + query, "title")
        thread = policy_proposals.start_revision(title="Review the policy", **signature)
        self._clearance(client, reverse("alternative_policy_suggestion", args=base + [thread]), "title")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=False)
    def test_bundle_opening_and_authored_part(self):
        from src.intevia.services import bundled_ballots
        from tests.test_c500_bundle import payment

        signature, _, opening = payment(self)
        client = signed_in(signature["credential"].intevia_identity)
        args = [signature["organism_uuid"], signature["circle_uuid"], signature["origin_thread"]]
        url = reverse("bundle_policy", args=args) + "?policy=" + str(signature["binding"])
        self._clearance(client, url, "text_0")
        thread = bundled_ballots.form(payment_opening=opening, **signature)
        self.assertEqual(thread, args[2])
        self._clearance(client, reverse("bundle_edit", args=args + ["policy"]), "text_0")
        self._clearance(client, reverse("bundle_edit", args=args + ["payment"]), "words")

    def test_apply_requires_current_records_and_rechecks_eligibility(self):
        from uuid import uuid4
        from src.intevia.services import organism_application_reads as reads
        from tests.s015_0021_support import register_test_learner

        actor = register_test_learner(username="scope-" + uuid4().hex)
        client = signed_in(actor)
        owner = uuid4()
        token = reads._apply_signer("selection", actor).sign(str(owner))
        page = reverse("organisation_apply", args=[token])
        row = (owner, "Organisation", uuid4(), "Why join?", 900, "READY")
        with patch.object(reads.OrganismApplicationReader, "_discover", return_value=[row]) as find:
            locator = self._clearance(client, page, "reason", current=True)
            self.assertEqual(find.call_args.args[2:4], (owner, True))
            find.return_value = [(owner, row[1], None, *row[3:])]
            missing = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=locator, secure=True)
            self.assertIs(missing.json()["denied"], True)
            self.assertEqual(missing.json()["fields"], {})
            find.return_value = []
            denied = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=locator, secure=True)
        self.assertIs(denied.json()["denied"], True)
        self.assertEqual(denied.json()["fields"], {})

    def test_rebinding_failure_prevents_any_form_read(self):
        _, actor, source, _ = published_source()
        client = signed_in(actor)
        locator = self._clearance(client, _write(source), "content")
        with patch("intevia.fly_drafts.authenticated", return_value=None), patch("intevia.fly_drafts._read") as read:
            response = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=locator, secure=True)
        read.assert_not_called()
        self.assertEqual((response.status_code, response.content), (502, b""))
        self.assertFalse(response.cookies)

    def test_unexpected_lock_fails_closed_and_probe_context_resets(self):
        from src.intevia.services import _draft_snapshot
        from core.models import Identity

        _, actor, source, _ = published_source()
        client = signed_in(actor)
        page = client.get(_write(source), secure=True)
        locator = unescape(re.search(r'data-scope="([^"]+)"', page.content.decode())[1])

        def incompatible(*args):
            Identity.objects.select_for_update().get(pk=actor.pk)
            return {"content": "unexpected"}

        with patch("intevia.fly_drafts._read", side_effect=incompatible) as read:
            response = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=locator, secure=True)
        read.assert_called_once()
        self.assertEqual((response.status_code, response.content), (502, b""))
        self.assertFalse(_draft_snapshot.active())
        self._clearance(client, _write(source), "content")

    @staticmethod
    def _probe(client, locator):
        """Observe the guard only in this test request. Never format the exception."""
        import sys

        private = fly_warning.private
        failure = None

        def observe(response):
            nonlocal failure
            # Warning builds the private 502 inside its except block.
            if response.status_code == 502 and sys.exception() is not None:
                failure = type(sys.exception()).__name__
            return private(response)

        with patch.object(fly_warning, "private", new=observe):
            result = client.get("/_draft-scope", HTTP_X_DRAFT_SCOPE=locator, secure=True)
        return result, failure

    def test_deferred_document_probe_class_only_and_recovery(self):
        from django.template.response import TemplateResponse
        from src.intevia.services import _draft_snapshot

        lo, actor = members.ordinary_birth()
        client = signed_in(actor)
        address = reverse("library_document_add", args=[lo.organism_id])
        locator = self._clearance(client, address, "content")
        original = fly_warning.private
        snapshots = []

        def leave_unrendered(response):
            snapshots.append((_draft_snapshot.active(), response.is_rendered))
            return response  # Reproduce the premature content read from A v1.2.

        with patch.object(TemplateResponse, "render", new=leave_unrendered):
            result, failure = self._probe(client, locator)
        self.assertEqual(snapshots, [(True, False)])
        self.assertEqual(failure, "ContentNotRenderedError")
        self.assertEqual((result.status_code, result.content), (502, b""))
        self.assertIn("no-store", result["Cache-Control"])
        self.assertFalse(result.cookies)
        self.assertTrue(all(failure not in value for value in result.headers.values()))
        self.assertIs(fly_warning.private, original)
        self.assertFalse(_draft_snapshot.active())
        self.assertEqual(self._clearance(client, address, "content"), locator)

    def test_document_probe_keeps_picker_recheck_on_both_forms(self):
        from src.intevia.services import library_documents as docs
        from tests import test_library_document_publication as publication

        lo, actor = members.ordinary_birth()
        client = signed_in(actor)
        draft = publication._add(publication._args(lo, actor))
        edit = [lo.organism_id, draft.document_key, draft.version_number]
        authority = docs._authority
        for name, args in (("library_document_add", [lo.organism_id]), ("library_document_edit", edit)):
            with self.subTest(route=name):
                locator = self._clearance(client, reverse(name, args=args), "content")
                # Edit also admits the saved version before entering the picker.
                admitted = 2 if name == "library_document_edit" else 1

                def refuse_final(*inputs):
                    nonlocal admitted
                    if not admitted:
                        raise docs._Inactive
                    admitted -= 1
                    return authority(*inputs)

                with patch.object(docs, "_authority", new=refuse_final):
                    result, failure = self._probe(client, locator)
                self.assertEqual(result.status_code, 200, failure)
                self.assertIs(result.json()["denied"], True)
                self.assertEqual(result.json()["fields"], {})
                self.assertFalse(result.cookies)


class BrowserTests(SimpleTestCase):
    """Exercise the actual deferred script and stylesheet in a local Chrome document."""

    def test_draft_notice_is_inserted_inside_the_main_column(self):
        """The draft notice is inserted into the page's main column."""
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is not installed")
        script = Path(__file__).resolve().parents[1] / "core/static/core/drafts.js"
        check = r"""
const fs = require('fs'), vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8').split('  const tell =')[0] + '\n})();';
for (const page of ['application', 'policy', 'study']) {
  const placed = [], shell = {dataset: {}, after: x => placed.push(['outer', x])};
  const main = {prepend: x => placed.push(['main', x])};
  const document = {getElementById: x => x === 'main-content' ? main : shell,
    createElement: () => ({setAttribute() {}})};
  vm.runInNewContext(source, {document});
  if (placed.length !== 1 || placed[0][0] !== 'main' || placed[0][1].className !== 'notice')
    throw Error(page + ' notice is not in the main column');
}
"""
        subprocess.run([node, "-e", check, str(script)], check=True, capture_output=True, timeout=10)

    def _walk(self, scenario, *, failure="", baseline=True, early=False, heading=False, seeded=True):
        root = Path(__file__).resolve().parents[1] / "core/static/core"
        html = r"""<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="@css@">
        <div id="intevia-maintenance" data-logout="/logout/" data-scope="creator" data-post="no"></div>
        <script>
        const shell = document.querySelector("#intevia-maintenance");
        const member = "a".repeat(64), rev = "b".repeat(64), key = "intevia.tab.words.1";
        const marker = "intevia.signout.1", old = "unpublished · earlier", generation = "initial";
        shell.dataset.member = member;
        const versions = v => @withHeading@ ? {heading:v,words:v} : {words:v};
        if (@baseline@) shell.dataset.draftBaseline = JSON.stringify(versions(rev));
        const edited = Date.now() - 1000;
        const seed = {member,generation,scope:"creator",id:"earlier",seq:1,edited,until:edited+86400000,
          pending:true,key:JSON.stringify(["words"]),revision:JSON.stringify([rev]),
          words:[{name:"words",value:old,format:"plain"}]};
        localStorage.setItem(marker,generation);
        if (@seeded@) sessionStorage.setItem(key,JSON.stringify([seed]));
        let failure=@failure@, calls=0, aborted=0, revision=rev, leaked=false;
        window.fetch = async (url, options) => {
          calls++;
          if (url!=="/_draft-scope" || options.body || JSON.stringify(options.headers).includes("unpublished"))
            leaked=true;
          if (failure==="offline") throw new TypeError("no connection");
          if (failure==="timeout") return new Promise((resolve,reject)=>{
            options.signal.addEventListener("abort",()=>{
              aborted++; reject(new DOMException("time limit","AbortError"));
            },{once:true});
          });
          const status=Number(failure)||200;
          return {status,ok:status===200,json:async()=>({
            member, fields:failure==="mismatch" ? {other:rev} : versions(revision)
          })};
        };
        </script>
        <script defer src="@script@"></script>
        <h1>Still here</h1>
        <form method="post">@heading@<textarea name="words" required></textarea>
          <input type="password" name="private" value="never stored">
          <button type="submit" name="action" value="save">Save</button>
        </form><output id="proof">unfinished</output>
        <script>
        const form=document.querySelector("form"), word=form.elements.words, save=form.querySelector("button");
        if (@early@) word.value="unpublished · before defer";
        const proof=document.querySelector("#proof"), steps=ms=>new Promise(resolve=>setTimeout(resolve,ms));
        const stored=()=>JSON.parse(sessionStorage.getItem(key)||"[]");
        const restore=()=>document.querySelector("[data-draft-recovery] button");
        const check=(ok,label)=>{if (!ok) throw Error(label)};
        const visible=el=>el.isConnected && el.getClientRects().length>0 &&
          getComputedStyle(el).visibility==="visible" && getComputedStyle(el).pointerEvents!=="none";
        const usable=()=>visible(form)&&visible(word)&&visible(save)&&!word.disabled&&!word.readOnly&&
          !save.disabled&&!word.closest("[inert]")&&visible(document.querySelector("h1"));
        const type=text=>{
          word.focus(); word.value=text; word.dispatchEvent(new Event("input",{bubbles:true}));
        };
        let submits=0, ordinary=true;
        form.addEventListener("submit",e=>{
          ordinary &&= !e.defaultPrevented && e.submitter===save;
          e.preventDefault(); // Observe the unblocked event without navigating.
          const data=new FormData(form,e.submitter);
          ordinary &&= data.get("action")==="save" && data.get("words")===word.value &&
            /^[0-9a-f]{32}$/.test(data.get("_intevia_draft_submission"));
          submits++;
        });
        document.addEventListener("DOMContentLoaded",async()=>{
          try {
            check(usable(),"original form at load");
            @scenario@
            check(!leaked,"draft in check");
            proof.textContent="ok";
          } catch(error) { proof.textContent="failed "+error.message; }
        });
        </script>"""
        html = (html.replace("@css@", (root / "release.css").as_uri())
                .replace("@withHeading@", json.dumps(heading))
                .replace("@heading@", '<input type="text" name="heading" value="My heading">' if heading else "")
                .replace("@script@", (root / "drafts.js").as_uri())
                .replace("@baseline@", json.dumps(baseline)).replace("@failure@", json.dumps(failure))
                .replace("@early@", json.dumps(early)).replace("@seeded@", json.dumps(seeded)).replace("@scenario@", scenario))
        with tempfile.TemporaryDirectory() as work:
            page = Path(work) / "drafts.html"
            page.write_text(html, encoding="utf-8")
            browser = installed_browser()
            self.assertTrue(browser, "Set CHROME_BIN to the installed Chromium browser.")
            args = [browser, "--headless", "--disable-gpu", "--disable-dev-shm-usage", "--dump-dom",
                    "--virtual-time-budget=15000", "--user-data-dir="+str(Path(work)/"browser")]
            if os.name != "nt" and os.geteuid() == 0:
                args.append("--no-sandbox")
            result = subprocess.run([*args, page.as_uri()], capture_output=True, check=True, timeout=40)
        proof = re.search(r'<output id="proof">([^<]+)</output>', result.stdout.decode("utf-8"))
        self.assertIsNotNone(proof, "The local draft walk did not finish.")
        self.assertEqual(proof[1], "ok")

    def test_draft_notice_tracks_stored_copy(self):
        """The column-width notice follows an actual stored draft, with a UTC date and minute."""
        self._walk(r"""
            const notice=document.querySelector("[data-draft-notice]");
            check(notice.hidden && !stored().length,"empty form already warned");
            type("A new draft");
            check(!notice.hidden && stored().length===1,"saved draft has no notice");
            check(notice.classList.contains("form-width") && notice.nextElementSibling===form,"notice not beside form");
            check(notice.textContent==="Your words are kept in this tab for up to 24 hours. On a shared computer, save or discard them before you leave.","wrong notice words");
            window.dispatchEvent(new Event("online")); await steps(80);
            const line=document.querySelector("[data-copy] p");
            check(line && /Draft 1 · [0-9]{1,2} [A-Za-z]+ [0-9]{4}, [0-9]{2}:[0-9]{2} UTC/.test(line.textContent),"wrong draft date");
            window.confirm=()=>true;
            document.querySelector("[data-copy] button:last-child").click();
            check(notice.hidden && !stored().length,"discard left notice");
        """, seeded=False)

    def _failed_check(self, failure, why):
        self._walk(r"""
            type("unpublished · while checking");
            check(usable() && stored().length===2,"first input independent of recovery");
            if (failure==="timeout") {
              save.click();
              check(submits===1 && ordinary && usable(),"native submit during timeout");
            }
            await steps(failure==="timeout"?10200:50);
            check(calls>0 && (failure!=="timeout" || aborted>0),"no failed probe observed");
            check(usable() && word.value==="unpublished · while checking","form after failure");
            check(!restore() && !document.querySelector("[data-draft-recovery] textarea"),"recovery leaked");
            check(document.querySelector(".notice").textContent.includes(@why@),"missing explanation");
            type("unpublished · after failure");
            const before=submits, checks=calls;
            save.click();
            check(submits===before+1 && ordinary && calls===checks,"native Save blocked or intercepted");
            check(stored().some(r=>r.id==="earlier" && r.until===seed.until && r.words[0].value===old),
                  "uncertain reply discarded earlier copy");
            check(stored().some(r=>r.words[0].value===word.value),"last keystroke lost");
            check(!sessionStorage.getItem(key).includes("never stored"),"noneditable value");
            failure=""; window.dispatchEvent(new Event("online")); await steps(50);
            check(usable() && restore() && submits===before+1,"reconnect or replay");
        """.replace("@why@", json.dumps(why)), failure=failure, baseline=False)

    def test_scope_refused_keeps_native_form(self):
        self._failed_check("403", "access to this form was refused")

    def test_scope_timeout_keeps_native_form(self):
        self._failed_check("timeout", "took too long to answer. Your words are still on this page.")

    def test_while_closed_the_notice_says_where_the_words_are_and_goes_when_open(self):
        """While INTEVIA is closed the notice says whether the words are on the page or kept in the tab, and it goes when INTEVIA answers."""
        self._walk(r"""
            const said=()=>{const p=document.querySelector(".notice");return p.hidden ? "" : p.textContent;};
            const closed=async()=>{document.dispatchEvent(new CustomEvent("intevia:unavailable",{detail:503}));await steps(20);};
            const words=where=>"INTEVIA is being updated. "+where+"You can go on in a few minutes.";
            await steps(30); await closed();
            check(said()===words(""),"an empty form: "+said());
            type("A new draft"); await closed();
            check(said()===words("Your words are still on this page. "),"typed words: "+said());
            window.dispatchEvent(new Event("focus")); await steps(40);
            check(said()===words("Your words are still on this page. "),"gone too early: "+said());
            window.dispatchEvent(new Event("pagehide")); await closed();
            check(!word.value && said()===words("Your words are kept in this tab. "),"put away: "+said());
            document.dispatchEvent(new Event("intevia:available")); await steps(60);
            check(said()==="" && restore(),"open again: "+said());
        """, seeded=False)

    def test_scope_offline_keeps_native_form(self):
        self._failed_check("offline", "could not be reached. Your words are kept in this tab. INTEVIA tries again by itself.")

    def _invalid_active_copy(self, offset_ms):
        self._walk(r"""
            // Bind a real active row first. An invalid seed at startup would
            // disappear before bind() and never exercise the live form.
            const text = "unpublished · still writing";
            type(text);
            const active = stored().find(r => r.id !== seed.id);
            check(active && active.words.length === 2, "no active two-field copy");
            const area = document.querySelector("[data-draft-recovery]");
            const offered = () => [...area.children].some(el => el.dataset.copy === active.id);
            const ready = new Promise(resolve => {
              const observer = new MutationObserver(() => {
                if (offered()) { observer.disconnect(); resolve(); }
              });
              observer.observe(area, {childList:true});
            });
            window.dispatchEvent(new Event("online"));
            await ready;

            // Retain the active ID and sequence. Only its stored times change.
            const now = Date.now();
            active.edited = now + (@offset@);
            active.until = active.edited + 86400000;
            sessionStorage.setItem(key, JSON.stringify([seed, active]));
            type(word.value + "!");
            check(usable() && word.value === text + "!", "lost words or final keystroke");
            check(visible(form.elements.heading) && form.elements.heading.value === "My heading",
                  "another field was cleared");
            check(!offered(), "invalid offer survived");
            const copies = stored(), fresh = copies.find(r => r.id !== seed.id);
            check(copies.length === 2 && copies.some(r => r.id === seed.id) &&
                  !copies.some(r => r.id === active.id), "wrong stored copy removed");
            check(fresh && fresh.seq === 1 && fresh.edited >= now && fresh.edited <= Date.now() &&
                  fresh.until === fresh.edited + 86400000, "missing fresh lifetime");
            check(fresh.words.some(w => w.name === "words" && w.value === text + "!") &&
                  fresh.words.some(w => w.name === "heading" && w.value === "My heading"),
                  "fresh copy differs from the form");
            check(document.querySelector(".notice").textContent ===
                  "The saved copy has expired. Nothing on this page has changed.", "expiry notice");
        """.replace("@offset@", str(offset_ms)), heading=True)

    def test_expired_active_copy_keeps_fields_and_keystroke(self):
        self._invalid_active_copy(-86400001)

    def test_future_active_copy_keeps_fields_and_keystroke(self):
        self._invalid_active_copy(60000)

    def test_early_input_and_two_instances_share_one_scope_read(self):
        self._walk(r"""
            await steps(40);
            check(stored().length===2 && stored().some(r=>r.words[0].value===word.value),
                  "early typing not captured");
            check(calls===0 && usable(),"unnecessary first read");
            window.dispatchEvent(new Event("online")); await steps(40);
            check(calls===1 && usable(),"duplicate scope render");
            check(document.querySelectorAll("[data-copy]").length===2,"instances merged");
            check(word.value==="unpublished · before defer","early text replaced");
        """, early=True)

    def test_same_tab_lapse_stale_copy_and_exit(self):
        self._walk(r"""
            await steps(30);
            check(restore() && calls===0,"fresh GET repeated the scope render");
            failure="403"; restore().click(); await steps(30);
            check(!restore() && usable() && !word.value && stored().length===1,"failed Restore");
            const trigger=async()=>{window.dispatchEvent(new Event("online"));await steps(40);};
            for (failure of ["503","401","mismatch","502"]) {
              await trigger();
              check(usable() && !restore() && !word.value && stored().length===1,"unavailable recovery");
            }
            failure=""; await trigger(); restore().click(); await steps(40);
            check(word.value===old && usable() && !submits,"restore did not refill safely");
            check(!document.querySelector("[data-draft-restoring]"),"lingering mask");
            type("unpublished · last");
            window.dispatchEvent(new Event("pagehide"));
            check(usable() && !word.value && !restore(),"history retained visible draft");
            revision="c".repeat(64);
            await trigger(); restore().click(); await steps(40);
            const copy=document.querySelector("[data-draft-recovery] textarea");
            check(copy.readOnly && copy.value.includes("unpublished · last") && !word.value,"revision conflict");
            localStorage.setItem(marker,"later-sign-out"); await trigger();
            check(usable() && !sessionStorage.getItem(key) && !restore() && !submits,"sign-out");
        """)
