"""Supply ordinary Circle applicants with a reason while keeping reserved routes free of application text."""

from django.db import connection

REASON = (
    "I want to join this Circle to learn how the group organises its work and to help new members find a role. "
    "I can take notes, check the details with the group and follow up on tasks between meetings."
)


def reason_for(circle):
    with connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT FROM public.cmt_mandates WHERE circle_id = %s)", [circle.pk])
        return REASON if circle.kind == "GENERIC" and not cursor.fetchone()[0] else None
