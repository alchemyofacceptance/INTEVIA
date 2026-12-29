"""Exercise the exact office adoption act and its independently admitted destinations."""
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from src.intevia.services import cq_reads, discussion, library_laws, policy_provenance, settled_policy
from tests.ilc_entry_support import joint_office
from tests.office_record_support import history_list
from tests.test_ilc_entry import entry_url
from tests.test_uc1_office_page import signed_in
from tests.test_uc2_pages import FIXTURE_HASHERS


def act_url(owner, office, binding, version):
    return reverse("office_adoption_act", args=(owner.organism_id, office, binding, version))


@override_settings(ALLOWED_HOSTS=["testserver"], PASSWORD_HASHERS=FIXTURE_HASHERS)
class AdoptionTests(TransactionTestCase):
    def test_adoption_is_exact_implementation(self):
        """I14. Opening a joint adoption admits its own implementation and withholds entry and act details for a different implementation UUID."""
        owner, reader, office, child = joint_office(self)
        client = signed_in(reader)
        act = act_url(owner, office, child["binding_id"], 2)
        entry = entry_url(owner, office, "law_adoption", child["implementation"])
        native = cq_reads.implementation_record
        other_implementation = uuid4()
        def substitute(**scope):
            record = native(**scope)
            return dict(record, effect=dict(record["effect"], implementation=other_implementation))

        for url in (act, entry):
            with self.subTest(url=url):
                admitted = client.get(url)
                with patch.object(cq_reads, "implementation_record", side_effect=substitute):
                    refused = client.get(url)
                observed = (admitted.status_code, b"<dt>Actor</dt>" in admitted.content, refused.status_code,
                            b"<dt>Actor</dt>" in refused.content, b"<time" in refused.content)
                self.assertEqual(observed, (200, True, 200, False, False),
                                 "Only the implementation named by this binding may release the recorded roles or times.")

    def test_sibling_grant(self):
        """I17. Withhold the effect and then the result on the organisation's own act. The exact law stays admitted, each destination follows its grant, and the restricted act shows no inheritance line."""
        owner, reader, office, child = joint_office(self)
        client = signed_in(reader)
        law = reverse("organisation_law_version", args=(owner.organism_id, child["binding_id"], 2))
        url = act_url(owner, office, child["binding_id"], 2)
        admitted = client.get(url)
        result_href = reverse("discussion_result", args=admitted.context["act"]["result_address"])
        implementation_href = entry_url(owner, office, "law_adoption", child["implementation"])
        self.assertContains(admitted, f'href="{result_href}"', count=1)
        self.assertContains(admitted, f'href="{implementation_href}"', count=1)
        for denied, result_expected in (("implementation_record", True), ("result_post", False)):
            with self.subTest(denied=denied), patch.object(cq_reads, denied, side_effect=discussion.DiscussionUnavailable):
                response = client.get(url)
                observed = (client.get(law).status_code, response.status_code, law.encode() in response.content,
                            b"View vote result" in response.content, b"<dt>Actor</dt>" in response.content,
                            result_href.encode() in response.content, implementation_href.encode() in response.content)
                self.assertEqual(observed, (200, 200, True, result_expected, False, result_expected, False),
                                 "Only the result's own grant can release its address; a denied effect supplies no roles.")
                self.assertNotContains(response, "Your organisation inherited this law.")

    def test_joint_publication_belongs_to_adoption(self):
        """A4. Substitute the publication's joint binding or implementation; its paragraph disappears on the exact adoption act."""
        owner, reader, office, child = joint_office(self)
        client = signed_in(reader)
        url = act_url(owner, office, child["binding_id"], 2)
        initial = client.get(url)
        self.assertContains(initial, "The Board published version 2")
        real_adoption = settled_policy._adoption
        real_result = policy_provenance._publication_result

        def wrong_binding(*args):
            return dict(real_adoption(*args), binding=uuid4())

        def wrong_implementation(fact, law):
            target = real_result(fact, law)
            return dict(target, implementation=child["result"]) if target else None

        for target, field, replacement in ((settled_policy, "_adoption", wrong_binding),
                                           (policy_provenance, "_publication_result", wrong_implementation)):
            with self.subTest(substitution=field), patch.object(target, field, side_effect=replacement):
                response = client.get(url)
                observed = (response.status_code, b"<dt>Adopting body</dt>" in response.content,
                            b"The Board published version 2" in response.content)
                self.assertEqual(observed, (200, True, False), "A different joint act cannot supply this publication.")

    def test_intermediate_adoption(self):
        """Open a superseded adoption from office history after a third version displaces it from the provision cards."""
        from core.models import Circle
        from tests.test_c500_office_policy_history import successor

        owner, reader, office, child = joint_office(self)
        board = Circle.objects.get(parent_organism=owner, kind="GOVERNANCE")
        signed = dict(credential=reader.credential, organism_uuid=owner.organism_id, circle_uuid=board.circle_uuid,
                      origin_kind="POLICY", author_ids=[reader.pk], affirm=True)
        successor(self, signed, {"binding": child["binding_id"], "version": child["adopted_version"]})
        from tests.test_f0_ui import Markup

        client = signed_in(reader)
        home = client.get(reverse("office_page", args=(owner.organism_id, office)), {"show": "all"})
        self.assertEqual({p["version"] for p in home.context["record"]["provisions"]}, {1, 3})
        markup = Markup(home.content.decode())
        history = history_list(markup)
        expected = entry_url(owner, office, "law_adoption", child["implementation"])
        links = [a["attrs"]["href"] for a in markup.select("a", within=history)
                 if urlsplit(a["attrs"]["href"]).path == expected]
        self.assertEqual(len(links), 1, "Office history must retain the superseded adoption's own entry link.")
        opened = Markup(client.get(links[0]).content.decode())
        onward, = [a["attrs"]["href"] for a in opened.select("a") if a["text"].strip() == "View adoption act"]
        self.assertEqual(urlsplit(onward).path, act_url(owner, office, child["binding_id"], 2))
        response = client.get(onward)
        self.assertContains(response, "The Board published version 2",
                            msg_prefix="An intermediate version must retain its own adoption and publication.")

    def test_inherited_local_reference(self):
        """I18. Follow the signed office link to the exact adoption path. A local reader sees the inherited version and its own force date. The local-only act and entry release the inherited stub and preserve both organisation heads."""
        from core import models
        from tests.ilc_entry_support import inherited_office
        from tests.test_uc1_office_parts import Markup

        owner, reader, office, issuer, law = inherited_office()
        client = signed_in(reader)
        org = owner.organism_id
        local = reverse("organisation_law_version", args=(org, law["binding"], law["version_number"]))
        entry = entry_url(owner, office, "law_adoption", law["act"])
        act = act_url(owner, office, law["binding"], law["version_number"])
        page = client.get(reverse("office_page", args=(org, office)))
        markup = Markup(page.content.decode())
        history, = markup.select("section", **{"aria-labelledby": "office-history"})
        followed, = [a["attrs"]["href"] for a in markup.select("a", within=history) if a["text"].strip() == "View in ILC"]
        self.assertEqual(urlsplit(followed).path, entry, "The real office adoption row must lead to the inherited reference.")
        version = client.get(local)
        self.assertTrue(version.status_code == 200 and version.context["parts"],
                        "Local membership must release the charter text before membership in its issuer.")
        heads = list(models.LivingOrganism.objects.order_by("pk").values_list("head_event_id", flat=True))
        for url in (followed, act):
            with self.subTest(local_only=url):
                stub = client.get(url)
                local_state = (stub.status_code, b"Record exists" in stub.content, b"Adopted by INTEVIA." in stub.content,
                               local.encode() in stub.content, b"<time" in stub.content, any(f"<dt>{role}</dt>".encode() in stub.content for role in ("Actor", "Composer", "Enterer")),
                               b"Founder Steward decision" in stub.content, b"contact an Organisation Coordinator" in stub.content)
                self.assertEqual(local_state, (200, True, True, True, False, False, False, False),
                                 "Only the independently proven issuer and kind, help and local return may appear.")
        self.assertEqual(heads, list(models.LivingOrganism.objects.order_by("pk").values_list("head_event_id", flat=True)),
                         "Reading the two inherited stubs must leave both organisation histories untouched.")
        local_page = Markup(version.content.decode())
        details, = local_page.select("section", **{"aria-labelledby": "law-path-heading"})
        dates = local_page.select("time", within=details)
        born = (models.LivingOrganismEvent.objects.filter(living_organism=owner).order_by("effective_at")
                .values_list("effective_at", flat=True).first())
        self.assertEqual([node["text"] for node in local_page.select("dt", within=details)],
                         ["Adopting body", "In force from"], "Only local force dates may accompany the inherited body.")
        self.assertEqual([node["attrs"]["datetime"] for node in dates], [max(born, law["in_force_from"]).isoformat()],
                         "The one date is the day the law began to apply to this organisation.")
        self.assertNotIn("Founder Steward decision", details["text"])

    def test_withheld_inherited_link(self):
        """Withhold the inherited law and inspect the real office row. No link may be minted and the saved entry must refuse."""
        from tests.ilc_entry_support import inherited_office
        from tests.test_f0_ui import Markup

        owner, reader, office, _, law = inherited_office()
        client = signed_in(reader)
        org = owner.organism_id
        entry = entry_url(owner, office, "law_adoption", law["act"])
        with patch.object(library_laws, "our_law_version", side_effect=library_laws.LawReadUnavailable):
            denied = client.get(reverse("office_page", args=(org, office)))
            withheld = Markup(denied.content.decode())
            timeline, = withheld.select("section", **{"aria-labelledby": "office-history"})
            adoption_row, = [item for item in withheld.select("li", within=timeline)
                             if "Office provision adopted" in item["text"]]
            self.assertIn("This ILC entry is unavailable to you.", adoption_row["text"])
            self.assertNotIn("not yet available", adoption_row["text"])
            self.assertFalse(any(a["text"].strip() == "View in ILC" for a in withheld.select("a", within=adoption_row)),
                             "An inherited row whose exact version was withheld must offer no ILC action.")
            self.assertNotIn(entry, [urlsplit(a["attrs"]["href"]).path for a in withheld.select("a")],
                             "A withheld inherited version must not leave an ILC link that refuses.")
            act = act_url(owner, office, law["binding"], law["version_number"])
            self.assertEqual((client.get(entry).status_code, client.get(act).status_code), (404, 404),
                             "Neither saved address can replace the local law grant.")

    @override_settings(INTEVIA_TIMED_EVENTS_WAKE=True)
    def test_inherited_issuer_roles_and_purity(self):
        """I18. With separate membership in the issuer, check the Actor label, the recorded Composer and Enterer values, and both recorded time values on each route. Closing GET and HEAD leaves each organisation’s CARE, due work and chain head as recorded."""
        from django.db import connection
        from core import models
        from src.intevia.services import timed_events_handoff
        from tests.ilc_entry_support import inherited_office, join_issuer
        from tests.office_record_support import observation_footprint
        from tests.test_timed_events import _engine_facts

        owner, reader, office, issuer, law = inherited_office()
        client = signed_in(reader)
        org = owner.organism_id
        version = reverse("organisation_law_version", args=(org, law["binding"], law["version_number"]))
        local_parts = client.get(version).context["parts"]
        self.assertEqual(join_issuer(reader, issuer).pk, reader.pk)
        entry = entry_url(owner, office, "law_adoption", law["act"])
        act = act_url(owner, office, law["binding"], law["version_number"])
        self.assertEqual(client.get(version).context["parts"], local_parts)
        with connection.cursor() as cursor:
            cursor.execute("""SELECT e.composer_state, c.display_name, n.display_name, e.effective_at, e.recorded_at
                FROM public.core_livingorganismevent e
                LEFT JOIN public.core_identityresolution c ON c.identity_id=e.composer_identity_id
                LEFT JOIN public.core_identityresolution n ON n.identity_id=e.enterer_identity_id
                WHERE e.living_organism_id=%s AND e.event_uuid=%s""", [issuer.pk, law["act"]])
            state, composer, enterer, effective, recorded = cursor.fetchone()
        expected_composer = {"REFERENCE": composer, "NA_TRANSPORT": "Does not apply to this entry",
                             "NOT_ESTABLISHED": "Not established in this record"}[state]
        def footprint():
            return [(models.LivingOrganism.objects.get(pk=o.pk).head_event_id,
                     observation_footprint(o), _engine_facts(o.organism_id)) for o in (owner, issuer)]

        before = footprint()
        with patch.object(timed_events_handoff, "bind", wraps=timed_events_handoff.bind) as wake:
            for url in (act, entry):
                response = client.get(url)
                self.assertEqual(response.status_code, 200, "Ordered pre-locking must admit the issuer-granted reader.")
                detail = response.context.get("entry") or response.context["event"]
                self.assertEqual((detail["effective_at"], detail["recorded_at"]), (effective, recorded))
                roles = detail["roles"]
                self.assertEqual(roles["Composer"], expected_composer)
                self.assertEqual(roles["Enterer"], enterer or "Not established in this record")
                for role in ("Actor", "Composer", "Enterer"):
                    self.assertContains(response, "<dt>"+role+"</dt>", html=True)
                self.assertContains(response, "<time")
                response.close()
                head = client.head(url)
                self.assertEqual(head.status_code, 200)
                head.close()
                self.assertEqual(footprint(), before)
            wake.assert_not_called()
        self.assertContains(client.get(act), "Founder Steward decision")
        self.assertEqual(list(models.LivingOrganismEvent.objects.filter(event_uuid=law["act"])
                              .values_list("living_organism_id", flat=True)), [issuer.pk])

    def test_inherited_admission_prelock(self):
        """A probationary reader with an exact Welcome pin is in the admitted member states. A nonmember with the same address gets the ordinary refusal and no joint lock. Eligible readers register both locks in ascending UUID order."""
        from django.db import connection, transaction
        from src.intevia.services import care_assistance, ilc_sources
        from tests.ilc_entry_support import inherited_office
        from tests.s015_0021_support import register_test_learner
        from tests.test_ilc_entry import pinned_reader

        owner, founder, office, issuer, law = inherited_office()
        member = pinned_reader(owner, founder, office)
        outsider = register_test_learner(username="office-history-" + uuid4().hex)
        act = act_url(owner, office, law["binding"], law["version_number"])
        entry = entry_url(owner, office, "law_adoption", law["act"])
        for person, eligible in ((member, True), (outsider, False)):
            with connection.cursor() as cursor:
                cursor.execute("SELECT public.disc_member_state(%s,%s,public.intevia_clock_statement())",
                               [owner.pk, person.pk])
                actual_state, = cursor.fetchone()
            self.assertEqual(actual_state in care_assistance._MEMBER_STATES, eligible)
            with transaction.atomic():
                ilc_sources.lock_adoption_owners(care_assistance._actor(person.credential), owner.organism_id, law["binding"])
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT organism_uuid FROM public.s015_transaction_register
                                      WHERE xid=pg_current_xact_id() AND kind='ORGANISM_LOCK' ORDER BY ordinal""")
                    locks = [row[0] for row in cursor.fetchall()]
                self.assertEqual(locks, sorted((issuer.organism_id, owner.organism_id)) if eligible else [],
                                 "An eligible reader must register both locks in ascending UUID order; this fixture places the issuer first.")
            client = signed_in(person)
            baseline = client.get(entry_url(owner, office, "law_adoption", uuid4()))
            self.assertEqual(baseline.status_code, 404)
            for url in (act, entry):
                response = client.get(url)
                if eligible:
                    self.assertContains(response, "Adopted by INTEVIA.")
                else:
                    self.assertEqual((response.status_code, response.content), (404, baseline.content))

    def test_act_validation_and_render_boundary(self):
        """Open the local stub, restricted issuer act, released act, refusals and database outage. Each renders outside the read transaction. Noncanonical coordinates and out-of-range versions get the private 404."""
        from django.db import connection, DatabaseError
        from core import ilc_pages
        from tests.ilc_entry_support import inherited_office, join_issuer

        owner, reader, office, issuer, law = inherited_office()
        client = signed_in(reader)
        path = act_url(owner, office, law["binding"], law["version_number"])
        missing = client.get(act_url(owner, office, uuid4(), 1))
        self.assertEqual(missing.status_code, 404)
        real_render = ilc_pages.render
        boundaries = []
        def probe(*args, **kwargs):
            boundaries.append(connection.in_atomic_block)
            return real_render(*args, **kwargs)
        with patch.object(ilc_pages, "render", side_effect=probe):
            for segment, value in ((str(owner.organism_id), "bad"), (str(office), "bad"),
                                   (str(law["binding"]), "bad"), ("/versions/1/", "/versions/wrong/"),
                                   (str(law["binding"]), str(law["binding"]).upper()),
                                   (str(law["binding"]), law["binding"].hex),
                                   *(("/versions/1/", f"/versions/{value}/") for value in ("0", "-1", "01", "2147483648"))):
                invalid = client.get(path.replace(segment, value))
                self.assertEqual((invalid.status_code, invalid.content), (404, missing.content))
            self.assertContains(client.get(path), "Record exists")
            join_issuer(reader, issuer)
            with patch.object(ilc_pages, "released_event", return_value=None):
                self.assertEqual(client.get(path).status_code, 404)
            with patch.object(ilc_pages, "resolve_office_source", return_value=None):
                self.assertEqual(client.get(path).status_code, 404)
            read = ilc_pages.resolve_office_source
            def restricted(**arguments):
                source = read(**arguments)
                return dict(source, state="known", act=dict(source["act"], result_address=None))
            with patch.object(ilc_pages, "resolve_office_source", side_effect=restricted):
                self.assertContains(client.get(path), "Its details are restricted.")
            with patch.object(ilc_pages, "resolve_office_source", side_effect=DatabaseError):
                self.assertContains(client.get(path), "could not check this record", status_code=503)
            self.assertContains(client.get(path), "Founder Steward decision")
        self.assertEqual(boundaries, [False] * 16, "Even the restricted and refusal pages render outside the act transaction.")

    def test_inherited_issuer_restricted_act(self):
        """With independent issuer membership and no exact Board effect, the act names the inherited law’s issuer before the restriction. Its roles and times stay withheld."""
        from tests.ilc_entry_support import inherited_office, join_issuer
        from src.intevia.services import office_record

        owner, reader, office, issuer, law = inherited_office()
        join_issuer(reader, issuer)
        lookup = library_laws.our_law_version
        def board_route(**scope):
            row, status = lookup(**scope)
            if scope["organism_uuid"] == issuer.organism_id:
                row = dict(row, decision_route="CQ_GOVERNANCE_CIRCLE")
            return row, status
        with patch.object(library_laws, "our_law_version", side_effect=board_route), patch.object(
                office_record, "_board_adoption", return_value=(True, None, False)) as evidence:
            response = signed_in(reader).get(act_url(owner, office, law["binding"], law["version_number"]))
        inheritance = "Your organisation inherited this law. Adopted by INTEVIA."
        self.assertContains(response, inheritance)
        self.assertContains(response, "Its details are restricted.")
        self.assertTemplateUsed(response, "core/ilc_adoption_act.html")
        self.assertIsNone(response.context["event"])
        self.assertFalse(response.context["act"]["result_address"])
        body = response.content.decode()
        self.assertLess(body.index(inheritance), body.index("Its details are restricted."))
        for label in ("Actor", "Composer", "Enterer", "Effective", "Recorded"):
            self.assertNotContains(response, f"<dt>{label}</dt>")
        self.assertNotContains(response, "<time")
        self.assertTrue(any(call.args[1] == issuer.organism_id for call in evidence.call_args_list))
