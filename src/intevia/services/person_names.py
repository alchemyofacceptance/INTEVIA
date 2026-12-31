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


def _apart_suffix(person, member_where):
    # Only the database decides whether names collide and how to tell them apart.
    # Do not attach a joining day to a removed or no longer active member.
    return (
        "coalesce((SELECT ' ('||public.disc_member_apart(apart_.id)||')'"
        " FROM public.core_organismmembership apart_"
        f" WHERE apart_.identity_id={person} AND {member_where}"
        " AND public.disc_member_state(apart_.living_organism_id,apart_.identity_id,"
        "public.intevia_clock_statement())='ACTIVE'"
        " AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered gone_"
        " WHERE gone_.identity_id=apart_.identity_id)), '')"
    )


def membership_label_sql(person, membership):
    if not isinstance(membership, str) or not _COLUMN.fullmatch(membership):
        raise ValueError("membership_label_sql needs a membership column reference")
    name = shown_name_sql(person)
    return f"({name}||{_apart_suffix(person, f'apart_.id={membership}')})"


def organisation_label_sql(person, organisation, plain=None):
    if not all(isinstance(column, str) and _COLUMN.fullmatch(column) for column in (person, organisation)):
        raise ValueError("organisation_label_sql needs person and organisation column references")
    name = shown_name_sql(person) if plain is None else plain
    return f"({name}||{_apart_suffix(person, f'apart_.living_organism_id={organisation}')})"


def shown_names(people):
    """The name to show for each person id, read in one query; ids of None are left out."""
    from src.intevia.services import discussion

    ids = sorted({pk for pk in people if pk is not None})
    if not ids:
        return {}
    return {row["id"]: row["name"] for row in discussion._rows(
        f"SELECT p.id, {shown_name_sql('p.id')} AS name FROM public.core_identity p WHERE p.id=ANY(%s)", [ids])}


def shown_name(person_id):
    """The name to show for one person, or the unnamed-member words."""
    return shown_names([person_id]).get(person_id, UNNAMED_MEMBER)


def seat_name_sql(person, membership):
    """Return SQL for the name shown on a Board's own record of its seats.

    A trustee serves in public (Human Governor, 23 December 2026, ruling VZ2), so a person
    who holds or has held a seat on their organisation's Board keeps their name on that
    Board's record of its seats after their name row is cut. ``membership`` is a fixed
    column reference to that person's ``core_organismmembership.id`` in the organisation.
    The kept name is the row the removal of their data wrote for that Board
    (``core_keptname``, direction 178). Where there is none, it is the name still on
    ``core_identity``, for a name row cut in any other way; the removal blanks that, so a
    removed person with no kept name reads "Former member" here too. Anyone who never held
    a seat there reads as ``shown_name_sql`` reads them. Only the Board's seat readers ask
    here; every other reader still shows "Former member".
    """
    if not isinstance(membership, str) or not _COLUMN.fullmatch(membership):
        raise ValueError("seat_name_sql needs a column reference such as m.id")
    plain = shown_name_sql(person)
    return (
        "(SELECT CASE WHEN EXISTS (SELECT 1 FROM public.core_identityresolutionsevered seatcut_"
        f" WHERE seatcut_.identity_id={person}) AND EXISTS (SELECT 1 FROM public.core_circleparticipation seat_"
        " JOIN public.core_circle board_ ON board_.id=seat_.circle_id"
        f" WHERE seat_.membership_id={membership} AND board_.kind='GOVERNANCE' AND seat_.seat_id IS NOT NULL)"
        " THEN coalesce((SELECT nullif(btrim(keptname_.name),'') FROM public.core_keptname keptname_"
        " JOIN public.core_organismmembership keptin_ ON keptin_.living_organism_id=keptname_.living_organism_id"
        f" WHERE keptin_.id={membership} AND keptname_.identity_id={person}),"
        " (SELECT nullif(btrim(kept_.display_name),'') FROM public.core_identity kept_"
        f" WHERE kept_.id={person}),'{FORMER_MEMBER}') ELSE {plain} END)"
    )


def former_or_sql(person, otherwise):
    """Return SQL that reads "Former member" for a removed person, and ``otherwise`` for anyone else.

    For a reader that already has its own way to a living person's name and its own word for a person with no
    name. ``person`` is a fixed column reference to the person's ``core_identity.id``; ``otherwise`` is the
    reader's own fixed SQL. Neither is user input. The rule for a removed person stays in this one module.
    """
    if not isinstance(person, str) or not _COLUMN.fullmatch(person):
        raise ValueError("former_or_sql needs a column reference such as m.identity_id")
    if not isinstance(otherwise, str) or "%" in otherwise or ";" in otherwise:
        raise ValueError("former_or_sql needs fixed SQL for anyone who is not removed")
    return ("(CASE WHEN EXISTS (SELECT 1 FROM public.core_identityresolutionsevered former_"
            f" WHERE former_.identity_id={person}) THEN '{FORMER_MEMBER}' ELSE {otherwise} END)")


def board_name_or_sql(person, organisation, otherwise):
    """Return SQL for a name on a Board's own record: a removed person's kept name for that organisation, or
    "Former member" where none was kept; ``otherwise`` for anyone who is not removed.

    ``organisation`` is the caller's fixed SQL for that organisation's ``core_livingorganism.id``. It may be a
    named parameter of the caller's own statement.
    """
    if not isinstance(person, str) or not _COLUMN.fullmatch(person):
        raise ValueError("board_name_or_sql needs a column reference such as h.identity_id")
    if not isinstance(organisation, str) or ";" in organisation or not isinstance(otherwise, str) or ";" in otherwise:
        raise ValueError("board_name_or_sql needs fixed SQL")
    return ("(CASE WHEN EXISTS (SELECT 1 FROM public.core_identityresolutionsevered former_"
            f" WHERE former_.identity_id={person}) THEN coalesce((SELECT nullif(btrim(keptname_.name),'')"
            f" FROM public.core_keptname keptname_ WHERE keptname_.identity_id={person}"
            f" AND keptname_.living_organism_id={organisation}),'{FORMER_MEMBER}') ELSE {otherwise} END)")


def board_names(people, *, organisation, labels=False):
    from src.intevia.services import discussion

    ids = sorted({pk for pk in people if pk is not None})
    if not ids:
        return {}
    plain = board_name_or_sql("p.id", "o.id", shown_name_sql("p.id"))
    name = organisation_label_sql("p.id", "o.id", plain) if labels else plain
    return {row["id"]: row["name"] for row in discussion._rows(
        f"SELECT p.id, {name} AS name FROM public.core_identity p "
        "JOIN public.core_livingorganism o ON o.id=%s WHERE p.id=ANY(%s)", [organisation, ids])}


def vote_name_sql(person, organisation, discussion):
    """Return SQL for a name on a vote's own record. On a Board's own Discussion a past trustee reads by their kept
    name, by rule (WX1); everywhere else, and for everybody else, as ``shown_name_sql`` reads them.

    ``discussion`` is the caller's fixed SQL for the vote's ``core_discboard.board_uuid``, and ``organisation`` for its
    ``core_livingorganism.id``.
    """
    if not isinstance(discussion, str) or ";" in discussion:
        raise ValueError("vote_name_sql needs fixed SQL")
    plain = shown_name_sql(person)
    return ("(CASE WHEN EXISTS (SELECT 1 FROM public.core_discboard votedin_ JOIN public.core_circle votedby_"
            f" ON votedby_.id=votedin_.circle_id WHERE votedin_.board_uuid={discussion} AND votedby_.kind='GOVERNANCE')"
            f" THEN {board_name_or_sql(person, organisation, plain)} ELSE {plain} END)")


def vote_member_label_sql(person, organisation, discussion):
    return organisation_label_sql(person, organisation, vote_name_sql(person, organisation, discussion))


#: How a Board's vote about a seat begins and ends its first mention of the person (core/board_seats.py, subject_words):
#: the act, the words before the name, the words after it, and the title before the name. A test holds the two together.
_SEAT_VOTES = (
    ("fill", "The Board chooses ", " as a trustee, in seat ", "Appoint a trustee: "),
    ("end", "The Board ends ", "'s seat as a trustee, seat ", "End a trustee's seat: "),
    ("renew", "The Board renews ", "'s term as a trustee, in seat ", "Renew a trustee's term: "),
    ("renew", "The Board changes when ", "'s term as a trustee ends, in seat ", "Change when a trustee's term ends: "),
)


def _seat_vote_sql(thread, stored, said):
    """Give back the start of the SQL that the two functions below finish: ``said`` for a Board's vote on a
    removed person's seat, where the vote's words begin as one of ``_SEAT_VOTES`` does. The bracket is still
    open, and the caller adds the last test and what is read otherwise. ValueError where the first two are not
    column references. ``said`` is not checked."""
    # Nothing stored is changed: the vote, its words and their fingerprints stay as they were. Only the reading differs,
    # and only once the person has been removed. A stored text that is withheld (NULL) stays withheld.
    if not all(isinstance(column, str) and _COLUMN.fullmatch(column) for column in (thread, stored)):
        raise ValueError("a seat vote needs column references such as t.thread_uuid")
    forms = ",".join("(" + ",".join("'" + part.replace("'", "''") + "'" for part in form) + ")" for form in _SEAT_VOTES)
    return (f"coalesce((SELECT {said} FROM public.core_boardvotesubject about_"
            " JOIN public.core_organismmembership whose_ ON whose_.id=about_.membership_id"
            " JOIN public.core_identityresolutionsevered gone_ ON gone_.identity_id=whose_.identity_id"
            f" JOIN (VALUES {forms}) form_(act,head,tail,title)"
            " ON form_.act=about_.act AND left(about_.words,length(form_.head))=form_.head"
            f" WHERE about_.thread_uuid={thread}")


def seat_vote_title_sql(thread, title):
    """Give back that SQL. The title made is cut to 90 characters. One that does not begin as INTEVIA writes
    such a title is given as it is stored."""
    # SQL for the title of a Topic, read as people see it. A Board's vote about a removed person's seat names them as that
    # Board's own record does (seat_name_sql): "Former member", or a past trustee's kept name. Any other title is given as
    # it is. Both arguments are fixed column references.
    shown = seat_name_sql("whose_.identity_id", "whose_.id")
    return (_seat_vote_sql(thread, title, f"left(form_.title||{shown},90)")
            + f" AND left({title},length(form_.title))=form_.title),{title})")


def seat_vote_words_sql(thread, words):
    """Give back SQL for these words. Words that are the vote's own have the name replaced in its known places.
    Words that differ from them have it replaced wherever the same letters stand, so another word that holds
    them changes too."""
    # The same for the words of that vote: the Topic's opening post, in any version, or a quote of it.
    shown = seat_name_sql("whose_.identity_id", "whose_.id")
    # INTEVIA wrote these words, so where the name stands is known: after the words before it, and in a vote that fills a
    # seat once more in the last sentence. The name goes from those places alone: "Bo" also stands in "Board" (finding 96).
    # Where two members had one name, one sentence more says which of them this is, and holds the name again (finding 266).
    ending, which, joined = " takes the seat only once they accept it.", " This is the ", " who joined [^.]+[.]$"
    rest = "substr(about_.words,length(form_.head)+1)"
    seat = r"'^(.+)' || form_.tail || '[0-9]+ of [0-9]+[.] ' || "
    fills = r"'.+ \1 takes the seat only once they accept it[.]"
    apart = f"substring({rest} from ({seat}CASE WHEN form_.act='fill' THEN {fills}' ELSE '.+' END || '{which}\\1{joined}'))"
    was = (f"substring({rest} from ({seat}CASE WHEN form_.act='fill' THEN {fills}$' ELSE '' END))")
    was = f"coalesce({apart},{was},nullif(split_part({rest},form_.tail,1),''))"
    # AEU. Identify the final sentence from the original vote, never from a reader's other words.
    # A kept trustee name can stay, but the identifying day must go even then.
    # The delimiter may also be part of a person's name. Only its final occurrence starts the joining day.
    marker = " who joined "
    more = (f"CASE WHEN {apart} IS NOT NULL THEN '{marker}'||"
            f"reverse(split_part(reverse(about_.words),reverse('{marker}'),1)) END")
    suffix = f"'{which}'||who_.was||who_.more"
    own = f"left(about_.words,length(about_.words)-coalesce(length({suffix}),0))"
    named = f"overlay(mine_.own placing {shown} from length(form_.head)+1 for length(who_.was))"
    fill = f"overlay({named} placing {shown} from length({named})-length('{ending}')-length(who_.was)+1 for length(who_.was))"
    # The complete vote with or without its identifying sentence has known name positions. Preserve the existing
    # fallback for other versions, omitting an exact copy of the identifying sentence.
    other = f"CASE WHEN who_.more IS NULL THEN {words} ELSE replace({words},{suffix},'') END"
    said = (f"(SELECT CASE WHEN {words}<>about_.words AND {words}<>mine_.own THEN replace({other},who_.was,{shown}) "
            f"WHEN form_.act='fill' THEN {fill} ELSE {named} END"
            f" FROM (SELECT {was} AS was, {more} AS more) who_ CROSS JOIN LATERAL (SELECT {own} AS own) mine_)")
    chair = (f"(SELECT public.chair_end_words(vote_.assignment_id) FROM public.core_chairappointmentvote vote_"
             " JOIN public.core_contextualroleassignment a_ ON a_.id=vote_.assignment_id"
             " JOIN public.core_organismmembership m_ ON m_.id=a_.membership_id"
             " JOIN public.core_discpostversion v_ ON v_.version_uuid=vote_.version_uuid"
             " JOIN public.core_discbody k_ ON k_.version_uuid=vote_.version_uuid"
             f" WHERE vote_.thread_uuid={thread} AND {words} IS NOT NULL"
             # A text's fingerprint is made with its own key, as migration 0341 reads it. Without the key no text matches.
             f" AND v_.body_fingerprint=CASE WHEN k_.fingerprint_key IS NULL THEN public.discp_body_fingerprint({words})"
             f" ELSE public.discp_body_fingerprint(k_.fingerprint_key,{words}) END"
             " AND EXISTS(SELECT FROM public.core_identityresolutionsevered cut_ WHERE cut_.identity_id=m_.identity_id))")
    return ("coalesce(" + chair + "," + _seat_vote_sql(thread, words, said)
            + f" AND {words} IS NOT NULL),{words}))")


def shown(person, *, board=None):
    """The name to show for one person, for a reader that holds the person and not a query.

    ``person`` is a ``core.Identity`` or its key. ``board`` is the key of the organisation whose own Board's
    record is being shown, or None everywhere else. A removed person reads "Former member"; on the record of a
    Board where their name was kept as a past trustee's, they read by that name. Every reader that shows
    another person's name asks here or asks ``shown_name_sql``: no reader reads ``display_name`` itself.
    """
    from django.db import connection

    key = getattr(person, "pk", person)
    if key is None:
        return UNNAMED_MEMBER
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {shown_name_sql('person_.id')} FROM public.core_identity person_ WHERE person_.id=%s", [key])
        row = cursor.fetchone()
        name = row[0] if row else UNNAMED_MEMBER
        if board is not None and name == FORMER_MEMBER:
            cursor.execute("SELECT name FROM public.core_keptname WHERE identity_id=%s AND living_organism_id=%s",
                           [key, board])
            kept = cursor.fetchone()
            if kept and kept[0].strip():
                return kept[0]
    return name


def removed_on(person):
    """When this person's data was removed, or None. For "Personal data removed on 4 January 2027."."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT severed_at FROM public.core_identityresolutionsevered WHERE identity_id=%s",
                       [getattr(person, "pk", person)])
        row = cursor.fetchone()
    return row[0] if row else None
