"""Witness exact Library document publication, publisher declarations and permanent homes."""

from base64 import b64encode
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from unittest.mock import patch
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.test import Client, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import models
from src.intevia.services import library_documents as docs
from src.intevia.services import library_document_reads as reads
from src.intevia.services import library_policy, person_names, root_continuity, root_genesis, root_publication
from src.intevia.services.contribution_authority import ContributionAuthority
from src.intevia.services.library_service import LibraryService
from tests.test_f0_ui import Markup
from tests.test_uc1_office_page import signed_in
from tests import root_genesis_support, test_law_acts as laws, test_law_records as records


def _sql(statement, params=()):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall() if cursor.description else []


def _now():
    return _sql("SELECT public.intevia_clock_statement()")[0][0]


def _args(lo, actor):
    return dict(credential=actor.credential, organism_uuid=lo.organism_id, root=lo.platform_root)


def _draft():
    return docs.Draft("Meeting notes", "The author", "Original notes",
                      "\ufeff  First line.\r\nSecond line.  \n", docs.AUTHOR_DECLARATION)


def _shared_draft(*, root=False):
    return replace(_draft(), author_credit="Jo Henley", source="The handbook, 2024",
                   declaration_kind="SHARED", declaration=docs.sharing_declaration(root))


def _add(args, prior=None):
    changes = {}
    draft = _draft()
    if prior:
        changes = dict(document_key=prior.document_key, version_id=prior.version_id)
        draft = replace(prior.draft, content=prior.draft.content + "Correction.\n")
    return docs.document(**args, action="add", draft=draft, **changes)


def _confirm(args, preview, operation):
    return docs.document(**args, action="publish", preview=preview, operation_uuid=operation, accept=True)


def _generic(actor):
    role, _ = models.Role.objects.get_or_create(name="Library publication control")
    models.ProfileRole.objects.get_or_create(identity=actor, role=role)
    return LibraryService(authority=ContributionAuthority(records.LibraryFixtureCapability()))


def _bare(service, actor):
    return service.create_resource(identity=actor.credential, resource_id="bare-" + uuid4().hex,
                                   content="A generic resource.", evidence_reference="control:" + uuid4().hex)


def _step(preview, actor, instant, *, supplied=False, **changes):
    base = models.LibraryResourceVersion.objects.get(pk=preview.version_id)
    models.LibraryResource.objects.filter(pk=base.resource_id).update(state="published")
    fields = dict(resource_id=base.resource_id, version_id=base.pk, actor_id=actor.pk,
                  occurred_at=instant, authority_reference=_sql(
                      "SELECT 'lib-document:' || (%s::jsonb)::text", [preview.authority])[0][0])
    fields.update(changes)
    stamp_column = ", lib_document_publication_xid" if supplied else ""
    stamp_value = ", pg_current_xact_id()" if supplied else ""
    return _sql(f"""
        INSERT INTO public.core_libraryresourcetransition
          (resource_id,version_id,actor_id,occurred_at,authority_reference,
           command,from_state,to_state,lineage_reference{stamp_column})
        VALUES (%s,%s,%s,%s,%s,'publish_library_resource','draft','published',%s{stamp_value})
        RETURNING id
    """, [fields[k] for k in ("resource_id", "version_id", "actor_id", "occurred_at",
                               "authority_reference")] + ["library-transition:" + uuid4().hex])[0][0]


def _fact(lo, actor, preview, instant, operation, step=None, *, digest=None, declaration=None):
    _sql("""
        INSERT INTO public.core_libdocumentpublicationfact
          (fact_uuid,operation_uuid,kind,version_id,organisation_id,actor_id,actor_epoch,digest,
           authority_source,root_declaration_id,transition_id,self_accepted,independent_review,received_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,true,false,%s)
    """, [uuid4(), operation, "PUBLICATION" if step else "ACCEPTANCE", preview.version_id, lo.pk,
          actor.pk, actor.access_epoch, digest or preview.digest, preview.authority,
          declaration, step, instant])


def _raw_successor(home, actor, prior, number, *, credit="Writer", source="Original", plain_digest=False,
                   offered_key=None):
    key = _sql("""
        INSERT INTO public.core_libraryresourceversion
          (resource_id,version_number,predecessor_id,created_by_id,content,created_at)
        VALUES (%s,%s,%s,%s,%s,public.intevia_clock_statement()) RETURNING id
    """, [home.pk, number, prior, actor.pk, "Correction"])[0][0]
    models.LibraryResource.objects.filter(pk=home.pk).update(current_version_id=key, state="draft")
    # The database makes the key and the digest. A caller who offers either must be refused.
    detail = models.LibraryDocumentVersion(version_id=key, document=home, title="Correction",
                                           author_credit=credit, source=source, digest_key=offered_key)
    if plain_digest:
        detail.digest = detail.compute_digest()
    models.LibraryDocumentVersion.objects.bulk_create([detail])
    return models.LibraryDocumentVersion.objects.get(pk=key)


def _plain_parts(version_id):
    """Return the bytes a version's digest covers after its key, read from the stored rows."""
    detail = models.LibraryDocumentVersion.objects.get(pk=version_id)
    detail.digest_key = None
    version, home = detail.version, detail.document
    parts = ("library-document-v1", str(home.pk), str(home.organisation_id),
             "" if home.owning_circle_id is None else str(home.owning_circle_id),
             str(version.pk), str(version.version_number), str(version.created_by_id),
             detail.title, detail.author_credit, detail.source,
             "" if detail.source_version_id is None else str(detail.source_version_id),
             detail.grammar, version.content)
    return "\0".join(parts).encode("utf-8")


class DocumentPublicationTests(TransactionTestCase):
    @contextmanager
    def _reject(self, cause, state="23514"):
        try:
            with transaction.atomic():
                yield
        except DatabaseError as error:
            diag = error.__cause__.diag
            self.assertEqual(diag.sqlstate, state, "The write must fail for the expected database rule.")
            if state == "23505":
                self.assertIn(cause, diag.constraint_name, "The permanent key itself must be unique.")
            else:
                self.assertEqual(diag.message_primary, cause, "An unrelated refusal cannot prove this rule.")
        else:
            self.fail(f"The database accepted a write that should have failed under {cause}.")

    @contextmanager
    def _refused(self, code):
        with self.assertRaises(docs.DocumentRefused, msg="The service must refuse this request in plain words.") as caught:
            yield
        self.assertEqual(caught.exception.code, code, "The refusal must identify the actual cause.")
        self.assertNotIn("CONTEXT:", str(caught.exception), "Database diagnostics must stay private.")

    def _assert_crossed_sharing_words_refused(self, args):
        valid = _shared_draft(root=args["root"])
        wrong = docs.SHARING_DECLARATION if args["root"] else docs.PUBLIC_SHARING_DECLARATION
        with self._refused("LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED"):
            docs.document(**args, action="add", draft=replace(valid, declaration=wrong))

        reached = []
        def change_words(execute, sql, params, many, context):
            if "INSERT INTO public.core_libdocumentauthorclaim" in sql:
                reached.append(params[5])
                params = list(params)
                params[5] = wrong
            return execute(sql, params, many, context)

        before = models.LibraryDocument.objects.count()
        with connection.execute_wrapper(change_words), self._refused("LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED"):
            docs.document(**args, action="add", draft=valid)
        self.assertEqual(reached, [valid.declaration], "The wrong words must reach PostgreSQL on the admitted route.")
        self.assertEqual(models.LibraryDocument.objects.count(), before, "Refusing the claim must roll back the draft.")

    def _committed(self, lo, actor, preview, declaration=None):
        args = _args(lo, actor)
        seen = []

        def observe(execute, sql, params, many, context):
            statement = sql.upper().replace('"', '')
            if statement.startswith("INSERT INTO CORE_LIBRARYRESOURCETRANSITION"):
                seen.append("step")
            elif statement.startswith("SAVEPOINT") and "step" in seen:
                seen.append("savepoint")
            elif "INSERT INTO PUBLIC.CORE_LIBDOCUMENTPUBLICATIONFACT" in statement and "step" in seen:
                seen.append("publication")
            return execute(sql, params, many, context)

        operation = uuid4()
        with connection.execute_wrapper(observe):
            receipt = _confirm(args, preview, operation)
        self.assertTrue(connection.get_autocommit(), "The receipt must survive the real transaction boundary.")
        self.assertEqual(seen, ["step", "savepoint", "publication"],
                         "The publication must cross the savepoint after the irreversible step.")
        rows = _sql("""
            SELECT f.kind, f.fact_uuid, f.actor_id, f.actor_epoch, f.organisation_id, f.version_id,
                   f.digest, f.authority_source::text, f.root_declaration_id, f.received_at,
                   f.self_accepted, f.independent_review, f.transition_id
              FROM public.core_libdocumentpublicationfact f WHERE operation_uuid=%s ORDER BY kind
        """, [operation])
        self.assertEqual(len(rows), 2, "There must be one acceptance and one publication.")
        self.assertNotEqual(receipt.acceptance, receipt.publication, "Each fact needs its own identity.")
        self.assertEqual((receipt.operation_uuid, receipt.document_key, receipt.version_id),
                         (operation, preview.document_key, preview.version_id), "The receipt must identify this request.")
        expected = (actor.pk, actor.access_epoch, lo.pk, preview.version_id, preview.digest,
                    preview.authority, declaration, receipt.received_at, True, False)
        self.assertEqual(rows[0], ("ACCEPTANCE", receipt.acceptance, *expected, None),
                         "Self-acceptance must name this author, version, office and receipt time.")
        self.assertEqual(rows[1][:-1], ("PUBLICATION", receipt.publication, *expected),
                         "Publication must carry the matching basis, audience source and receipt time.")
        step = rows[1][-1]
        proof = _sql("""
            SELECT public.lib_document_publication_complete(t), t.lib_document_publication_xid IS NOT NULL,
                   t.occurred_at, t.authority_reference = 'lib-document:' || f.authority_source::text,
                   r.state, r.current_version_id, f.authority_source->>'route', v.content
              FROM public.core_libraryresourcetransition t
              JOIN public.core_libdocumentpublicationfact f ON f.transition_id=t.id
              JOIN public.core_libraryresource r ON r.id=t.resource_id
              JOIN public.core_libraryresourceversion v ON v.id=t.version_id WHERE t.id=%s
        """, [step])
        self.assertEqual(proof, [(True, True, receipt.received_at, True, "published", preview.version_id,
                                  "ROOT_EXCEPTION" if lo.platform_root else "COORDINATOR_ROUTE", preview.draft.content)],
                         "The exact text, route, transaction stamp and paired evidence must survive commit.")
        return receipt, step

    def test_ordinary_commit(self):
        """U5-PUB-01. A Coordinator commits the exact members-only preview across a savepoint."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        saved = _add(args)
        preview = docs.document(**args, action="preview", document_key=saved.document_key, version_id=saved.version_id)
        expected = replace(_draft(), author_credit=actor.display_name, source="My own work")
        self.assertEqual((preview, preview.draft, preview.audience), (saved, expected, "Members only"),
                         "The persisted preview must keep the signature, whitespace and audience.")
        self._committed(lo, actor, preview)

    def test_root_commit(self):
        """U5-PUB-02. Public root publication requires the founder route and its own standing declaration."""
        root = root_genesis.execute(root_genesis_support.command())
        actor = root.founder_identity
        args = _args(root, actor)
        with self._refused("AUTHORITY"):
            _add(dict(args, root=False))
        saved = _add(args)
        with self._refused("LIBRARY_DOCUMENT_ROOT_DECLARATION_REQUIRED"):
            _confirm(args, saved, uuid4())
        self._assert_crossed_sharing_words_refused(args)
        shared = docs.document(**args, action="add", draft=_shared_draft(root=True))
        self.assertEqual(_sql("SELECT declaration FROM public.core_libdocumentauthorclaim WHERE version_id=%s",
                              [shared.version_id]), [("I confirm I may share this exact version publicly.",)])
        with self._refused("LIBRARY_DOCUMENT_ROOT_DECLARATION_REQUIRED"):
            _confirm(args, shared, uuid4())
        declaration = root_publication.declare(
            credential=actor.credential, organism_uuid=root.organism_id, request_uuid=uuid4(),
            accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR",
        )
        preview = docs.document(**args, action="preview", document_key=saved.document_key, version_id=saved.version_id)
        self.assertEqual(preview.audience, "Members only", "Public sharing is a separate Founder choice.")
        with self._reject("LIBRARY_DOCUMENT_ROOT_DECLARATION_REQUIRED"):
            _fact(root, actor, preview, _now(), uuid4(), declaration=declaration.pk + 1)
        self._committed(root, actor, preview, declaration.pk)
        public = docs.document(**args, action="preview", document_key=shared.document_key, version_id=shared.version_id)
        self._committed(root, actor, public, declaration.pk)
        self.assertIsNone(reads.read_document(document_key=public.document_key),
                          "A standing declaration alone does not release a new document.")
        from types import SimpleNamespace
        from src.intevia.services import library_public
        library_public.root_signoff(SimpleNamespace(user=actor.credential), root.organism_id,
            public.document_key, public.version_number, public.digest, ["yes"] * 3)
        visitor = reads.read_document(document_key=public.document_key, for_page=True)
        self.assertEqual((visitor["audience"], visitor["shared_work"], visitor["added_by"]),
                         ("Public", True, actor.display_name),
                         "A visitor can read the Founder Steward's shared publication under the standing declaration.")
        genesis = models.RootGenesis.objects.get(organism_uuid=root.organism_id)
        confirmation = root_genesis_support.root_confirmation(root, genesis, "DEATH", root_genesis_support.continuity_person())
        grant = root_genesis_support.external_continuity_inputs(root, confirmation, "LIBRARY", "Library publication only", None)
        activation = root_continuity.activate(**grant)
        moment = _now()
        capacities = _sql("""
            SELECT public.r_publication_capacity(%s,%s,'LIBRARY',%s,%s),
                   public.lib_document_source(%s,%s,%s,%s)
        """, [root.pk, genesis.nominee_id, moment, moment] * 2)
        self.assertEqual(capacities, [("ACTIVATION:" + str(activation.request_uuid), None)],
                         "A live succession grant cannot confer the Founder Steward's document exception.")
        with self._refused("AUTHORITY"):
            docs.document(**_args(root, genesis.nominee), action="add", draft=_shared_draft(root=True))

    def test_pair_at_commit(self):
        """U5-PUB-03. A lone step, either lone fact, split operations and early checks cannot commit."""
        lo, actor = laws.ordinary_birth()
        saved = _add(_args(lo, actor))
        for case, reason in (("step", "FACT"), ("acceptance", "PAIR"), ("publication", "PAIR"),
                             ("operation", "PAIR"), ("immediate", "FACT")):
            with self.subTest(case=case), self._reject("LIBRARY_DOCUMENT_PUBLICATION_" + reason + "_REQUIRED"):
                instant, op = _now(), uuid4()
                if case in ("acceptance", "operation", "immediate"):
                    _fact(lo, actor, saved, instant, op)
                if case != "acceptance":
                    step = _step(saved, actor, instant)
                    if case == "immediate":
                        _sql("SET CONSTRAINTS lib_document_transition_commit IMMEDIATE")
                        self.fail("A step cannot pass an early check before publication.")
                    if case in ("publication", "operation"):
                        _fact(lo, actor, saved, instant, uuid4() if case == "operation" else op, step)
                        if case == "publication":
                            _sql("SET CONSTRAINTS lib_document_fact_commit IMMEDIATE")
        self.assertEqual(_sql("SELECT kind FROM public.core_libdocumentpublicationfact WHERE version_id=%s",
                              [saved.version_id]), [], "A refused partial operation must leave no fact.")
        self._committed(lo, actor, saved)

    def test_exact_transition(self):
        """U5-PUB-04. A different version, resource, actor, authority, instant or digest cannot support publication."""
        lo, actor = laws.ordinary_birth()
        other = laws.add_member(lo)
        args = _args(lo, actor)
        prior = _add(args)
        saved = _add(args, prior)
        other_doc = _add(args)
        other_home = models.LibraryDocument.objects.get(document_key=other_doc.document_key)
        instant = _now()
        for field, value in (("version_id", prior.version_id), ("resource_id", other_home.pk),
                             ("actor_id", other.pk), ("authority_reference", "other authority"),
                             ("occurred_at", instant - timedelta(microseconds=1))):
            with self.subTest(field=field), self._reject("LIBRARY_DOCUMENT_EXACT_TRANSITION_REQUIRED"):
                op = uuid4()
                _fact(lo, actor, saved, instant, op)
                step = _step(saved, actor, instant, **{field: value})
                _fact(lo, actor, saved, instant, op, step)
                self.fail("Publication input must reject the mismatched step before commit.")
        with self._reject("LIBRARY_DOCUMENT_PUBLICATION_AUTHORITY"):
            op = uuid4()
            _fact(lo, actor, saved, instant, op)
            step = _step(saved, actor, instant)
            _fact(lo, actor, saved, instant, op, step, digest=prior.digest)
            self.fail("The digest must match the exact version before the pair check.")
        self._committed(lo, actor, saved)

    def test_transaction_stamp(self):
        """U5-PUB-05. The database assigns the stamp and refuses reuse of an earlier committed step."""
        lo, actor = laws.ordinary_birth()
        saved = _add(_args(lo, actor))
        with self._reject("LIBRARY_DOCUMENT_TRANSACTION_DATABASE_ASSIGNED"):
            _step(saved, actor, _now(), supplied=True)
            self.fail("An explicit stamp must fail at input, even if it names this transaction.")
        receipt, step = self._committed(lo, actor, saved)
        with self._reject("LIBRARY_DOCUMENT_EXACT_TRANSITION_REQUIRED"):
            _fact(lo, actor, saved, receipt.received_at, uuid4(), step)
            self.fail("An old step must fail the transaction check before a second receipt can be attached.")

    def test_declared_revisions(self):
        """U5-PUB-06. First save, second draft and correction each bind the same author and permanent key."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        first = _add(args)
        second = _add(args, first)
        self._committed(lo, actor, second)
        correction = _add(args, second)
        self._committed(lo, actor, correction)
        for number, item in enumerate((first, second, correction), 1):
            with self.subTest(version=number):
                saved = _sql("""
                    SELECT h.document_key, v.version_number, c.author_id, c.digest, c.declaration,
                           c.received_at=v.created_at, c.authority_source::text
                      FROM public.core_libraryresourceversion v
                      JOIN public.core_librarydocument h ON h.resource_id=v.resource_id
                      JOIN public.core_libdocumentauthorclaim c ON c.version_id=v.id WHERE v.id=%s
                """, [item.version_id])
                self.assertEqual(saved, [(first.document_key, number, actor.pk, item.digest,
                                         docs.AUTHOR_DECLARATION, True, item.authority)],
                                 "Every saved version must already carry the author's exact claim.")

    def test_claim_failure_is_atomic(self):
        """U5-PUB-07. A refused declaration cannot leave a first draft or advance a successor."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        first = _add(args)
        home = models.LibraryDocument.objects.get(document_key=first.document_key)

        def snapshot():
            return (models.LibraryResource.objects.count(), models.LibraryResourceVersion.objects.count(),
                    models.LibraryDocument.objects.count(), models.LibraryDocumentVersion.objects.count(),
                    models.LibraryResourceTransition.objects.count(),
                    models.LibraryResource.objects.get(pk=home.pk).current_version_id)

        before = snapshot()
        for prior in (None, first):
            reached = []

            def refuse(execute, sql, params, many, context):
                if "INSERT INTO public.core_libdocumentauthorclaim" in sql:
                    reached.append(True)
                    params = list(params)
                    params[5] = ""
                return execute(sql, params, many, context)

            with self.subTest(successor=bool(prior)):
                with connection.execute_wrapper(refuse), self._refused("LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED"):
                    _add(args, prior)
                self.assertEqual(reached, [True], "The fault must reach the actual claim insert.")
                self.assertEqual(snapshot(), before, "A failed declaration must roll back every version change.")

    def test_author_only(self):
        """U5-PUB-08. A second Coordinator can add a document but cannot correct one shared by the first."""
        from tests import test_c500_recovery as recovery

        board, successor = recovery.RecoveryBallotTests.board_and_coordinator(self)
        lo = board[0]
        first = docs.document(**_args(lo, lo.founder_identity), action="add", draft=_shared_draft())
        self._committed(lo, lo.founder_identity, first)
        other = _args(lo, successor)
        own = _add(other)
        home = models.LibraryDocument.objects.get(document_key=first.document_key)
        with self._reject("LIBRARY_DOCUMENT_PREDECESSOR_AUTHOR_REQUIRED"):
            detail = _raw_successor(home, successor, first.version_id, first.version_number + 1)
            _sql("""
                INSERT INTO public.core_libdocumentauthorclaim
                  (claim_uuid,version_id,author_id,actor_epoch,digest,declaration,declaration_kind,authority_source,received_at)
                VALUES (%s,%s,%s,%s,%s,%s,'SHARED',%s::jsonb,public.intevia_clock_statement())
            """, [uuid4(), detail.pk, successor.pk, successor.access_epoch, detail.digest,
                  docs.SHARING_DECLARATION, own.authority])
            self.fail("A second office holder cannot claim the previous author's document by direct write.")
        self.assertNotEqual(own.actor_uuid, first.actor_uuid, "The control must use another authorised Coordinator.")
        with self.assertRaises(docs.DocumentRefused, msg="An office change cannot transfer authorship.") as caught:
            _add(other, first)
        self.assertEqual(caught.exception.code, "AUTHOR_ONLY", "The refusal must be about authorship, not office.")
        self.assertIn("Only the member who added this document can publish a correction.", str(caught.exception),
                      "Explain who can publish a correction.")
        self.assertIn("You can publish a new document instead.", str(caught.exception),
                      "The new Coordinator needs the available alternative.")

    def test_predecessor(self):
        """U5-PUB-09. An absent predecessor claim, wrong number or foreign home cannot establish authorship."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        first, foreign = _add(args), _add(args)
        home = models.LibraryDocument.objects.get(document_key=first.document_key)
        for case in ("no claim", "number gap", "wrong home"):
            with self.subTest(case=case), self._reject("LIBRARY_DOCUMENT_PREDECESSOR_AUTHOR_REQUIRED"):
                prior, number = first.version_id, first.version_number + 1
                if case == "no claim":
                    prior = _raw_successor(home, actor, prior, number).pk
                    number += 1
                elif case == "number gap":
                    number += 1
                else:
                    prior = foreign.version_id
                detail = _raw_successor(home, actor, prior, number)
                _sql("""
                    INSERT INTO public.core_libdocumentauthorclaim
                      (claim_uuid,version_id,author_id,actor_epoch,digest,declaration,declaration_kind,authority_source,received_at)
                    VALUES (%s,%s,%s,%s,%s,%s,'SHARED',%s::jsonb,public.intevia_clock_statement())
                """, [uuid4(), detail.pk, actor.pk, actor.access_epoch, detail.digest,
                      docs.SHARING_DECLARATION, first.authority])
                self.fail("The database must reject the predecessor at the claim itself.")
        self.assertEqual(_add(args, first).version_number, first.version_number + 1,
                         "The original author must still be able to save the true next version.")

    def test_intent(self):
        """U5-PUB-10. Retry returns the same pair across revisions and rejects changed intent or stale confirmation."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        saved = _add(args)
        op = uuid4()
        for field, value in (("digest", sha256(b"another text").hexdigest()), ("authority", "{}"),
                             ("actor_epoch", saved.actor_epoch + 1), ("audience", "Public"),
                             ("draft", replace(saved.draft, source="Another source"))):
            with self.subTest(field=field), self._refused("STALE"):
                _confirm(args, replace(saved, **{field: value}), op)
        receipt = _confirm(args, saved, op)
        self.assertEqual(_confirm(args, saved, op), receipt, "A repeated confirmation must return the same receipt.")
        new = _add(args, saved)
        with self._refused("INTENT_CONFLICT"):
            _confirm(args, new, op)
        with self._refused("STALE"):
            _confirm(args, saved, uuid4())
        with self._refused("STALE"):
            _confirm(args, replace(saved, audience="Public"), op)
        self.assertEqual(_confirm(args, saved, op), receipt, "An exact replay still names the original version.")
        self.assertEqual(_sql("SELECT kind FROM public.core_libdocumentpublicationfact WHERE operation_uuid=%s "
                              "ORDER BY kind", [op]), [("ACCEPTANCE",), ("PUBLICATION",)],
                         "A retry cannot append another pair.")

    def test_authority_and_scope(self):
        """U5-PUB-11. Membership, a foreign office or a changed home cannot authorise a document act."""
        lo, actor = laws.ordinary_birth()
        member = laws.add_member(lo)
        args = _args(lo, actor)
        saved = _add(args)
        with self._refused("AUTHORITY"):
            _add(_args(lo, member))
        with self._refused("AUTHORITY"):
            _confirm(_args(lo, member), saved, uuid4())
        with self._refused("AUTHORITY"):
            _add(dict(args, root=True))
        foreign, holder = laws.ordinary_birth()
        with self._refused("UNAVAILABLE"):
            _confirm(_args(foreign, holder), saved, uuid4())
        with self._refused("LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED"):
            docs.document(**args, action="add", draft=replace(saved.draft, declaration=""))
        with self._refused("CONFIRM"):
            docs.document(**args, action="publish", preview=saved, operation_uuid=uuid4())
        with self._refused("R_DATABASE_ROUTE_UNAVAILABLE"):
            docs.document(**args, action="add", draft=_draft(), alias="another")
        self._committed(lo, actor, saved)

    def test_key(self):
        """U5-PUB-12. A fresh home key is required, unique, immutable and indistinguishable outside the admitted set."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        first, second = _add(args), _add(args)
        key = first.document_key
        self.assertIsInstance(key, UUID, "A document needs its own permanent key.")
        self.assertNotEqual(key, second.document_key, "Two documents cannot share the same key.")
        self.assertEqual(docs.document_address(key), f"documents/{key}/", "The address must carry no organisation.")
        allowed = models.LibraryDocument.objects.filter(organisation=lo)
        home = docs.find_document(key, admitted=allowed)
        self.assertIsNotNone(home, "The admitted key must resolve to its home.")
        self.assertEqual(home.resource.current_version_id, first.version_id, "The key must resolve to the right document.")
        for value, scope in ((key, allowed.exclude(pk=home.pk)), (uuid4(), allowed), (key, None)):
            with self.subTest(key=value):
                self.assertIsNone(docs.find_document(value, admitted=scope), "Absent and refused keys agree.")
        bare = _bare(_generic(actor), actor)
        with self._reject("LIBRARY_DOCUMENT_KEY_REQUIRED"):
            _sql("INSERT INTO public.core_librarydocument(resource_id,organisation_id) VALUES (%s,%s)",
                 [bare.pk, lo.pk])
        with self._reject("document_key", "23505"):
            _sql("INSERT INTO public.core_librarydocument(resource_id,organisation_id,document_key) VALUES (%s,%s,%s)",
                 [bare.pk, lo.pk, key])
        with self._reject("LIBRARY_DOCUMENT_HOME_IMMUTABLE"):
            _sql("UPDATE public.core_librarydocument SET document_key=%s WHERE resource_id=%s", [uuid4(), home.pk])
        with self._reject("LIBRARY_DOCUMENT_HOME_IMMUTABLE"):
            _sql("DELETE FROM public.core_librarydocument WHERE resource_id=%s", [home.pk])
        with self._reject("S015 immutable or append-only row mutation refused", "23000"):
            _sql("UPDATE public.core_libraryresourceversion SET content=%s WHERE id=%s", ["Changed", first.version_id])
        self.assertEqual(_add(args, first).document_key, key, "A saved successor must keep the original address.")

    def test_generic_publication(self):
        """U5-PUB-13. A generic publication still commits without document facts but cannot later acquire a home."""
        lo, actor = laws.ordinary_birth()
        service = _generic(actor)
        bare = _bare(service, actor)
        step = service.transition_resource(identity=actor.credential, resource_id=bare.resource_id,
                                           command="publish_library_resource", evidence_reference="control:" + uuid4().hex)
        self.assertEqual(_sql("SELECT to_state, lib_document_publication_xid IS NULL FROM "
                              "public.core_libraryresourcetransition WHERE id=%s", [step.pk]),
                         [("published", True)], "A bare publication must stay a generic act at commit.")
        with self._reject("LIBRARY_DOCUMENT_PRIOR_PUBLICATION"):
            _sql("INSERT INTO public.core_librarydocument(resource_id,organisation_id,document_key) VALUES (%s,%s,%s)",
                 [bare.pk, lo.pk, uuid4()])

    def test_policy_guard(self):
        """U5-PUB-14. The existing Policy guard still refuses a bare step and allows governed Policy publication."""
        lo, actor = laws.ordinary_birth()
        args = dict(credential=actor.credential, organism_uuid=lo.organism_id)
        version = library_policy.draft_policy(
            **args, resource_reference="policy-" + uuid4().hex, content="Payment records.",
            authors=[actor.identity_id], request_uuid=uuid4(), declare_own_authorship=True,
        )
        service = _generic(actor)
        with self._reject("LIB: this Policy requires its governed publication fact."):
            service.transition_resource(identity=actor.credential, resource_id=version.resource.resource_id,
                                        command="publish_library_resource", evidence_reference="control:" + uuid4().hex)
        receipt = library_policy.publish_policy(**args, version_id=version.pk, request_uuid=uuid4())
        self.assertEqual(_sql("""
            SELECT t.to_state, t.lib_document_publication_xid IS NULL
              FROM public.core_libpublicationfact f
              JOIN public.core_libraryresourcetransition t ON t.id=f.transition_id
             WHERE f.version_id=%s AND f.fact_uuid=%s AND f.kind='PUBLICATION'
        """, [version.pk, receipt["publication"]]), [("published", True)],
            "The existing Policy route must commit its own evidence without a document stamp.")

    def test_commit_refusal(self):
        """U5-PUB-15. A mismatched pair at commit returns a plain refusal, restores the draft and permits retry."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        saved = _add(args)
        operation = uuid4()
        reached = []

        def divide(execute, sql, params, many, context):
            if "INSERT INTO public.core_libdocumentpublicationfact" in sql and params[2] == "PUBLICATION":
                params = list(params)
                params[1] = uuid4()
                result = execute(sql, params, many, context)
                reached.append(True)
                return result
            return execute(sql, params, many, context)

        with connection.execute_wrapper(divide), self._refused("LIBRARY_DOCUMENT_PUBLICATION_PAIR_REQUIRED"):
            _confirm(args, saved, operation)
        self.assertEqual(reached, [True], "Both inserts must succeed before the end-of-transaction refusal.")
        self.assertEqual(_sql("""
            SELECT r.state, (SELECT count(*) FROM public.core_libdocumentpublicationfact f WHERE f.version_id=v.id),
                   (SELECT count(*) FROM public.core_libraryresourcetransition t
                     WHERE t.version_id=v.id AND t.command='publish_library_resource')
              FROM public.core_libraryresourceversion v JOIN public.core_libraryresource r ON r.id=v.resource_id
             WHERE v.id=%s
        """, [saved.version_id]), [("draft", 0, 0)], "No step or fact can survive the refused commit.")
        receipt = _confirm(args, saved, operation)
        self.assertEqual(receipt.operation_uuid, operation, "The rolled-back request must be available for retry.")

    def test_earlier_request(self):
        """U5-PUB-16. A save or confirmation received before the latest step refuses plainly without a write."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        first = _add(args)
        home = models.LibraryDocument.objects.get(document_key=first.document_key)

        def snapshot():
            return _sql("""
                SELECT r.state, r.current_version_id, r.updated_at,
                       (SELECT count(*) FROM public.core_libraryresourceversion),
                       (SELECT count(*) FROM public.core_librarydocumentversion),
                       (SELECT count(*) FROM public.core_libdocumentauthorclaim),
                       (SELECT count(*) FROM public.core_libraryresourcetransition),
                       (SELECT count(*) FROM public.core_libraryresourceevidencereference),
                       (SELECT count(*) FROM public.core_libdocumentpublicationfact)
                  FROM public.core_libraryresource r WHERE r.id=%s
            """, [home.pk])

        def earlier_request(received, request):
            latest = home.resource.transitions.order_by("occurred_at", "pk").last()
            self.assertLess(received, latest.occurred_at, "The winning step must be later than the waiting request.")
            before = snapshot()
            samples = []

            def waiting_receipt(execute, sql, params, many, context):
                if not samples and sql == "SELECT public.intevia_clock_statement()":
                    samples.append(received)
                    return execute("SELECT %s::timestamptz", [received], many, context)
                return execute(sql, params, many, context)

            with connection.execute_wrapper(waiting_receipt), self.assertRaises(
                docs.DocumentRefused, msg="A late arrival must not insert a step behind the latest one."
            ) as refused:
                request()
            self.assertEqual(samples, [received], "The request must use the earlier recorded receipt instant.")
            self.assertEqual(refused.exception.code, "STALE", "The earlier request needs the changed-version refusal.")
            self.assertIn("The current version or its publishing details have changed.", str(refused.exception),
                          "Explain the change to the person without exposing database text.")
            self.assertEqual(snapshot(), before, "A stale request must leave the resource, versions and evidence intact.")

        save_received = _now()
        _confirm(args, first, uuid4())
        earlier_request(save_received, lambda: _add(args, first))
        confirm_received = _now()
        correction = _add(args, first)
        operation = uuid4()
        earlier_request(confirm_received, lambda: _confirm(args, correction, operation))
        self.assertEqual(_confirm(args, correction, operation).version_id, correction.version_id,
                         "A fresh request must still publish the correction on the same document.")

    def test_missing_record_translation(self):
        """U5-PUB-17. Missing version details and a missing declaration give distinct plain refusals."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        saved = _add(args)
        bare = _bare(_generic(actor), actor)
        self.assertFalse(models.LibraryDocumentVersion.objects.filter(version_id=bare.current_version_id).exists(),
                         "The control version must exist without document details.")
        with self.assertRaises(DatabaseError, msg="A fact must require an exact document detail.") as missing:
            with transaction.atomic():
                _fact(lo, actor, replace(saved, version_id=bare.current_version_id), _now(), uuid4())
        self.assertEqual(missing.exception.__cause__.diag.sqlstate, "P0002",
                         "The missing detail must reach the strict lookup before any other refusal.")
        translated = docs._failure(missing.exception)
        self.assertEqual(translated.code, "MISSING_RECORD", "Translate a missing row into the record refusal.")
        self.assertIn("A required version, home or declaration is missing.", str(translated),
                      "A missing record needs a plain explanation.")
        home = models.LibraryDocument.objects.get(document_key=saved.document_key)
        with transaction.atomic():
            detail = _raw_successor(home, actor, saved.version_id, saved.version_number + 1)
        self.assertEqual(_sql("SELECT author_id FROM public.core_libdocumentauthorclaim WHERE version_id=%s",
                              [detail.pk]), [], "The directly saved successor must have details but no declaration.")
        with self.assertRaises(docs.DocumentRefused, msg="Preview must refuse an undeclared successor.") as unclaimed:
            docs.document(**args, action="preview", document_key=saved.document_key, version_id=detail.pk)
        self.assertEqual(unclaimed.exception.code, "MISSING_CLAIM", "Identify the missing declaration specifically.")
        self.assertIn("The saved version has no author declaration.", str(unclaimed.exception),
                      "The author must see why this version cannot be previewed.")

    def test_declaration_and_shared_credit_guards(self):
        """U5-PUB-18. Each exact declaration belongs to its recorded route and shared work needs credit and source."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        self._assert_crossed_sharing_words_refused(args)
        first = docs.document(**args, action="add", draft=_shared_draft())
        home = models.LibraryDocument.objects.get(document_key=first.document_key)
        self.assertEqual(first.draft, _shared_draft(), "The preview must keep the typed credit and source.")
        for kind, words in (("OWN", docs.SHARING_DECLARATION), ("SHARED", docs.AUTHOR_DECLARATION),
                            ("SHARED", None), (None, docs.AUTHOR_DECLARATION), ("OTHER", docs.SHARING_DECLARATION)):
            with self.subTest(kind=kind, words=words):
                with self._refused("LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED"):
                    docs.document(**args, action="add", draft=replace(first.draft, declaration_kind=kind,
                                                                      declaration=words))
                with self._reject("LIBRARY_DOCUMENT_AUTHOR_DECLARATION_REQUIRED"):
                    detail = _raw_successor(home, actor, first.version_id, 2,
                                            credit=actor.display_name, source="My own work")
                    _sql("""
                        INSERT INTO public.core_libdocumentauthorclaim
                            (claim_uuid, version_id, author_id, actor_epoch, digest, declaration_kind,
                             declaration, authority_source, received_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,public.intevia_clock_statement())
                    """, [uuid4(), detail.pk, actor.pk, actor.access_epoch, detail.digest, kind, words, first.authority])
        for field, reason in (("author_credit", "CREDIT_REQUIRED"), ("source", "SOURCE_REQUIRED")):
            missing = replace(first.draft, **{field: "  "})
            with self.subTest(field=field):
                with self._refused("LIBRARY_DOCUMENT_" + reason):
                    docs.document(**args, action="add", draft=missing)
                with self._reject("LIBRARY_DOCUMENT_" + reason):
                    _raw_successor(home, actor, first.version_id, 2, credit=missing.author_credit, source=missing.source)
        # Captures TM8 and directions 19 and 42: a version's digest is locked with a key of its
        # own, and the database alone makes both.
        kept = models.LibraryDocumentVersion.objects.get(pk=first.version_id)
        self.assertEqual(len(bytes(kept.digest_key)), 32, "Each new version must have a 32-byte key on its detail row.")
        self.assertEqual((kept.digest, first.digest), (kept.compute_digest(),) * 2,
                         "The stored digest and the preview's must be the one locked with that key.")
        kept.digest_key = None
        self.assertNotEqual(kept.digest, kept.compute_digest(), "The digest must not be the plain one.")
        with self._reject("LIBRARY_DOCUMENT_DIGEST_MISMATCH"):
            _raw_successor(home, actor, first.version_id, 2, plain_digest=True)
        self._committed(lo, actor, first)
        recorded = _sql("""
            SELECT claim.declaration_kind, claim.declaration, pub.added_by_name, pub.actor_id
              FROM public.core_libdocumentauthorclaim claim
              JOIN public.core_libdocumentpublicationfact pub USING (version_id)
             WHERE claim.version_id=%s AND pub.kind='PUBLICATION'
        """, [first.version_id])
        self.assertEqual(recorded, [("SHARED", docs.SHARING_DECLARATION, None, actor.pk)],
                         "The immutable records must identify the declaration and the adding member by reference, "
                         "and must store no name (captures TL7 and TO10).")
        self.assertIn(person_names.shown_name_sql("publication.actor_id"), reads._PUBLICATION_FACTS,
                      "The page must read the adding member's name through the one name rule.")
        self.assertEqual(_sql(reads._PUBLICATION_FACTS, [first.version_id]), [("SHARED", actor.display_name)],
                         "The name shown for the adding member must be read from their name row.")
        correction = _add(args, first)
        self._committed(lo, actor, correction)
        self.assertEqual((correction.document_key, correction.version_number, correction.draft.declaration_kind),
                         (first.document_key, 2, "SHARED"), "The adding Coordinator can correct shared work.")

    def test_a_version_key_is_in_no_statement_and_no_error(self):
        """Direction 42. The database makes a version's key; no statement and no refusal ever holds one."""
        def forms(key):
            # Every way the bytes could be written into a statement or an error's detail.
            raw = bytes(key)
            return (raw.hex(), raw.hex().upper(), repr(raw), raw.decode("latin-1"),
                    b64encode(raw).decode("ascii"))

        def holds(text, key):
            return [form for form in forms(key) if form in text]

        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        # On a success: nothing sent to the database while the version is saved holds its key.
        with CaptureQueriesContext(connection) as sent:
            first = docs.document(**args, action="add", draft=_draft())
        home = models.LibraryDocument.objects.get(document_key=first.document_key)
        made = bytes(models.LibraryDocumentVersion.objects.get(pk=first.version_id).digest_key)
        self.assertEqual(len(made), 32, "The database must have made a 32-byte key for the saved version.")
        self.assertTrue(sent.captured_queries, "The statements of the save must have been captured.")
        for query in sent.captured_queries:
            self.assertEqual(holds(query["sql"], made), [],
                             "A statement sent while saving a version must never hold that version's key.")
        self.assertEqual(first.digest, sha256(made + _plain_parts(first.version_id)).hexdigest(),
                         "The digest given back must be the one the database locked with its own key.")
        # On a refusal: a made-up marker stands for a key. It is 32 bytes, as a key is.
        marker = bytes(range(160, 192))
        detail = models.LibraryDocumentVersion(version_id=first.version_id, document=home, title="Correction",
                                               author_credit="Writer", source="Original", digest_key=marker)
        with CaptureQueriesContext(connection) as sent:
            with self.assertRaises(ValidationError, msg="A caller must not be able to offer a key.") as refused:
                detail.save()
        self.assertEqual(holds(repr(refused.exception) + str(refused.exception), marker), [],
                         "The refusal of an offered key must not repeat it.")
        for query in sent.captured_queries:
            self.assertEqual(holds(query["sql"], marker), [],
                             "An offered key must be refused before any statement carries it.")
        # The database's own refusals: of an offered key, of a blank credit, and of a second
        # detail for a version that already has one. None may print the row or any key.
        for cause, attempt in (
                ("LIBRARY_DOCUMENT_DIGEST_MISMATCH", dict(offered_key=marker)),
                ("LIBRARY_DOCUMENT_CREDIT_REQUIRED", dict(credit="  ")),
        ):
            with self.subTest(cause=cause):
                try:
                    with transaction.atomic():
                        _raw_successor(home, actor, first.version_id, 2, **attempt)
                except DatabaseError as error:
                    self._assert_refusal_holds_no_key(error, cause, (marker, made))
                else:
                    self.fail(f"The database accepted a detail row it should have refused under {cause}.")
        try:
            with transaction.atomic():
                _sql("""
                    INSERT INTO public.core_librarydocumentversion
                        (version_id, document_id, title, author_credit, source, digest, grammar)
                    SELECT version_id, document_id, title, author_credit, source, '', grammar
                      FROM public.core_librarydocumentversion WHERE version_id=%s
                """, [first.version_id])
        except DatabaseError as error:
            self._assert_refusal_holds_no_key(error, "LIBRARY_DOCUMENT_DETAIL_IMMUTABLE", (marker, made))
        else:
            self.fail("The database accepted a second detail row for one version.")
        self.assertEqual(bytes(models.LibraryDocumentVersion.objects.get(pk=first.version_id).digest_key), made,
                         "The refusals must leave the saved version's key as it was.")

    def _assert_refusal_holds_no_key(self, error, cause, keys):
        diag = error.__cause__.diag
        print(f"Refused as expected: {diag.message_primary}")
        self.assertEqual(diag.message_primary, cause, "An unrelated refusal cannot prove this rule.")
        shown = " ".join(str(part) for part in (
            error, error.__cause__, diag.message_primary, diag.message_detail, diag.message_hint, diag.context,
            diag.internal_query) if part)
        self.assertNotIn("Failing row contains", shown, "A refusal must never print the whole row.")
        for key in keys:
            raw = bytes(key)
            for form in (raw.hex(), raw.hex().upper(), repr(raw), b64encode(raw).decode("ascii")):
                self.assertNotIn(form, shown, "A refusal must never show a key, offered or stored.")

    @override_settings(ROOT_URLCONF="intevia.urls", ALLOWED_HOSTS=["testserver"])
    @patch("src.intevia.services._record_names.full_name_and_short_label",
           return_value=("Alder Beck Community Trust", "Alder Beck"))
    def test_edit_preview_and_publish(self, _names):
        """U5-PUB-19. Two previews keep one draft and only the reviewed current version can be published."""
        lo, actor = laws.ordinary_birth()
        client = signed_in(actor)
        library = reverse("organisation_library", args=[lo.organism_id])
        add = reverse("library_document_add", args=[lo.organism_id])
        documents = models.LibraryDocument.objects.filter(organisation=lo)
        before = documents.count()
        first = client.post(add, {"action": "add", "title": "First title", "content": "First text",
                                  "own_work": "on", "keeper": "AUTHOR", "source": "Discarded source"}, follow=True)
        page = Markup(first.content.decode())
        form, = page.select("form", classes=("button-row", "library-actions"))
        controls = [node for node in page.nodes if node["tag"] in ("a", "button")
                    and any(parent is form for parent in node["parents"])]
        self.assertEqual([(n["text"], n["attrs"]["class"]) for n in controls],
                         [("Accept and publish", "button primary"), ("Edit", "button secondary"), ("Cancel", "button secondary")])
        self.assertEqual(controls[2]["attrs"]["href"], library)
        aside, = page.select("aside", classes=("notice", "warning"))
        self.assertEqual(aside["text"], 'You ticked "I wrote this document.", so the author and source you typed were not kept. '
                                       'To credit someone else, choose Edit and untick the box.')
        details, = page.select("details", classes=("field-guidance",), open=None)
        grid, = page.select("div", classes=("document-reading", "library-review"))
        self.assertEqual([node["tag"] for node in page.nodes if node["parents"] and node["parents"][-1] is grid],
                         ["aside", "details", "div"], "The note, open details and preview card share the reading grid.")
        self.assertLess(page.nodes.index(aside), page.nodes.index(details), "The note precedes the open facts.")
        self.assertNotContains(first, "Discarded source")

        key = first.context["preview"].document_key
        review = form["attrs"]["action"]
        self.assertEqual(review, reverse("library_document_review", args=[lo.organism_id, key]))
        token, = page.select("input", name="review_state", within=form)
        old_accept = {"action": "publish", "review_state": token["attrs"]["value"]}
        edit = controls[1]["attrs"]["href"]
        opened = client.get(edit)
        edit_heading, = Markup(opened.content.decode()).select("h1")
        self.assertEqual(edit_heading["text"], "Edit document")
        bound = opened.context_data["form"]
        self.assertEqual([bound[k].value() for k in ("title", "content", "own_work", "author_credit", "source")],
                         ["First title", "First text", True, "", ""])
        # Follow the native Edit form, including its original-text binding.
        second = client.post(edit, {"action": "add", "title": "Second title", "content": "**Second text**",
                                    "authoring_state": opened.context_data["authoring_state"],
                                    "may_share": "on", "author_credit": "Jo Henley", "source": "Handbook"}, follow=True)
        self.assertEqual(second.status_code, 200)
        latest = second.context["preview"]
        self.assertEqual(latest.document_key, key)
        self.assertEqual(documents.count(), before + 1, "The second Preview must update the first document.")
        resource = documents.get(document_key=key).resource
        self.assertEqual((resource.state, resource.current_version_id), ("draft", latest.version_id))
        self.assertNotEqual(first.context["preview"].version_id, latest.version_id)
        second_page = Markup(second.content.decode())
        self.assertFalse(second_page.select("aside", classes=("warning",)))
        self.assertContains(second, "<strong>Second text</strong>", html=True)
        second_form, = second_page.select("form", classes=("library-actions",))
        second_edit, cancel = second_page.select("a", within=second_form)
        reopened = client.get(second_edit["attrs"]["href"]).context_data["form"]
        self.assertEqual([reopened[k].value() for k in ("title", "content", "own_work", "may_share", "author_credit", "source")],
                         ["Second title", "**Second text**", False, True, "Jo Henley", "Handbook"])
        self.assertEqual(client.get(cancel["attrs"]["href"]).status_code, 200)

        stale = client.post(review, old_accept)
        self.assertEqual(stale.status_code, 409)
        refusal = Markup(stale.content.decode())
        card, = refusal.select("div", classes=("notice", "refusal"))
        self.assertEqual([n["text"] for n in refusal.select("p", within=card)], [
            "We couldn't publish this document.", "The version changed while you were reviewing it.",
            "Your approval was not applied.", "Read the current version before deciding."])
        retry, back = refusal.select("a", within=refusal.select("div", classes=("library-actions",))[0])
        self.assertEqual((retry["text"], back["attrs"]["href"]), ("Review document", library))
        fresh = client.get(retry["attrs"]["href"])
        self.assertEqual(fresh.context["preview"], latest)
        self.assertEqual(client.post(edit, {"action": "add", "title": "Stale edit", "content": "Old tab",
                                            "own_work": "on"}).status_code, 409)
        self.assertEqual(_sql("SELECT count(*) FROM public.core_libdocumentpublicationfact WHERE version_id IN (%s,%s)",
                              [latest.version_id, first.context["preview"].version_id]), [(0,)])
        accept = {"action": "publish", "review_state": fresh.context["review_state"]}
        self.assertEqual(client.post(review, dict(accept, review_state=accept["review_state"] + "x")).status_code, 404)
        self.assertEqual(client.post(review, dict(accept, title="Unexpected")).status_code, 404)
        self.assertEqual(self.client.post(review, accept).status_code, 404, "The review does not confer writer authority.")
        success = client.post(review, accept)
        self.assertEqual(success.status_code, 200)
        published = Markup(success.content.decode())
        card, = published.select("div", classes=("notice", "success"))
        self.assertEqual([n["text"] for n in published.select("p", within=card)], [
            "Document published.", "Members of " + opened.context_data["organisation_name"] + " can now read it."])
        open_link, back = published.select("a", within=published.select("div", classes=("library-actions",))[0])
        self.assertEqual((open_link["text"], open_link["attrs"]["href"], back["text"], back["attrs"]["href"]),
                         ("Open the document", reverse("library_document_version", args=[key, 1]),
                          "Back to Library", library))
        reader = client.get(open_link["attrs"]["href"])
        self.assertContains(reader, "Jo Henley")
        self.assertContains(reader, "<strong>Second text</strong>", html=True)
        self.assertEqual(client.post(review, accept).status_code, 200, "The original exact receipt must be replayable.")
        self.assertEqual(_sql("SELECT kind FROM public.core_libdocumentpublicationfact WHERE version_id=%s ORDER BY kind",
                              [latest.version_id]), [("ACCEPTANCE",), ("PUBLICATION",)])
        self.assertEqual(client.post(second_edit["attrs"]["href"], {"action": "add", "title": "Late",
                                                                  "content": "Old tab", "own_work": "on"}).status_code, 409)
        resource.refresh_from_db()
        self.assertEqual((resource.state, resource.current_version_id), ("published", latest.version_id))

        self.assertContains(success, "Members of Alder Beck Community Trust can now read it.")
        # The button reads the stored founding name, which the patch of the page's own name read does not reach.
        stored_name = models.LOFoundingContentVersion.objects.get(living_organism_id=lo.pk, version=1).name
        for screen in (client.get(add), opened, first, stale, success, reader):
            markup = Markup(screen.content.decode())
            trail, = markup.select("nav", **{"aria-label": "Breadcrumb"})
            self.assertEqual([(n["text"].strip(), n["attrs"]["href"]) for n in markup.select("a", within=trail)], [
                ("‹ Library", library)])
            # The organisation's button stands above the line and is the way back to the organisation.
            strip, = markup.select("nav", classes=("org-strip",), **{"aria-label": "Organisations"})
            chip, = markup.select("a", within=strip, classes=("org-chip",))
            self.assertEqual((chip["text"], chip["attrs"]["href"], chip["attrs"].get("aria-current")),
                             (stored_name, reverse("organisation_home", args=[lo.organism_id]), "true"))
            self.assertLess(markup.nodes.index(strip), markup.nodes.index(trail))

    @override_settings(ROOT_URLCONF="intevia.urls", ALLOWED_HOSTS=["testserver"])
    def test_a_second_version_says_what_changed_and_the_path_shows_it(self):
        """From version 2 the publisher must say in one line what changed, and a reader finds it in the document's path, newest first."""
        lo, author = laws.ordinary_birth()
        args = _args(lo, author)
        first = _add(args)
        client, reader = signed_in(author), signed_in(laws.add_member(lo))
        address = reverse("library_document_review", args=[lo.organism_id, first.document_key])
        opened = client.get(address)
        self.assertNotContains(opened, "What changed?")
        self.assertEqual(client.post(address, {"action": "publish", "review_state": opened.context["review_state"], "what_changed": "x"}).status_code, 404)
        self.assertEqual(client.post(address, {"action": "publish", "review_state": opened.context["review_state"]}).status_code, 200)
        _add(args, first)
        opened = client.get(address)
        self.assertContains(opened, "What changed?")
        press = {"action": "publish", "review_state": opened.context["review_state"]}
        for words in ("", "  ", "y" * 201):
            refused = client.post(address, press | {"what_changed": words})
            self.assertEqual((refused.status_code, models.LibraryDocumentChange.objects.count()), (400, 0))
        self.assertNotContains(reader.get(reverse("library_document", args=[first.document_key])), "Version 2 published")
        for _ in range(2):
            self.assertEqual(client.post(address, press | {"what_changed": " A second  line added "}).status_code, 200)
        page = Markup(reader.get(reverse("library_document", args=[first.document_key])).content.decode())
        details, = page.select("details", classes=("field-guidance",))
        path, = page.select("ol", within=details, classes=("office-timeline",))
        entries = [[node["text"].strip() for node in page.select("strong", within=li) + page.select("p", within=li) + page.select("a", within=li)]
                   for li in page.select("li", within=path)]
        self.assertEqual(entries, [
            ["Version 2 published", f"A second line added. By {author.display_name}.", "You are reading this version."],
            ["Version 1 published", f"First published. By {author.display_name}.", "Read version 1"]])

    @override_settings(ROOT_URLCONF="intevia.urls", ALLOWED_HOSTS=["testserver"])
    def test_a_public_version_is_never_called_one_that_cannot_be_public(self):
        """Beside "Version 1 is public." the page says nothing against it, and of a later version it names that version."""
        from django.template.loader import render_to_string
        refused = "cannot be made public"
        for live, number, said in ((False, 1, "This Circle's document " + refused), (True, 1, ""), (True, 2, "Version 2 " + refused)):
            with self.subTest(live=live, number=number):
                page = render_to_string("core/components/library_public_member.html", {
                    "document": {"version_number": number, "organisation_uuid": uuid4(), "document_key": uuid4()},
                    "sharing": {"mode": "OPEN", "subscriber": True, "eligible": False, "live": live, "release": live, "release_number": 1}})
                self.assertEqual("Version 1 is public." in page, live)
                self.assertEqual(page.count(refused), int(bool(said)))
                self.assertIn(said, page)

    def test_a_visitor_sees_only_public_versions_in_the_path(self):
        """A visitor's path names no version that is not public, while a member of INTEVIA sees every published one."""
        from tests.test_library_document_reads import _publish
        root = root_genesis.execute(root_genesis_support.command())
        founder = root.founder_identity
        root_publication.declare(credential=founder.credential, organism_uuid=root.organism_id, request_uuid=uuid4(),
                                 accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR")
        first = _publish(_args(root, founder))
        _publish(_args(root, founder), first)
        address = reverse("library_document", args=[first.document_key])
        visitor, member = self.client.get(address), signed_in(founder).get(address)
        self.assertContains(visitor, "Version 2 published")
        self.assertNotContains(visitor, "Version 1 published")
        self.assertContains(member, "Version 1 published")

    @override_settings(ROOT_URLCONF="intevia.urls", ALLOWED_HOSTS=["testserver"])
    def test_accept_and_publish_requires_csrf(self):
        """U5-PUB-20. An authenticated writer with a valid review needs its CSRF token to publish."""
        lo, actor = laws.ordinary_birth()
        saved = _add(_args(lo, actor))
        client = Client(enforce_csrf_checks=True)
        client.cookies.update(signed_in(actor).cookies)
        address = reverse("library_document_review", args=[lo.organism_id, saved.document_key])
        page = Markup(client.get(address).content.decode())
        form, = page.select("form", classes=("library-actions",))
        review, = page.select("input", within=form, name="review_state")
        csrf, = page.select("input", within=form, name="csrfmiddlewaretoken")
        post = {"action": "publish", "review_state": review["attrs"]["value"]}
        self.assertEqual(client.post(form["attrs"]["action"], post).status_code, 403)
        self.assertEqual(_sql("SELECT count(*) FROM public.core_libdocumentpublicationfact WHERE version_id=%s", [saved.version_id]), [(0,)])
        accepted = client.post(form["attrs"]["action"], dict(post, csrfmiddlewaretoken=csrf["attrs"]["value"]))
        self.assertContains(accepted, "Document published.")

    @override_settings(ROOT_URLCONF="intevia.urls", ALLOWED_HOSTS=["testserver"])
    def test_reader_versions_count_publications(self):
        """U5-PUB-21. Three previews yield reader Version 1 and the next publication gets Version 2."""
        lo, actor = laws.ordinary_birth()
        args = _args(lo, actor)
        client = signed_in(actor)
        action = reverse("library_document_add", args=[lo.organism_id])
        for n in (1, 2, 3):
            response = client.post(action, {"action": "add", "title": "Reading notes", "content": f"Draft {n}.",
                                            "own_work": "on", "keeper": "AUTHOR"}, follow=True)
            self.assertEqual(response.status_code, 200)
            preview = response.context["preview"]
            self.assertEqual(preview.version_number, n)
            markup = Markup(response.content.decode())
            form, = markup.select("form", classes=("library-actions",))
            edit, = [link for link in markup.select("a", within=form) if link["text"] == "Edit"]
            action = edit["attrs"]["href"]
        key = preview.document_key
        resource = models.LibraryDocument.objects.get(document_key=key).resource
        self.assertEqual(list(resource.versions.order_by("version_number").values_list("content", flat=True)),
                         ["Draft 1.", "Draft 2.", "Draft 3."], "All three saved texts remain in the lineage.")
        accept = {"action": "publish", "review_state": response.context["review_state"]}
        success = client.post(form["attrs"]["action"], accept)
        first_address = reverse("library_document_version", args=[key, 1])
        self.assertEqual(first_address, f"/documents/{key}/v/1/")
        page = Markup(success.content.decode())
        row, = page.select("div", classes=("library-actions",))
        self.assertEqual([link["attrs"]["href"] for link in page.select("a", within=row, classes=("primary",))], [first_address])
        reader = client.get(first_address)
        self.assertContains(reader, "Draft 3.")
        facts = Markup(reader.content.decode())
        details, = facts.select("dl", classes=("record-facts",))
        labels = [n["text"] for n in facts.select("dt", within=details)]
        values = [n["text"] for n in facts.select("dd", within=details)]
        self.assertEqual(dict(zip(labels, values, strict=True))["Version"], "1")
        second_address = reverse("library_document_version", args=[key, 2])
        self.assertEqual(client.get(second_address).status_code, 404)
        next_version = _add(args, preview)
        _confirm(args, next_version, uuid4())
        self.assertEqual(next_version.version_number, 4)
        self.assertContains(client.get(second_address), "Correction.")
        self.assertNotContains(client.get(first_address), "Correction.")
        self.assertEqual(client.get(reverse("library_document_version", args=[key, 3])).status_code, 404)
        self.assertEqual(reads.admitted_document_links([(key, 1), (key, 2), (key, 3)], credential=actor.credential),
                         {(key, 1), (key, 2)}, "Links and the reading page must resolve the same published editions.")
