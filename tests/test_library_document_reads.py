"""Witness who may read each Library publication and what a refusal reveals."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser, User
from django.contrib.staticfiles import finders
from django.db import DatabaseError, connection
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings
from django.urls import resolve, reverse

from core import models
from src.intevia.services import library_document_reads as reads
from src.intevia.services import library_documents as docs
from src.intevia.services import root_genesis, root_publication
from tests import discussion_support, root_genesis_support, s015_0021_support as support
from tests import test_law_acts as laws
from tests import test_library_document_publication as publishing
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in


def _publish(args, prior=None, circle_id=None):
    if circle_id is None:
        saved = publishing._add(args, prior)
    else:
        draft = replace(publishing._draft(), owning_circle_id=circle_id)
        saved = docs.document(**args, action="add", draft=draft)
    publishing._confirm(args, saved, uuid4())
    return _share_root(args, saved)


def _share_root(args, saved):
    if args["root"]:
        from types import SimpleNamespace
        from src.intevia.services import library_public
        library_public.root_signoff(SimpleNamespace(user=args["credential"]), args["organism_uuid"],
            saved.document_key, saved.version_number, saved.digest, ["yes"] * 3)
        return replace(saved, audience="Public")
    return saved


def _set_views(saved, views):
    home = models.LibraryDocument.objects.get(document_key=saved.document_key)
    models.LibraryDocumentViewCount.objects.update_or_create(document=home, defaults={"views": views})


class DocumentReadTests(TransactionTestCase):
    def _read(self, saved, credential=None, number=None):
        row = reads.read_document(credential=credential, document_key=saved.document_key, version_number=number)
        self.assertIsNotNone(row, "The reader must be able to open the published document.")
        self.assertEqual(
            (row["document_key"], row["version_number"], row["title"], row["author_credit"],
             row["source"], row["content"], row["audience"]),
            (saved.document_key, saved.version_number, saved.draft.title, saved.draft.author_credit,
             saved.draft.source, saved.draft.content, saved.audience),
            "The text, credit, source, version and audience must belong to this exact publication.",
        )
        step = models.LibraryResourceTransition.objects.get(
            version_id=saved.version_id, command="publish_library_resource",
        )
        self.assertEqual(row["published_at"], step.occurred_at,
                         "The publication time must belong to this version's recorded step.")
        return row

    def _library(self, lo, credential, *expected):
        listing = reads.list_documents(organism_uuid=lo.organism_id, credential=credential)
        self.assertIsNotNone(listing, "The reader must be able to open this Library.")
        rows = listing["rows"]
        self.assertEqual(listing["total"], len(rows), "The total must count exactly the returned rows.")
        self.assertCountEqual(
            [(row["document_key"], row["version_number"]) for row in rows],
            [(saved.document_key, saved.version_number) for saved in expected],
            "Each readable document must appear once at its latest published version.",
        )
        for row in rows:
            self.assertNotIn("content", row, "A list row must not carry the text of the document.")
            self.assertNotIn("views", row, "A list row must not expose a private view count.")

    def test_member_read(self):
        """U5-READ-01. An ordinary member reads the exact publication without its Coordinator's count."""
        lo, owner = laws.ordinary_birth()
        member = laws.add_member(lo)
        saved = _publish(publishing._args(lo, owner))
        _set_views(saved, 23)
        row = self._read(saved, member.credential)
        self.assertNotIn("views", row, "An ordinary member must not see the organisation's count.")
        self.assertEqual(self._read(saved, owner.credential).get("views"), 23,
                         "The Organisation Coordinator must see the unchanged count.")
        self.assertEqual(models.LibraryDocumentViewCount.objects.get(document__document_key=saved.document_key).views,
                         23, "Looking up a document must never increment the count.")

    def test_neutral_answer(self):
        """U5-READ-02. Every refused address gives the same private GET and bodyless HEAD as a missing key."""
        lo, owner = laws.ordinary_birth()
        other, foreign = laws.ordinary_birth()
        outsider = support.register_test_learner(username="library-reader-" + uuid4().hex)
        saved = _publish(publishing._args(lo, owner))
        key = saved.document_key
        self._read(saved, owner.credential)
        cases = (
            ("missing", None, owner.credential, {}),
            ("guessed", uuid4(), owner.credential, {}),
            ("malformed", str(key), owner.credential, {}),
            ("non-member", key, outsider.credential, {}),
            ("visitor", key, AnonymousUser(), {}),
            ("no sign-in", key, None, {}),
            ("another membership", key, foreign.credential, {}),
            ("wrong Library", key, owner.credential, {"organism_uuid": other.organism_id}),
            ("absent version", key, owner.credential, {"version_number": saved.version_number + 1}),
            ("invalid version", key, owner.credential, {"version_number": True}),
            ("foreign version", key, foreign.credential, {"version_number": saved.version_number}),
        )
        factory = RequestFactory()
        baseline = {}
        for label, address, credential, extra in cases:
            for method in ("GET", "HEAD"):
                with self.subTest(reason=label, method=method):
                    request = factory.generic(method, f"/documents/{address}/")
                    with patch.object(reads._log, "warning") as warning:
                        result = reads.read_document(document_key=address, credential=credential, **extra)
                    self.assertIsNone(result, "A refused address must return no document details.")
                    self.assertTrue(warning.called, "The console must give a cause for the refusal.")
                    for call in warning.call_args_list:
                        message = call.args[0] % call.args[1:] if len(call.args) > 1 else call.args[0]
                        self.assertFalse(any(str(k) in message for k in (key, address) if k is not None),
                                         "The console warning must not reveal a document key.")
                        if getattr(credential, "is_authenticated", False):
                            reader = credential.intevia_identity
                            self.assertFalse(str(reader.pk) in message or str(reader.identity_id) in message,
                                             "The console warning must not reveal the reader's identity number.")
                    response = reads.unavailable_response(request)
                    packet = (response.status_code, response.serialize_headers(), response.content,
                              response.cookies.output())
                    if label == "missing":
                        baseline[method] = packet
                    self.assertEqual(packet, baseline[method], "The answer must be identical to a missing key.")
                    self.assertEqual(response.status_code, 404, "A refusal must use the neutral missing status.")
                    self.assertEqual(response.get("Cache-Control"), "private, no-store",
                                     "A shared cache must never store this answer.")
        self.assertTrue(baseline["GET"][2], "A visitor must receive the neutral explanation.")
        self.assertEqual(baseline["HEAD"][2], b"", "A HEAD answer must have no body.")
        self.assertEqual(baseline["HEAD"][1], baseline["GET"][1], "HEAD and GET must send the same headers.")
        for credential in (None, outsider.credential, foreign.credential):
            self.assertIsNone(reads.list_documents(organism_uuid=lo.organism_id, credential=credential),
                              "An outsider must not learn even the number of documents.")

    def test_public_root(self):
        """U5-READ-03. A signed-out visitor can read the root exception but no ordinary publication."""
        root = root_genesis.execute(root_genesis_support.command())
        actor = root.founder_identity
        root_publication.declare(credential=actor.credential, organism_uuid=root.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        args = publishing._args(root, actor)
        public = _publish(args)
        draft = publishing._add(args)
        lo, owner = laws.ordinary_birth()
        private = _publish(publishing._args(lo, owner))
        for visitor in (None, AnonymousUser(), owner.credential):
            row = self._read(public, visitor)
            self.assertNotIn("views", row, "Public reading must not disclose the root's count.")
            self._library(root, visitor, public)
            self.assertIsNone(reads.read_document(document_key=draft.document_key, credential=visitor),
                              "Even a public Library must keep an unpublished draft private.")
        self.assertIsNone(reads.read_document(document_key=private.document_key),
                          "The root exception must not open an ordinary organisation's document.")
        self.assertIsNone(reads.list_documents(organism_uuid=lo.organism_id),
                          "The root exception must not open an ordinary Library.")

    def test_correction_history(self):
        """U5-READ-04. Drafting keeps the last publication visible and publishing preserves its old address."""
        lo, owner = laws.ordinary_birth()
        reader = laws.add_member(lo).credential
        args = publishing._args(lo, owner)
        first = _publish(args)
        second = publishing._add(args, first)
        self.assertNotEqual(second.draft.content, first.draft.content, "The correction must change the text.")
        self.assertEqual(models.LibraryDocument.objects.get(document_key=first.document_key).resource.current_version_id,
                         second.version_id, "The resource pointer must now point at the unpublished correction.")
        self._read(first, reader)
        self._library(lo, reader, first)
        self.assertIsNone(reads.read_document(document_key=first.document_key, credential=reader,
                                              version_number=second.version_number),
                          "Knowing a draft's version number must not make it readable.")
        publishing._confirm(args, second, uuid4())
        self._read(second, reader)
        self._read(first, reader, first.version_number)
        self._read(second, reader, second.version_number)
        self._library(lo, reader, second)

    def test_complete_publication(self):
        """U5-READ-05. The writer's completeness decision controls list, latest and exact reads."""
        lo, owner = laws.ordinary_birth()
        args = publishing._args(lo, owner)
        reader = owner.credential
        draft = publishing._add(args)
        self._library(lo, reader)
        self.assertIsNone(reads.read_document(document_key=draft.document_key, credential=reader),
                          "A saved draft with no publication must be unavailable even to its author as a reader.")
        first = _publish(args)
        second = _publish(args, first)
        self._read(second, reader)
        self._library(lo, reader, second)
        decisions = []

        def incomplete(execute, sql, params, many, context):
            check = "public.lib_document_publication_complete(t)"
            if check in sql:
                decisions.append(True)
                sql = sql.replace(check, f"({check} AND t.version_id <> {int(second.version_id)})")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(incomplete):
            self._read(first, reader)
            self._library(lo, reader, first)
            self.assertIsNone(reads.read_document(document_key=second.document_key, credential=reader,
                                                  version_number=second.version_number),
                              "An incomplete publication must not be returned by its exact address.")
        self.assertEqual(len(decisions), 3, "All three reads must consult the shared publication decision.")
        self._read(second, reader, second.version_number)

    def test_list_snapshot(self):
        """U5-READ-06. One document query supplies the admitted rows and their exact total."""
        lo, owner = laws.ordinary_birth()
        reader = laws.add_member(lo).credential
        args = publishing._args(lo, owner)
        first = _publish(args)
        latest = _publish(args, first)
        another = _publish(args)
        draft = publishing._add(args)
        foreign = _publish(publishing._args(*laws.ordinary_birth()))
        statements = []

        def observe(execute, sql, params, many, context):
            if "core_librarydocument" in sql.lower() or "core_libdocumentpublicationfact" in sql.lower():
                statements.append(True)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            self._library(lo, reader, latest, another)
        self.assertEqual(len(statements), 1, "The list and its total must share one document query.")
        for saved in (latest, another):
            self._read(saved, reader)
        for hidden in (draft, foreign):
            self.assertIsNone(reads.read_document(document_key=hidden.document_key, credential=reader),
                              "A private or unpublished row excluded from this list must also refuse this reader.")

    def test_circle_visibility(self):
        """U5-READ-07. A probationary member sees the organisation but no Circle without a reachable category."""
        lo, owner = laws.ordinary_birth()
        circle, _ = discussion_support.independent_circle(lo, owner)
        home = models.Circle.objects.get(circle_uuid=circle.circle_uuid)
        member = laws.add_member(lo)
        args = publishing._args(lo, owner)
        general = _publish(args)
        local = _publish(args, circle_id=home.pk)
        self._library(lo, member.credential, general, local)
        self._read(local, member.credential)
        from tests.test_office_record_services import fixture_membership_state

        fixture_membership_state(lo, owner, member, "PROBATIONARY")
        self._read(general, member.credential)
        self._library(lo, member.credential, general)
        for number in (None, local.version_number):
            self.assertIsNone(reads.read_document(document_key=local.document_key, credential=member.credential,
                                                  version_number=number),
                              "The Circle's text must stay private at both addresses.")

    def test_circle_count(self):
        """U5-READ-08. A Circle count belongs to participants even when another reader coordinates the organisation."""
        lo, owner = laws.ordinary_birth()
        circle, leader = discussion_support.independent_circle(lo, owner)
        home = models.Circle.objects.get(circle_uuid=circle.circle_uuid)
        local = _publish(publishing._args(lo, owner), circle_id=home.pk)
        _set_views(local, 37)
        self.assertEqual(self._read(local, leader.credential).get("views"), 37,
                         "A participant in the owning Circle must see the count.")
        self.assertNotIn("views", self._read(local, owner.credential),
                         "An organisation office alone cannot reveal an independent Circle's count.")
        self.assertNotIn("views", self._read(local, laws.add_member(lo).credential),
                         "Reading a Circle document does not confer a place in the Circle.")


@override_settings(ROOT_URLCONF="tests.test_text_display")
class DocumentLinkChoiceTests(TransactionTestCase):
    def _named(self, args, title, prior=None, publish=True):
        draft = replace(publishing._draft(), title=title, content=title + " body")
        previous = dict(document_key=prior.document_key, version_id=prior.version_id) if prior else {}
        saved = docs.document(**args, action="add", draft=draft, **previous)
        if publish:
            publishing._confirm(args, saved, uuid4())
            saved = _share_root(args, saved)
        return saved

    def test_link_choice_audience(self):
        """U5-READ-09. Public choices use anonymous root admission and never expose the writer's private titles."""
        root = root_genesis.execute(root_genesis_support.command())
        founder = root.founder_identity
        root_publication.declare(credential=founder.credential, organism_uuid=root.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        public = self._named(publishing._args(root, founder), "Public guide")
        lo, owner = laws.ordinary_birth()
        private = self._named(publishing._args(lo, owner), "Private minutes")
        context = dict(credential=owner.credential, organism_uuid=lo.organism_id)
        members = reads.document_link_choices(**context, public=False, glossary_available=True)
        self.assertIsNotNone(members, "The writer must be able to choose a readable document.")
        self.assertCountEqual([r["title"] for r in members["rows"]], [private.draft.title, public.draft.title],
                              "Members need their own Library and the public root Library.")
        self.assertEqual(members["glossary"], {"title": "Glossary", "address": "/glossary/"},
                         "An available Glossary must be offered by its named address.")
        for host, writer in ((lo, owner), (root, founder)):
            with self.subTest(root=host.platform_root), patch.object(
                    reads, "list_documents", wraps=reads.list_documents) as listing:
                page = reads.document_link_choices(credential=writer.credential, organism_uuid=host.organism_id,
                                                   public=True)
                self.assertIsNotNone(page, "A signed-in writer must be able to choose a public document.")
                self.assertEqual(listing.call_count, 1, "A public destination needs just the root list.")
                self.assertEqual(listing.call_args.kwargs, {"organism_uuid": root.organism_id, "credential": None},
                                 "Even the Founder Steward must see the visitor's admitted list.")
                self.assertEqual(page["total"], 1, "Private publications must not enter the public total.")
                self.assertEqual([r["title"] for r in page["rows"]], [public.draft.title],
                                 "A public destination must offer the public title alone.")
                self.assertEqual(page["rows"][0]["organisation"], "INTEVIA",
                                 "The public choice needs the root organisation name.")
                self.assertIsNone(page["glossary"], "The Glossary must require an explicit grant.")
        hidden = reads.document_link_choices(**context, public=True, search="Private minutes")
        missing = reads.document_link_choices(**context, public=True, search="Absent title")
        self.assertEqual(hidden, missing, "Searching for a private title must look like searching for a missing one.")
        self.assertEqual(hidden["total"], 0, "A matching private title must never enter the public results.")
        self.assertIsNone(reads.document_link_choices(credential=AnonymousUser(), organism_uuid=root.organism_id,
                                                     public=True), "The picker requires a signed-in writer.")

    def test_link_choice_standing(self):
        """U5-READ-10. A former member cannot search for links for either member or public text."""
        from src.intevia.services import organism_membership_service as memberships
        from tests import cq_authority_support, test_c1b_departure

        lo, owner = laws.ordinary_birth()
        reader = laws.add_member(lo)
        self._named(publishing._args(lo, owner), "Standing report")
        context = dict(credential=reader.credential, search="Standing report")
        before = reads.document_link_choices(organism_uuid=lo.organism_id, public=False, **context)
        self.assertIsNotNone(before, "The reader must initially have standing.")
        self.assertEqual(before["total"], 1, "The reader must initially find the publication.")
        self.assertIsNotNone(reads.document_link_choices(organism_uuid=lo.organism_id, public=True, **context),
                             "A current member must be able to search for links for public text.")
        member = models.OrganismMembership.objects.get(living_organism=lo, identity=reader)
        service = memberships.OrganismMembershipService(authority=cq_authority_support.authority(),
                                                        clock=support.database_now)
        service.leave_organism(test_c1b_departure.DepartureTests().command(member))
        for public in (False, True):
            for home in (lo.organism_id, uuid4()):
                with self.subTest(public=public, home=home):
                    page = reads.document_link_choices(organism_uuid=home, public=public, **context)
                    self.assertIsNone(page, "Former standing and a missing Library must reveal no choices or totals.")

    def test_link_choice_page(self):
        """U5-READ-11. Title filtering precedes paging and All spans exactly the admitted matches."""
        lo, owner = laws.ordinary_birth()
        args = publishing._args(lo, owner)
        matches = [self._named(args, f"Chapter {number}") for number in range(11)]
        self._named(args, "Appendix")
        context = dict(credential=owner.credential, organism_uuid=lo.organism_id,
                       public=False, search="  cHaPtEr  ")
        first = reads.document_link_choices(**context, query={"unrelated": "unrelated"})
        second = reads.document_link_choices(**context, query={"page": "2"})
        whole = reads.document_link_choices(**context, query={"size": "all"})
        self.assertEqual((first["total"], first["pages"], len(first["rows"]), second["start"]), (11, 2, 10, 10),
                         "Only matching titles belong in the total and the second page must follow ten matches.")
        self.assertEqual(first["retained"], [], "The pager must not echo unrelated form values.")
        self.assertEqual((whole["size"], whole["sizes"]), ("all", [10, "all"]),
                         "The existing page controls must offer All when eleven titles match.")
        self.assertEqual(first["rows"] + second["rows"], whole["rows"],
                         "Both pages together must preserve the order of the full result.")
        self.assertCountEqual([row["title"] for row in whole["rows"]], [saved.draft.title for saved in matches],
                              "Every matching document must appear once and the appendix must be absent.")

    def test_link_choice_read_only(self):
        """U5-READ-12. Choices use the latest complete publication without writing or counting a view."""
        lo, owner = laws.ordinary_birth()
        args = publishing._args(lo, owner)
        first = self._named(args, "Earlier report")
        latest = self._named(args, "Current report", first)
        self._named(args, "Pending correction", latest, publish=False)
        self._named(args, "Draft report", publish=False)
        self._named(publishing._args(*laws.ordinary_birth()), "Foreign report")
        _set_views(latest, 19)
        name = models.LOFoundingContentVersion.objects.get(living_organism=lo, version=1).name
        published = models.LibraryResourceTransition.objects.get(version_id=latest.version_id,
                                                                 command="publish_library_resource")
        expected = dict(title=latest.draft.title, organisation=name, author_credit=latest.draft.author_credit,
                        published_at=published.occurred_at, address=f"/documents/{latest.document_key}/")
        statements = []

        def observe(execute, sql, params, many, context):
            statements.append(str(sql).upper())
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe), patch.object(reads, "reverse", wraps=reads.reverse) as reverse:
            page = reads.document_link_choices(credential=owner.credential, organism_uuid=lo.organism_id, public=False)
        self.assertIsNotNone(page, "The last complete publication must remain available during a correction.")
        self.assertEqual((page["total"], page["rows"]), (1, (expected,)),
                         "Keep the latest published credit, date and permanent address with no private extras.")
        self.assertEqual(reverse.call_count, 1, "Reverse just the visible document address.")
        self.assertEqual(reverse.call_args.args, ("library_document",), "Use the named latest-document route.")
        self.assertTrue(any("LIB_DOCUMENT_PUBLICATION_COMPLETE" in sql for sql in statements),
                        "The picker must consult the existing publication rule.")
        for sql in statements:
            self.assertIn(sql.split()[0], ("SELECT", "SAVEPOINT", "RELEASE"),
                          "The picker may read and hold locks but must not issue writes.")
            self.assertNotIn("LIBRARYDOCUMENTVIEWCOUNT", sql, "Choosing a link must never consult the view count.")
        self.assertEqual(models.LibraryDocumentViewCount.objects.get(document__document_key=latest.document_key).views,
                         19, "The earlier view total must remain unchanged.")
        context = dict(credential=owner.credential, organism_uuid=lo.organism_id, public=False)
        missing = reads.document_link_choices(**context, search="Absent report")
        self.assertEqual(missing["total"], 0, "An absent title must have no matches.")
        for title in ("Earlier report", "Pending correction", "Draft report", "Foreign report"):
            with self.subTest(title=title):
                self.assertEqual(reads.document_link_choices(**context, search=title), missing,
                                 "Old, unpublished and foreign titles must look like an absent title.")

    def test_root_writer_identity(self):
        """U5-READ-13. An active account without an INTEVIA identity cannot use the root picker."""
        root = root_genesis.execute(root_genesis_support.command())
        context = dict(organism_uuid=root.organism_id, public=True)
        self.assertIsNotNone(reads.document_link_choices(credential=root.founder_identity.credential, **context),
                             "The founder must be able to open the root picker.")
        unbound = User.objects.create_user(username="picker-" + uuid4().hex)
        self.assertIsNone(reads.document_link_choices(credential=unbound, **context),
                          "An account without an identity must receive no page or total.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class LibraryHomeTests(TransactionTestCase):
    def test_member_pages_the_published_list(self):
        """U5-HOME-01. A member can page through the latest publications in their Library in newest-first order."""
        lo, coordinator = laws.ordinary_birth()
        circle, member = discussion_support.independent_circle(
            lo, coordinator, name="Volunteer Coordination Circle", short_label="Volunteers",
        )
        circle_pk = models.Circle.objects.get(circle_uuid=circle.circle_uuid).pk
        url = reverse("organisation_library", args=[lo.organism_id])
        args = publishing._args(lo, coordinator)
        empty = signed_in(coordinator).get(url)
        self.assertContains(empty, "There are no published documents here yet.")
        self.assertContains(empty, " for its members.")
        self.assertNotContains(empty, "Anyone can read them.")
        add_url = reverse("library_document_add", args=[lo.organism_id])
        self.assertContains(empty, f'href="{add_url}"')
        self.assertEqual(resolve(add_url).url_name, "library_document_add")
        self.assertContains(empty, "Add a document")
        self.assertContains(empty, reverse("organisation_laws", args=[lo.organism_id]))

        saved = []
        for index in range(11):
            draft = replace(publishing._draft(), title=f"Notes {index}", owning_circle_id=circle_pk if index == 10 else None)
            version = docs.document(**args, action="add", draft=draft)
            publishing._confirm(args, version, uuid4())
            saved.append(version)
        unseen = publishing._add(args)
        client = signed_in(member)
        first = client.get(url)
        self.assertContains(first, "Showing documents 1 to 10 of 11, newest first")
        self.assertNotContains(first, "Add a document")
        self.assertNotContains(first, str(unseen.document_key))
        page = Markup(first.content.decode())
        listing, = page.select("ul", classes=("circle-list",))
        links = page.select("a", within=listing)
        self.assertEqual([node["attrs"]["href"] for node in links],
                         ["/" + docs.document_address(row.document_key) for row in saved[:0:-1]],
                         "Ten title links must address the newest ten publications by permanent key.")
        self.assertEqual([node["text"] for node in page.select("strong", within=links[0])], ["Notes 10"])
        stamp = models.LibraryResourceTransition.objects.get(
            version_id=saved[-1].version_id, command="publish_library_resource",
        ).occurred_at
        self.assertEqual([node["text"] for node in page.select("small", within=links[0])],
                         [f"By {coordinator.display_name} · Published {stamp.day} {stamp:%b %Y} · Volunteers"])
        self.assertNotIn("Volunteers", links[1]["text"], "An organisation document must have no Circle suffix.")
        self.assertEqual(len(page.select("select", name="size")), 1, "A paged list must offer its size control.")
        older, = page.select("a", **{"aria-label": "Older documents"})
        second = client.get(url + older["attrs"]["href"].split("#")[0])
        self.assertContains(second, "Showing documents 11 to 11 of 11, newest first")
        self.assertContains(second, "/" + docs.document_address(saved[0].document_key))
        self.assertNotContains(second, "/" + docs.document_address(saved[-1].document_key))
        self.assertContains(client.get(url, {"size": "all"}), "Showing documents 1 to 11 of 11, newest first")

    def test_private_home_refusal(self):
        """U5-HOME-02. An unavailable Library reveals the same private response as an unknown organisation."""
        lo, _ = laws.ordinary_birth()
        member_elsewhere = laws.ordinary_birth()[1]
        for client in (self.client, signed_in(member_elsewhere)):
            absent = client.get(reverse("organisation_library", args=[uuid4()]))
            refused = client.get(reverse("organisation_library", args=[lo.organism_id]))
            self.assertEqual((refused.status_code, refused.content), (404, absent.content))
            self.assertEqual(absent.status_code, 404)
            self.assertIn("no-store", refused["Cache-Control"])
            self.assertIn("private", refused["Cache-Control"])
            self.assertEqual(client.head(reverse("organisation_library", args=[lo.organism_id])).content, b"")

    def test_public_root_home(self):
        """U5-HOME-03. A visitor can list root publications while the add action belongs to the Founder Steward."""
        root = root_genesis.execute(root_genesis_support.command())
        founder = root.founder_identity
        root_publication.declare(credential=founder.credential, organism_uuid=root.organism_id,
                                 request_uuid=uuid4(), accept_declaration=True,
                                 access_posture="PRIVATE_DECLARING_ACTOR")
        saved = _publish(publishing._args(root, founder))
        url = reverse("organisation_library", args=[root.organism_id])
        visitor = self.client.get(url)
        self.assertContains(visitor, "Documents INTEVIA has made public. Anyone can read them.")
        self.assertContains(visitor, "/" + docs.document_address(saved.document_key))
        page = Markup(visitor.content.decode())
        self.assertEqual(len(page.select("a", classes=("domain-item",), href=url, **{"aria-current": "page"})), 1,
                         "The public root home must keep its Library tab pointed at the page being read.")
        self.assertNotContains(visitor, "Add a document")
        self.assertNotContains(visitor, reverse("organisation_laws", args=[root.organism_id]))
        self.assertContains(signed_in(founder).get(url), "Add a document")
        reader = self.client.get(reverse("library_document", args=[saved.document_key]))
        self.assertContains(reader, '<span class="audience-label">Public</span>', html=True)
        self.assertNotContains(reader, "Views ·")
        self.assertEqual(models.LibraryDocumentViewCount.objects.get(document__document_key=saved.document_key).views, 1,
                         "The public open counts once without exposing the count to a visitor.")


@override_settings(ALLOWED_HOSTS=["testserver"])
class DocumentPageTests(TransactionTestCase):
    def test_published_reader_and_count(self):
        """U5-PAGE-01. Exact and latest reads show their released text and count completed opens across versions."""
        lo, author = laws.ordinary_birth()
        args = publishing._args(lo, author)
        draft = replace(publishing._draft(), content="**Read this**")
        first = docs.document(**args, action="add", draft=draft)
        publishing._confirm(args, first, uuid4())
        second = _publish(args, first)
        current = reverse("library_document", args=[first.document_key])
        exact = reverse("library_document_version", args=[first.document_key, 1])
        counter = models.LibraryDocumentViewCount.objects.filter(document__document_key=first.document_key)
        coordinator = signed_in(author)
        for method, path, headers in ((coordinator.head, exact, {}), (coordinator.get, current, {"HTTP_PURPOSE": "prefetch"}),
                                      (coordinator.get, exact, {"HTTP_SEC_PURPOSE": "prefetch;prerender"})):
            self.assertEqual(method(path, **headers).status_code, 200)
        self.assertFalse(counter.exists(), "HEAD and either prefetch header must leave the counter absent.")

        response = coordinator.get(exact)
        self.assertContains(response, "<strong>Read this</strong>", html=True)
        self.assertNotContains(response, "Correction.")
        self.assertContains(response, "Views · 0")
        page = Markup(response.content.decode())
        details, = page.select("details", classes=("field-guidance",))
        self.assertNotIn("open", details["attrs"], "The reading page starts with facts closed.")
        self.assertEqual([n["text"] for n in page.select("dt", within=details)],
                         ["By", "Who looks after it", "Published", "Version", "Who can read"])
        self.assertEqual([n["text"] for n in page.select("span", within=details)],
                         ["Show details", "Hide details", "Members only"])
        card, = page.select("div", classes=("card", "field"))
        self.assertLess(page.nodes.index(card), page.nodes.index(details), "Read the document before its details.")
        back, = page.select("a", classes=("button", "secondary"), href=reverse("organisation_library", args=[lo.organism_id]))
        self.assertEqual(back["text"], "Back to Library")
        self.assertEqual(counter.get().views, 1)
        member = signed_in(laws.add_member(lo))
        latest = member.get(current)
        self.assertContains(latest, "Correction.")
        self.assertNotContains(latest, "Views ·")
        self.assertEqual(counter.get().views, 2, "Both versions must share one document total.")

        def unavailable_counter(execute, sql, params, many, context):
            if sql.lstrip().startswith("INSERT INTO public.core_librarydocumentviewcount"):
                raise DatabaseError("Counter unavailable")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(unavailable_counter):
            self.assertContains(member.get(current), second.draft.title)
        self.assertEqual(counter.get().views, 2, "A failed count must leave the text readable and the total intact.")
        with patch("core.library_pages.render", side_effect=RuntimeError("Rendering interrupted")):
            with self.assertRaises(RuntimeError):
                member.get(exact)
        self.assertEqual(counter.get().views, 2, "An interrupted render must not count as a completed view.")

    def test_neutral_document_page(self):
        """U5-PAGE-02. Malformed, missing, private and unpublished addresses return one private refusal page."""
        lo, author = laws.ordinary_birth()
        saved = _publish(publishing._args(lo, author))
        draft = publishing._add(publishing._args(lo, author))
        baseline = self.client.get(reverse("library_document", args=[uuid4()]))
        for path in (reverse("library_document", args=[saved.document_key]),
                     reverse("library_document", args=[draft.document_key]),
                     reverse("library_document_version", args=[saved.document_key, 200]),
                     "/documents/wrong/", f"/documents/{saved.document_key}/v/bad/"):
            with self.subTest(path=path):
                failed = self.client.get(path)
                self.assertEqual((failed.status_code, failed.content), (404, baseline.content))
                self.assertIn("private", failed["Cache-Control"])
                self.assertIn("no-store", failed["Cache-Control"])
                head = self.client.head(path)
                self.assertEqual((head.status_code, head.content, head["Content-Length"]),
                                 (404, b"", str(len(baseline.content))))
        self.assertFalse(models.LibraryDocumentViewCount.objects.filter(document__document_key=saved.document_key).exists())
        page = Markup(baseline.content.decode())
        notice, = page.select("aside", role="alert", classes=("notice", "refusal"))
        self.assertEqual([node["text"] for node in page.select("p", within=notice)], [
            "This document is unavailable.", "This address cannot show a document you can read.",
            "No document was opened.", "Check the link with the person who shared it."])
        self.assertEqual([n["text"] for n in page.select("a", classes=("button", "secondary"),
                                                       href=reverse("library_entry"))], ["Back to Library"])
        root = root_genesis.execute(root_genesis_support.command())
        back, = page.select("a", classes=("button", "secondary"))
        self.assertRedirects(self.client.get(back["attrs"]["href"]), reverse("organisation_library", args=[root.organism_id]),
                             fetch_redirect_response=False)
        own = signed_in(author)
        missing = reverse("library_document", args=[draft.document_key])
        self.assertEqual(own.get(missing).status_code, 404)
        self.assertRedirects(own.get(reverse("library_entry")), reverse("organisation_library", args=[lo.organism_id]),
                             fetch_redirect_response=False)
        with patch.object(laws.support, "register_test_learner", return_value=author):
            laws.ordinary_birth()
        two = Markup(own.get(missing).content.decode())
        back, = two.select("a", classes=("button", "secondary"))
        chooser = own.get(back["attrs"]["href"])
        self.assertEqual(chooser.status_code, 200, "A member of several organisations chooses a Library (capture X).")
        page = Markup(chooser.content.decode())
        self.assertEqual([n["text"] for n in page.select("h1")], ["Choose a Library"])
        self.assertIn(f'<a class="domain-item" href="{reverse("library_entry")}" aria-current="page">',
                      chooser.content.decode(), "The chooser keeps the bottom bar, with Library current.")
        libraries = {n["attrs"]["href"] for n in page.select("a", classes=("org-chip",))}
        self.assertEqual(len(libraries), 2, "Offer one Library per organisation.")
        self.assertIn(reverse("organisation_library", args=[lo.organism_id]), libraries,
                      "Each choice opens that organisation's Library, not its home.")
        self.assertTrue(all(href.endswith("/library/") for href in libraries), "Every choice opens a Library.")

    def test_owning_circle_link_and_count(self):
        """U5-PAGE-03. The Circle link names the owning Circle and only its current participants see Views."""
        lo, author = laws.ordinary_birth()
        circle, leader = discussion_support.independent_circle(lo, author, name="Volunteer Circle", short_label="Volunteers")
        saved = _publish(publishing._args(lo, author), circle_id=circle.pk)
        url = reverse("library_document", args=[saved.document_key])
        circle_url = reverse("circle_page", args=[lo.organism_id, circle.circle_uuid])
        response = signed_in(leader).get(url)
        self.assertContains(response, f'<a href="{circle_url}">Volunteers</a>', html=True)
        self.assertContains(response, "Views · 0")
        self.assertNotContains(signed_in(author).get(url), "Views ·")

    @override_settings(ALLOWED_HOSTS=["*"], LIBRARY_SITE_ORIGINS=("https://canonical.test:8443",))
    def test_shared_work_publication_details(self):
        """U5-PAGE-06. Shared work names the publisher as INTEVIA knows them today and classifies links by configured site addresses."""
        lo, publisher = laws.ordinary_birth()
        args = publishing._args(lo, publisher)
        draft = replace(publishing._shared_draft(), content=(
            "[Terms](https://canonical.test:8443/glossary/) and [Report](https://outside.test/report)"))
        saved = docs.document(**args, action="add", draft=draft)
        identity = models.Identity.objects.filter(pk=publisher.pk)
        identity.update(display_name="Name at publication")
        publishing._confirm(args, saved, uuid4())
        identity.update(display_name="Later name")
        # The page reads the person's own name row, never a name copied when the document was published.
        with connection.cursor() as cursor:
            cursor.execute("SELECT display_name FROM public.core_identityresolution WHERE identity_id=%s", [publisher.pk])
            (shown,), = cursor.fetchall()
        self.assertNotIn(shown, ("Name at publication", "Later name"))
        address = reverse("library_document", args=[saved.document_key])
        self.assertEqual(self.client.get(address).status_code, 404, "Organisation documents stay members only.")
        client = signed_in(publisher)
        for host in ("canonical.test:8443", "outside.test"):
            with self.subTest(host=host), patch.object(docs, "SHARING_DECLARATION", "Later wording"):
                response = client.get(address, secure=True, HTTP_HOST=host)
                self.assertEqual(response.status_code, 200)
                page = Markup(response.content.decode())
                facts, = page.select("dl", classes=("record-facts",))
                self.assertEqual([n["text"] for n in page.select("dt", within=facts)][:3],
                                 ["By", "Source", "Added by"])
                self.assertEqual([n["text"] for n in page.select("dd", within=facts)][:3],
                                 [draft.author_credit, draft.source, shown])
                body, = page.select("div", classes=("document-text",))
                internal, = page.select("a", href=reverse("glossary"), within=body)
                self.assertEqual(internal["text"], "Terms")
                external, = page.select("a", href="https://outside.test/report", within=body)
                self.assertEqual(external["attrs"].get("target"), "_blank",
                                 "An incoming Host must not change the classification of a website.")


class DocumentLayoutTests(SimpleTestCase):
    def test_library_phone_action_cascade(self):
        """U5-PAGE-04. ON puts the phone action stack at the start edge without changing its house padding."""
        from tests.test_uc1_render import declarations
        from tests.test_uc2_vote_ring import layers

        css = Path(finders.find("core/f0.css")).read_text(encoding="utf-8")
        selector = "main>.button-row.library-actions:has(>.button)"
        at = css.index(selector)
        self.assertFalse(layers(css, at), "The phone override must compete in the unlayered house cascade.")
        self.assertRegex(css[:at], r"@media\s*\(max-width:40rem\)\{\s*$")
        rule = declarations(css, selector)
        self.assertEqual((rule.get("flex-direction"), rule.get("align-items")), ("column", "flex-start"))
        house = declarations(css, ":is(main,.record-section)>:is(.link-row,.discussion-actions,.button-row):has(>.button)")
        self.assertEqual(house.get("padding-block"), "22px")


    def test_source_credit_follows_source_admission(self):
        """U5-PAGE-05. A versioned source credit gains an address precisely when its destination is admitted."""
        from datetime import datetime, timezone
        from core import library_pages

        key, org, source = uuid4(), uuid4(), uuid4()
        url = reverse("library_document", args=[key])
        link = reverse("library_document_version", args=[source, 2])
        request = RequestFactory().get(url, HTTP_PURPOSE="prefetch")
        request.user = User(username="library-fixture")
        request.resolver_match = resolve(url)
        row = dict(content="Fixture words", grammar="simple Markdown 1", audience="Members only", member=True,
                   document_key=key, organisation_uuid=org, organisation_name="Fixture Trust", title="Fixture title", version_number=1,
                   author_credit="Jo Henley", published_at=datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc), shared_work=True, added_by="Mira Alder",
                   source="The Small Charities Handbook, 2024", source_key=source, source_number=2, editions=[])
        for admitted in (set(), {(source, 2)}):
            with self.subTest(admitted=bool(admitted)), patch.object(reads, "read_document", return_value=row.copy()), \
                    patch.object(library_pages.documents, "next_version", return_value=None), \
                    patch.object(library_pages.documents, "keeping", return_value=None), \
                    patch.object(library_pages, "_discussion", return_value=None), \
                    patch.object(reads, "admitted_document_links", return_value=admitted) as check:
                page = Markup(library_pages.document(request, key).content.decode())
                check.assert_called_once_with([(source, 2)], credential=request.user)
                facts, = page.select("dl", classes=("record-facts",))
                self.assertIn(row["source"], facts["text"], "Either result must keep the typed source credit.")
                self.assertEqual(bool(page.select("a", within=facts, href=link)), bool(admitted),
                                 "A withheld source must remain a plain credit, without a destination.")
