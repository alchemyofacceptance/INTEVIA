"""Reading a Circle asks who coordinates it only when the answer is used (direction 248). Forward only.

To say whether a person may read one Circle, public.disc_audience first worked out whether they coordinate it, for every
level of access, and used the answer for one level only: COORDINATORS. That question, public.disc_office, works out the
standing of every seat in the organisation. So each reading of one Circle grew with the number of Circles, and Home,
which reads each category of each Circle, took a minute with ten Circles and not one Topic.

- disc_audience asks for the office where the level is COORDINATORS, and nowhere else. The other levels never used it.
- disc_office first looks whether this person has ever been given a Coordinator's seat in this place: in this Circle, or
  in the organisation where no Circle is named. Without one the long question can only answer "no office", so it is
  not asked. With one it is asked exactly as before, word for word.

Neither rule gives a different answer to anybody. Nothing else in either rule changes.
"""
from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules

# Each digest is of the rule as the last migration to change it left it (0072 for the audience, 0107 for the office).
RULES = (
    ("public.disc_audience(bigint,bigint,bigint,text,timestamptz)", "0bf2c85453593a9bcc5fde1e312f76f5f8dbface82d9b6614e073f6145fda184",
     " v_office:=public.disc_office(p_lo,p_circle,p_person,p_cut);\n"
     " IF p_level='COORDINATORS' THEN RETURN v_office IS NOT NULL; END IF;\n",
     " IF p_level='COORDINATORS' THEN\n"
     "   v_office:=public.disc_office(p_lo,p_circle,p_person,p_cut);\n"
     "   RETURN v_office IS NOT NULL;\n"
     " END IF;\n"),
    ("public.disc_office(bigint,bigint,bigint,timestamptz)", "8d3991d2750c79a0057faa8fcb863f2a8b548339b5869bdfd2aef9bace14a10b",
     "BEGIN\n SELECT organism_id INTO v_organism",
     "BEGIN\n"
     " -- Every answer below needs a Coordinator's seat given to this person in this very place.\n"
     " IF NOT EXISTS(SELECT FROM public.core_organismmembership m\n"
     "   JOIN public.core_contextualroleassignment a ON a.membership_id=m.id\n"
     "   JOIN public.core_organismroledefinition r ON r.id=a.role_definition_id\n"
     "   WHERE m.living_organism_id=p_lo AND m.identity_id=p_person AND r.code='COORDINATOR'\n"
     "     AND a.circle_id IS NOT DISTINCT FROM p_circle) THEN RETURN NULL; END IF;\n"
     " SELECT organism_id INTO v_organism"),
)


def install(apps, editor):
    """Edits the reading and office rules so that the long question of who coordinates is asked only when its answer
    can matter. A rule that differs from its pinned text stops the migration."""
    # A rule that is not its pinned text stops the migration and nothing is changed.
    edit_rules(editor, RULES, forward=True)


class Migration(migrations.Migration):
    """Makes reading a Circle cost less for members, without giving anybody a different answer. Forward only."""
    dependencies = [("core", "0245_an_act_stays_valid_at_commit")]
    operations = [migrations.RunPython(install)]
