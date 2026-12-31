from dataclasses import dataclass

from src.intevia.services import discussion, member_navigation


@dataclass(frozen=True)
class Whole:
    parent_organism_id: int
    pk = None
    circle_uuid = None


def coordinator(owner, actor, at):
    return bool(discussion._rows("""
        SELECT 1 WHERE public.disc_member_state(%s,%s,%s)='ACTIVE'
        AND public.disc_office(%s,NULL,%s,%s) IS NOT NULL
    """, [owner, actor, at, owner, actor, at]))


def audience(at, owner=None, person=None):
    return discussion._rows("""
        SELECT m.identity_id AS person, m.living_organism_id AS owner
        FROM public.core_organismmembership m
        WHERE (%(owner)s::bigint IS NULL OR m.living_organism_id=%(owner)s)
          AND (%(person)s::bigint IS NULL OR m.identity_id=%(person)s)
          AND public.disc_member_state(m.living_organism_id,m.identity_id,%(at)s)='ACTIVE'
          AND public.s015_fold_effective_state('core_livingorganism',m.living_organism_id,%(at)s,%(at)s)='ACTIVE'
    """, dict(owner=owner, person=person, at=at))


def admit(actor, owner, at):
    people = {r["person"] for r in audience(at, owner=owner)}
    if actor.pk not in people:
        raise member_navigation.NavigationUnavailable()
    return actor, Whole(owner), at, people, coordinator(owner, actor.pk, at)
