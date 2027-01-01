"""Read admitted Library documents at their latest or addressed complete publication."""

import logging
from uuid import UUID

from django.contrib.auth.models import User
from django.db import Error, connection, transaction
from django.db.models import BooleanField, F, Func, IntegerField, Q, Value
from django.db.models.expressions import RawSQL
from django.http import HttpResponse
from django.urls import NoReverseMatch, Resolver404, resolve, reverse

from core import models
from core.paging import page_list
from src.intevia.services import _draft_snapshot
from src.intevia.services import _record_names, library_documents, library_document_listing, member_navigation
from src.intevia.services.circle_participation import LIVE_PLACES
from src.intevia.services.clock import database_now
from src.intevia.services.library_documents import find_document, may_add_document
from src.intevia.services.organism_command_support import _lock_actor
from src.intevia.services.person_names import shown_name_sql

_log = logging.getLogger(__name__)
_NEUTRAL = b"This document is unavailable."

# A saved correction can leave the resource in draft. Choose among complete
# publications FIRST, within the requested version when one was specified.
# Unit 4 navigation admits a born Circle to members, with reachable categories
# required on probation. A live place is a separate test for seeing the count.
_SINGLE = """
    WITH scope AS (
        SELECT %s::bigint AS owner, %s::boolean AS root, %s::bigint AS reader,
               %s::timestamptz AS moment, %s::uuid AS wanted, %s::integer AS number
    )
"""

_AUDIENCE = """
    , audience AS MATERIALIZED (
        SELECT s.*, CASE WHEN s.number IS NOT NULL THEN (
            SELECT e.version_id FROM public.core_librarydocument d
              CROSS JOIN LATERAL public.lib_document_editions(d.resource_id) e
             WHERE d.document_key=s.wanted AND e.number=s.number
        ) END AS wanted_version, public.disc_member_state(s.owner, s.reader, s.moment) AS standing
          FROM scope s
    )
"""

_PUBLICATIONS = """
      FROM audience a
      JOIN public.core_livingorganism lo ON lo.id=a.owner AND lo.platform_root=a.root
      JOIN public.core_librarydocument h ON h.organisation_id=lo.id
      JOIN public.core_libraryresource r ON r.id=h.resource_id
      JOIN public.core_libraryresourceversion v ON v.resource_id=r.id
      JOIN public.core_libraryresourcetransition t ON t.version_id=v.id AND t.resource_id=r.id
      JOIN public.core_libdocumentpublicationfact f
        ON f.transition_id=t.id AND f.kind='PUBLICATION'
     WHERE (a.wanted IS NULL OR h.document_key=a.wanted)
       AND (a.number IS NULL OR v.id=a.wanted_version)
       AND r.state IN ('draft','published') AND r.archived_at IS NULL
       AND f.received_at<=a.moment AND f.effective_at<=a.moment AND f.recorded_at<=a.moment
       AND public.lib_document_publication_complete(t)
       AND (
           (a.root AND (a.standing IN ('ACTIVE','SUSPENDED','RESTRICTED','PROBATIONARY')
              OR EXISTS (SELECT FROM public.core_librarypublicrelease release
                   JOIN public.core_librarydocumentversion detail ON detail.version_id=release.version_id
                  WHERE release.document_id=h.resource_id AND release.version_id=v.id
                    AND release.approved_at<=a.moment AND release.ended_at IS NULL
                    AND release.digest=detail.digest
                    AND NOT EXISTS (SELECT FROM public.core_librarypublicreport report
                         JOIN public.core_librarypublicrelease reported ON reported.id=report.release_id
                        WHERE reported.version_id=v.id AND report.held_at IS NOT NULL))))
           OR
           (NOT a.root AND a.standing IN ('ACTIVE','SUSPENDED','RESTRICTED','PROBATIONARY')
            AND (h.owning_circle_id IS NULL OR EXISTS (
                SELECT FROM public.core_circle c
                  JOIN public.core_circlestateevent birth ON birth.circle_id=c.id AND birth.sequence=1
                 WHERE c.id=h.owning_circle_id AND c.parent_organism_id=a.owner
                   AND birth.received_at<=a.moment AND birth.effective_at<=a.moment
                   AND birth.recorded_at<=a.moment
                   AND (a.standing<>'PROBATIONARY' OR EXISTS (
                       SELECT FROM public.core_discboard b
                         JOIN public.disc_categories cat ON cat.board_uuid=b.board_uuid
                        WHERE b.organism_id=a.owner AND b.circle_id=c.id
                          AND public.disc_audience(a.owner,c.id,a.reader,cat.access_level,a.moment)
                   ))
            )))
       )
"""

_ADMITTED = _SINGLE + _AUDIENCE + """
    SELECT DISTINCT ON (h.resource_id) t.id
""" + _PUBLICATIONS + """
     ORDER BY h.resource_id, v.version_number DESC, t.id DESC
"""

# Every publication of one document that this reader may open, and not only the newest.
_EDITIONS = _SINGLE + _AUDIENCE + "SELECT v.id" + _PUBLICATIONS

_LINKS = """
    WITH scope AS (
        SELECT owner.id AS owner, owner.platform_root AS root, %s::bigint AS reader,
               %s::timestamptz AS moment, requested.wanted, requested.number
          FROM unnest(%s::uuid[], %s::integer[]) AS requested(wanted, number)
          JOIN public.core_librarydocument doc ON doc.document_key=requested.wanted
          JOIN public.core_livingorganism owner ON owner.id=doc.organisation_id
         WHERE owner.platform_root OR owner.id=ANY(%s::bigint[])
    )
""" + _AUDIENCE + """
    SELECT DISTINCT a.wanted, a.number
""" + _PUBLICATIONS


def _refuse(cause):
    _log.warning("Library read refused. %s", cause)
    return None


def _admitted(owner, root, reader, cut, key, number):
    ids = RawSQL(_ADMITTED, (owner, root, reader, cut, key, number))
    return models.LibraryResourceTransition.objects.filter(pk__in=ids).annotate(
        document_key=F("resource__document__document_key"),
        title=F("version__document_detail__title"),
        author_credit=F("version__document_detail__author_credit"),
        source=F("version__document_detail__source"),
        published_at=F("occurred_at"),
        version_number=Func(F("version_id"), function="public.lib_document_publication_number", output_field=IntegerField()),
    ).order_by("-occurred_at", "document_key")


def publication_number(version_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.lib_document_publication_number(%s)", [version_id])
        return cursor.fetchone()[0]


def edition_rows(versions):
    # The published versions given, the newest first: when, by whom, and what the publisher said had changed.
    if not versions:
        return []
    with connection.cursor() as cursor:
        cursor.execute(f"""
            SELECT public.lib_document_publication_number(p.version_id) AS number, t.occurred_at,
                   {shown_name_sql("p.actor_id")}, coalesce(c.words, '')
              FROM public.core_libdocumentpublicationfact p
              JOIN public.core_libraryresourcetransition t ON t.id=p.transition_id
              LEFT JOIN public.core_librarydocumentchange c ON c.version_id=p.version_id
             WHERE p.kind='PUBLICATION' AND p.version_id=ANY(%s) ORDER BY number DESC
        """, [list(versions)])
        return [dict(zip(("number", "at", "by", "words"), row)) for row in cursor.fetchall()]


def path_rows(editions, reading, address):
    rows = []
    for one in editions:
        said = "First published." if one["number"] == 1 else one["words"]
        if said and said[-1] not in ".!?":
            said += "."
        here = one["number"] == reading
        rows.append({"at": one["at"], "strong": f"Version {one['number']} published",
                     "sentences": [f"{said} By {one['by']}.".strip()] + (["You are reading this version."] if here else []),
                     "link": None if here else {"url": address(one["number"]), "words": f"Read version {one['number']}"}})
    return rows


def _views(organism_uuid, owner, reader, circle, cut, key):
    if reader is None:
        return None
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            if circle is None:
                cursor.execute("SELECT public.circle_lo_office(%s,%s,%s,%s) IS NOT NULL",
                               (owner, reader, cut, cut))
            else:
                cursor.execute(f"""
                    WITH places AS ({LIVE_PLACES})
                    SELECT EXISTS (SELECT FROM places
                                    WHERE circle_id=%(circle)s AND identity_id=%(reader)s)
                """, dict(lo=organism_uuid, at=cut, known=cut, circle=circle, reader=reader))
            if cursor.fetchone()[0]:
                return models.LibraryDocumentViewCount.objects.filter(
                    document__document_key=key,
                ).values_list("views", flat=True).first() or 0
    except Error:
        _log.warning("The Library could not read the view count.")
    return None


def _home_page(admitted, query, owner, cut):
    rows = admitted.values("document_key", "title", "author_credit", "published_at",
                           circle_id=F("resource__document__owning_circle_id"))
    page = page_list(list(rows), query, page_key="page", size_key="size", anchor="documents", label="documents")
    page["last"] = page["start"] + len(page["rows"])
    circles = models.Circle.objects.in_bulk({row["circle_id"] for row in page["rows"] if row["circle_id"]})
    labels = {pk: _record_names.full_name_and_short_label(owner_id=owner, cut=cut, circle=circle)[1]
              for pk, circle in circles.items()}
    for row in page["rows"]:
        row["circle_label"] = labels.get(row["circle_id"])
    return page


# The publication records its publisher by reference (actor_id). The name is read here, when it
# is shown, through person_names (captures TL7 and TO10).
_PUBLICATION_FACTS = """
            SELECT claim.declaration_kind, """ + shown_name_sql("publication.actor_id") + """
              FROM public.core_libdocumentauthorclaim claim
              JOIN public.core_libdocumentpublicationfact publication USING (version_id)
             WHERE claim.version_id=%s AND publication.kind='PUBLICATION'
        """


def _page_facts(row, credential, owner, organism_uuid, reader, cut, circle_id, root):
    row["organisation_name"], row["organisation_short_label"] = _record_names.full_name_and_short_label(owner_id=owner, cut=cut)
    row["organisation_uuid"] = organism_uuid
    row["member"] = reader is not None
    row["public_root"] = root
    with connection.cursor() as cursor:
        cursor.execute(_PUBLICATION_FACTS, [row.pop("version_id")])
        kind, added_by = cursor.fetchone()
    row["shared_work"] = kind == "SHARED"
    if row["shared_work"]:
        row["added_by"] = added_by
    if circle_id is None:
        return
    circle = models.Circle.objects.get(pk=circle_id, parent_organism_id=owner)
    _, row["circle_label"] = _record_names.full_name_and_short_label(owner_id=owner, cut=cut, circle=circle)
    if reader is None:
        return
    if root:
        try:
            member_navigation.member_navigation(credential=credential, organism_uuid=organism_uuid,
                                                circle_uuid=circle.circle_uuid, include_offices=False)
        except member_navigation.NavigationUnavailable:
            return
    row["circle_uuid"] = circle.circle_uuid


def _read(credential, organism_uuid, key, number, query, page, topic=False):
    # Locate the lock by immutable home. No document details leave this step.
    homes = models.LivingOrganism.objects.all()
    if organism_uuid is not None:
        homes = homes.filter(organism_id=organism_uuid)
    if key is not None:
        homes = homes.filter(library_documents__document_key=key)
    home = homes.values_list("pk", "organism_id", "platform_root").first()
    if home is None:
        return _refuse("No matching organisation or document address.")
    owner, organism_uuid, root = home
    reader = None
    if (isinstance(credential, User) and credential.pk and credential.is_active
            and credential._state.db == "default"):
        try:
            actor, locked_owner, cut, _ = member_navigation._admitted_scope(credential, organism_uuid)
        except member_navigation.NavigationUnavailable:
            if not root:
                return _refuse("The reader has no current membership here.")
        else:
            if locked_owner != owner:
                return _refuse("The membership belongs to another organisation.")
            reader = actor.pk
    if reader is None:
        if not root:
            return _refuse("An active sign-in is required for this Library.")
        cut = database_now()

    admitted = _admitted(owner, root, reader, cut, key, number)
    off_list = []
    if key is None:
        admitted = admitted.annotate(off_list=Func(F("resource_id"), function="public.lib_document_off_list",
                                                   output_field=BooleanField()))
        if query is not None and reader is not None:
            held = admitted.filter(off_list=True).annotate(
                listing_holder=Func(F("resource_id"), Value(reader), Value(cut),
                                    function="public.lib_document_listing_holder", output_field=BooleanField()))
            off_list = list(held.filter(listing_holder=True).values("document_key", "title"))
        admitted = admitted.filter(off_list=False)
    fields = ("document_key", "title", "author_credit", "source", "published_at", "version_number")
    audience = "Public" if root and reader is None else "Members only"
    if key is None and query is not None:
        name, short = _record_names.full_name_and_short_label(owner_id=owner, cut=cut)
        return {"organisation": {"organism_uuid": organism_uuid, "full_name": name, "short_label": short},
                "public_root": root, "member": reader is not None, "paging": _home_page(admitted, query, owner, cut),
                "off_list": off_list,
                "may_add": may_add_document(credential=credential, organism_uuid=organism_uuid, root=root)}
    if key is None:
        rows = tuple(dict(row, audience=audience) for row in admitted.values(*fields))
        return {"rows": rows, "total": len(rows)}

    page_fields = {}
    if page:
        fields += ("version_id",)
        source = "version__document_detail__source_version"
        page_fields = {"source_key": F(source + "__document_detail__document__document_key"),
                       "source_number": Func(F(source), function="public.lib_document_publication_number", output_field=IntegerField())}
    details = admitted.values(*fields, "resource_id", content=F("version__content"), grammar=F("version__document_detail__grammar"),
                              circle=F("resource__document__owning_circle_id"), **page_fields)
    row = find_document(key, admitted=details)
    if row is None:
        return _refuse("No visible complete publication at this address or the lookup failed.")
    listing = library_document_listing.status(row.pop("resource_id"), reader, cut)
    if not listing["listed"] and not listing["holder"]:
        if topic:
            return dict(title=row["title"], version_number=row["version_number"])
        return dict(off_list=True, member=reader is not None) if page else None
    if page:
        row["listing"] = listing
    circle = row.pop("circle")
    if page:
        _page_facts(row, credential, owner, organism_uuid, reader, cut, circle, root)
        with connection.cursor() as cursor:
            cursor.execute(_EDITIONS, (owner, root, reader, cut, key, None))
            row["editions"] = edition_rows([pk for pk, in cursor.fetchall()])
    views = _views(organism_uuid, owner, reader, circle, cut, key)
    if views is not None:
        row["views"] = views
    return dict(row, audience=audience)


def _lookup(credential, organism_uuid, key, number, query=None, page=False, topic=False):
    try:
        with transaction.atomic():
            return _read(credential, organism_uuid, key, number, query, page, topic)
    except (Error, library_documents.DocumentRefused):
        return _refuse("The database could not finish the Library read.")


def list_documents(*, organism_uuid, credential=None):
    """Return the reader's admitted documents and their count, or None if the Library is unavailable."""
    if type(organism_uuid) is not UUID:
        return _refuse("The organisation address is missing or invalid.")
    return _lookup(credential, organism_uuid, None, None)


def library_home(*, organism_uuid, credential, query):
    if type(organism_uuid) is not UUID or query is None:
        return _refuse("The Library address or page request is missing or invalid.")
    return _lookup(credential, organism_uuid, None, None, query)


def _choice_address(name, **kwargs):
    address = reverse(name, kwargs=kwargs)
    match = resolve(address)
    if (match.view_name != name or match.args or match.kwargs.keys() != kwargs.keys()
            or any(str(match.kwargs[key]) != str(value) for key, value in kwargs.items())):
        raise NoReverseMatch
    return address


def document_link_choices(*, credential, organism_uuid, public, search="", query=None, glossary_available=False,
                          selected_key=None, library="", include_libraries=False):
    """Page the writer's latest admitted document links and offer the Glossary when available."""
    if (not isinstance(credential, User) or not credential.pk or not credential.is_active
            or credential._state.db != "default" or type(organism_uuid) is not UUID
            or type(public) is not bool or not isinstance(search, str)
            or (selected_key is not None and type(selected_key) is not UUID)):
        return _refuse("The document picker has no valid writer or context.")
    term = search.strip().casefold()
    paging = {key: str(query[key]) for key in ("page", "size") if query is not None and key in query}
    try:
        with transaction.atomic():
            from core.demonstration import private_ids
            homes = models.LivingOrganism.objects.exclude(pk__in=private_ids(closed=True)).filter(
                Q(organism_id=organism_uuid) | Q(platform_root=True),
            ).order_by("platform_root").values_list("organism_id", "pk", "platform_root")
            libraries = {key: (owner, root) for key, owner, root in homes}
            if organism_uuid not in libraries:
                return _refuse("The document picker cannot open this Library.")
            if libraries[organism_uuid][1]:
                _lock_actor(database_alias="default", credential=credential,
                            unavailable=member_navigation.NavigationUnavailable)
            elif public:
                member_navigation._admitted_scope(credential, organism_uuid)

            choices = []
            available = []
            for key, (owner, root) in libraries.items():
                if public and not root:
                    continue
                listing = list_documents(organism_uuid=key, credential=None if root else credential)
                if listing is None:
                    return None
                matching = [row for row in listing["rows"]
                            if (selected_key is None or row["document_key"] == selected_key)
                            and term in row["title"].casefold()]
                if matching or (include_libraries and listing["rows"]):
                    name, _ = _record_names.full_name_and_short_label(owner_id=owner, cut=database_now())
                    family = "root" if root else "host"
                    if include_libraries:
                        available.append({"value": family, "name": name})
                    if not library or library == family:
                        choices.extend((row, name) for row in matching)

            choices.sort(key=lambda item: item[0]["document_key"])
            choices.sort(key=lambda item: item[0]["published_at"], reverse=True)
            page = page_list(choices, paging, page_key="page", size_key="size",
                             anchor="document-choices", label="Library documents")
            page["rows"] = tuple(
                dict(title=row["title"], organisation=name, author_credit=row["author_credit"],
                     published_at=row["published_at"],
                     address=_choice_address("library_document", document_key=row["document_key"]))
                for row, name in page["rows"]
            )
            if include_libraries:
                page["libraries"] = available
            page["glossary"] = (dict(title="Glossary", address=_choice_address("glossary"))
                                if glossary_available is True else None)
            return page
    except (Error, member_navigation.NavigationUnavailable, NoReverseMatch, Resolver404):
        return _refuse("The document picker cannot return these choices.")


def read_document(*, document_key, credential=None, version_number=None, organism_uuid=None, for_page=False, for_topic=False):
    """Return the latest or requested published version by key, or None if unavailable to the reader."""
    if type(document_key) is not UUID or (organism_uuid is not None and type(organism_uuid) is not UUID):
        return _refuse("The document or organisation address is missing or invalid.")
    if version_number is not None and (type(version_number) is not int or not 1 <= version_number <= 2147483647):
        return _refuse("The version number is invalid.")
    return _lookup(credential, organism_uuid, document_key, version_number, page=for_page, topic=for_topic)


def count_completed_view(document_key):
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.core_librarydocumentviewcount AS counter (document_id, views)
                SELECT resource_id, 1 FROM public.core_librarydocument WHERE document_key = %s
                ON CONFLICT (document_id) DO UPDATE SET views = counter.views + 1
            """, [document_key])
    except Error:
        _log.warning("The Library could not count the completed view.")


def unavailable_response(request):
    """Return the same private, non-storable 404 for every refusal, with no body for HEAD."""
    response = HttpResponse(b"" if request.method == "HEAD" else _NEUTRAL,
                            status=404, content_type="text/plain; charset=utf-8")
    response["Content-Length"] = str(len(_NEUTRAL))
    response["Cache-Control"] = "private, no-store"
    return response


def admitted_document_links(targets, *, credential=None, listed_only=False):
    """Return the readable document key and version pairs in one batch without loading their text."""
    if not targets:
        return set()
    keys, numbers = zip(*targets)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            reader = None
            owners = []
            if (isinstance(credential, User) and credential.pk and credential.is_active
                    and credential._state.db == "default"):
                try:
                    actor = _lock_actor(database_alias="default", credential=credential,
                                        unavailable=member_navigation.NavigationUnavailable)
                except member_navigation.NavigationUnavailable:
                    pass
                else:
                    reader = actor.pk
                    from core.demonstration import private_ids
                    homes = models.LivingOrganism.objects.exclude(pk__in=private_ids(closed=True)).filter(
                        library_documents__document_key__in=keys, platform_root=False,
                        pk__in=models.OrganismMembership.objects.filter(identity=actor).values("living_organism_id"),
                    ).order_by("organism_id").values_list("pk", "organism_id").distinct()
                    if homes:
                        owners, uuids = zip(*homes)
                        owners = list(owners)
                        if not _draft_snapshot.active():
                            cursor.execute("SELECT public.s015_lock_organisms(%s::uuid[])", [list(uuids)])
            cursor.execute(_LINKS + (" AND NOT public.lib_document_off_list(h.resource_id)" if listed_only else ""),
                           [reader, database_now(), list(keys), list(numbers), owners])
            return set(cursor.fetchall())
    except Error:
        _log.warning("The Library could not check linked documents.")
        return set()
