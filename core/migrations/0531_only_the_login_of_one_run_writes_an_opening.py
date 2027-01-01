from django.db import migrations

# Who may write an opening (capture ARB, direction 805): not the website's login, and no login that stays. Only the login
# that was made for the one approved run, which is named after that run and dropped when the run ends. The database
# refuses every other writer, for the opening and for the row that shuts the database that was left.
RULE = r"""
CREATE FUNCTION public.site_opening_login() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.approval_run IS NULL OR NEW.approval_run !~ '^[1-9][0-9]{0,19}$'
       OR session_user::text <> 'opening_' || NEW.approval_run OR current_user::text <> session_user::text THEN
        RAISE EXCEPTION 'SITE_OPENING: only the login made for the one approved run may write this. The website''s login may not.'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER site_opening_login BEFORE INSERT ON public.core_siteopening
    FOR EACH ROW EXECUTE FUNCTION public.site_opening_login();
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0530_a_restored_database_may_open"),
    ]

    operations = [
        migrations.RunSQL(RULE),
    ]
