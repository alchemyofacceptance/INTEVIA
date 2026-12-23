"""The name INTEVIA shows for a person, read when it is shown.

From this landing a new permanent record holds a person's reference and not their name.
The vote readers and the Library's publisher ask here for the name to show, so one rule
decides what a reader sees once a person's name row is cut. Other readers still read
names their own way; they are to follow. Later rules, such as a past trustee's kept name
on their own Board, are added here and nowhere else.
"""
import re

FORMER_MEMBER = "Former member"
UNNAMED_MEMBER = "Member"

_COLUMN = re.compile(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*")


def shown_name_sql(person):
    """Return SQL for the shown name of one person.

    ``person`` is a fixed column reference, written by the caller, to the person's
    ``core_identity.id``. It is never user input. The result reads "Former member"
    where the person's name row has been cut, the name on the name row where there is
    one, and "Member" where there is no name to show. The text holds no ``%``, so it can
    sit inside a parameterised statement.
    """
    if not isinstance(person, str) or not _COLUMN.fullmatch(person):
        raise ValueError("shown_name_sql needs a column reference such as person.id")
    return (
        "(SELECT CASE WHEN EXISTS (SELECT 1 FROM public.core_identityresolutionsevered cut_"
        f" WHERE cut_.identity_id={person}) THEN '{FORMER_MEMBER}'"
        " ELSE coalesce((SELECT nullif(btrim(name_.display_name),'') FROM public.core_identityresolution name_"
        f" WHERE name_.identity_id={person}),'{UNNAMED_MEMBER}') END)"
    )
