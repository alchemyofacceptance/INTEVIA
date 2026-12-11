"""Witness exact Library document publication, sole authorship and permanent homes."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from core import models
from src.intevia.services import library_documents as docs
from src.intevia.services import library_policy, root_genesis, root_publication
from src.intevia.services.contribution_authority import ContributionAuthority
from src.intevia.services.library_service import LibraryService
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


def _raw_successor(home, actor, prior, number):
    key = _sql("""
        INSERT INTO public.core_libraryresourceversion
          (resource_id,version_number,predecessor_id,created_by_id,content,created_at)
        VALUES (%s,%s,%s,%s,%s,public.intevia_clock_statement()) RETURNING id
    """, [home.pk, number, prior, actor.pk, "Correction"])[0][0]
    models.LibraryResource.objects.filter(pk=home.pk).update(current_version_id=key, state="draft")
    return models.LibraryDocumentVersion.objects.create(
        version_id=key, document=home, title="Correction", author_credit="Writer", source="Original",
    )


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
        self.assertEqual((preview, preview.draft, preview.audience), (saved, _draft(), "Members only"),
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
        declaration = root_publication.declare(
            credential=actor.credential, organism_uuid=root.organism_id, request_uuid=uuid4(),
            accept_declaration=True, access_posture="PRIVATE_DECLARING_ACTOR",
        )
        preview = docs.document(**args, action="preview", document_key=saved.document_key, version_id=saved.version_id)
        self.assertEqual(preview.audience, "Public", "Only the root exception offers public publication.")
        with self._reject("LIBRARY_DOCUMENT_ROOT_DECLARATION_REQUIRED"):
            _fact(root, actor, preview, _now(), uuid4(), declaration=declaration.pk + 1)
        self._committed(root, actor, preview, declaration.pk)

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
        """U5-PUB-08. A second effective Coordinator may start a document but cannot correct another author's work."""
        from tests import test_c500_recovery as recovery

        board, successor = recovery.RecoveryBallotTests.board_and_coordinator(self)
        lo = board[0]
        first = _add(_args(lo, lo.founder_identity))
        self._committed(lo, lo.founder_identity, first)
        other = _args(lo, successor)
        own = _add(other)
        home = models.LibraryDocument.objects.get(document_key=first.document_key)
        with self._reject("LIBRARY_DOCUMENT_PREDECESSOR_AUTHOR_REQUIRED"):
            detail = _raw_successor(home, successor, first.version_id, first.version_number + 1)
            _sql("""
                INSERT INTO public.core_libdocumentauthorclaim
                  (claim_uuid,version_id,author_id,actor_epoch,digest,declaration,authority_source,received_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,public.intevia_clock_statement())
            """, [uuid4(), detail.pk, successor.pk, successor.access_epoch, detail.digest,
                  docs.AUTHOR_DECLARATION, own.authority])
            self.fail("A second office holder cannot claim the previous author's document by direct write.")
        self.assertNotEqual(own.actor_uuid, first.actor_uuid, "The control must use another authorised Coordinator.")
        with self.assertRaises(docs.DocumentRefused, msg="An office change cannot transfer authorship.") as caught:
            _add(other, first)
        self.assertEqual(caught.exception.code, "AUTHOR_ONLY", "The refusal must be about authorship, not office.")
        self.assertIn("Only the author can publish a correction.", str(caught.exception),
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
                      (claim_uuid,version_id,author_id,actor_epoch,digest,declaration,authority_source,received_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,public.intevia_clock_statement())
                """, [uuid4(), detail.pk, actor.pk, actor.access_epoch, detail.digest,
                      docs.AUTHOR_DECLARATION, first.authority])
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
