# Source tests/test_ilc_care.py lines 2-3 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 legacy imports
r'''
from contextlib import ExitStack
from importlib import import_module
'''

# Source tests/test_ilc_care.py lines 15-15 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 historical fixture import
r'''
from tests import test_office_record_guards as guards
'''

# Source tests/test_ilc_care.py lines 31-35 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 apply_writer
r'''
def apply_writer(operation):
    with connection.schema_editor(atomic=True) as editor:
        operation(None, editor)


'''

# Source tests/test_ilc_care.py lines 138-177 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# JS2 I20 historical writer walk and legacy role checks
r'''
    def test_legacy_roles(self):
        """I20. An actual human-entered observation survives the 0113 upgrade. Its entry preserves the unestablished Composer and uses the fallback after the Enterer’s name is severed. The full rendered page withholds that name."""
        edge = guards.CareRequesterMigrationTests()
        with ExitStack() as restore:
            for module in ("0139_care_offer_uptake", "0138_care_discussion_guidance"):
                writer = import_module("core.migrations." + module)
                apply_writer(writer.uninstall)
                restore.callback(apply_writer, writer.install)
            edge.step(False)
            restore.callback(edge.restore_head)
            owner, reader, key = guards.committed_observation(legacy=True)
        with connection.cursor() as cur:
            cur.execute("""SELECT o.definition_uuid,r.display_name
                           FROM public.core_careofficeobservation o
                           JOIN public.core_identityresolution r ON r.identity_id=o.requester_id
                           WHERE o.event_uuid=%s""", [key])
            office, name = cur.fetchone()
        response = signed_in(reader).get(entry_url(owner, office, "care_observation", key))
        self.assertEqual(response.status_code, 200)
        roles = response.context["entry"]["roles"]
        self.assertEqual(roles, {"Actor": "No actor", "Composer": "Not established in this record", "Enterer": name})
        self.assertContains(response, name)
        from tests.test_law_acts import add_member
        other = signed_in(add_member(owner))
        url = entry_url(owner, office, "care_observation", key)
        self.assertEqual(other.get(url).context["entry"]["roles"]["Enterer"], name)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [reader.pk])
            cursor.execute("SELECT EXISTS (SELECT FROM public.core_identityresolutionsevered WHERE identity_id=%s)",
                           [reader.pk])
            severed, = cursor.fetchone()
        self.assertTrue(severed)
        after = other.get(url)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.context["entry"]["roles"], {"Actor": "No actor",
                         "Composer": "Not established in this record", "Enterer": "Name not available to you"})
        self.assertNotIn(name, after.context["entry"]["roles"].values())
        self.assertNotContains(after, name)


'''
