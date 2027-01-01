"""New Discussion ballots confirming the imported copy need every trustee in office."""

from django.db import migrations

from core.migrations._c500_rule_edits import edit_rules


BEFORE = "       v_rules:=public.cq_board_rules(p_lo,v_rules,p_cut);"
AFTER = BEFORE + """
       -- The confirmation lists versioned resources. Only the copy recorded by
       -- founding.constitution_words.names carries this organisation's reference.
       -- Freeze the threshold on opening. A retry reuses its original ballot.
       IF EXISTS (
           SELECT FROM public.core_boardconfirmationitem item
           JOIN public.core_livingorganism lo ON lo.id=item.living_organism_id
           JOIN public.core_libraryresource r ON r.id=item.resource_id
           JOIN public.core_organismlawbinding law ON law.organism_id=lo.id
             AND law.resource_id=r.id AND law.version_id=item.version_id AND law.law_class='ARTICLE'
           WHERE item.thread_uuid=p_thread AND lo.id=p_lo
             AND r.resource_id='constitution-words-'||replace(lo.organism_id::text,'-','')
       ) THEN
         v_rules:=v_rules||jsonb_build_object('threshold','FRACTION','numerator',1,'denominator',1,
                   'threshold_base','ELIGIBLE','total','SEATED_AT_CLOSE','constitution_confirmation',true);
       END IF;"""


def install(apps, editor):
    edit_rules(editor, [(
        "public.cq_ballot_facts(bigint,uuid,uuid,text,uuid,jsonb,bigint,timestamptz)",
        "e9a9bae5cd2c99acd2658d1cd03fee4e58275b8dde2f9e4e7073055de16e3182", BEFORE, AFTER,
    )], forward=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0411_waiting_email_sending")]
    operations = [migrations.RunPython(install)]
