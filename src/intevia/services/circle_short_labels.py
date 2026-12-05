"""Short-label checks within the existing locked Circle birth transaction."""

import re
from unicodedata import normalize

from django.db import connections

from core import models
from src.intevia.services._record_names import _CIRCLE_NAMES, full_name_and_short_label
from src.intevia.services.circle_birth_messages import BirthRefused, FIXED_CLASH
from src.intevia.services.circle_participation import CircleAccessRefused


def _parts(name):
    parts = re.findall(r"[^\W_]+(?:-[^\W_]+)*", normalize("NFC", name))
    if parts and parts[0].casefold() in {"the", "a", "an"}:
        parts.pop(0)
    return parts


def initial_suggestion(name):
    parts = _parts(name)
    if not parts:
        return ""
    suggestion = parts[0][:14].rstrip("-")
    if suggestion.partition("-")[0].casefold() == "care" or "intevia" in suggestion.casefold():
        return ""
    return suggestion


def _options(name, label, size):
    parts = _parts(name)
    stem = label
    if parts and parts[0][:14].rstrip("-").casefold() == label.casefold():
        stem = parts.pop(0)[:14].rstrip("-")
    extra = next((p for p in parts if p.casefold() != label.casefold()), None)
    if extra:
        left = stem[:12].rstrip("-")
        yield left + "-" + extra[:13 - len(left)].rstrip("-")
    for number in range(2, size + 3):
        tail = "-" + str(number)
        yield stem[:14 - len(tail)].rstrip("-") + tail


def _match(alias, owner, label):
    with connections[alias].cursor() as cur:
        cur.execute("""
            SELECT anchor_id FROM public.u4_label_holders(%s)
             WHERE held_label COLLATE public.u4_label_ci = %s
             ORDER BY anchor_id LIMIT 2
        """, [owner, label])
        return cur.fetchall()


def check_fixed(alias, lo, kind):
    if _match(alias, lo.pk, _CIRCLE_NAMES[kind][1]):
        raise CircleAccessRefused(FIXED_CLASH)


def check(alias, lo, at, name, label):
    if not label or not label.strip():
        raise BirthRefused("R41")
    if len(label) > 14:
        raise BirthRefused("R44")
    if any(c.isspace() for c in label):
        raise BirthRefused("R42")
    if "\x00" in label:
        raise BirthRefused("R43")
    with connections[alias].cursor() as cur:
        cur.execute("SELECT * FROM public.u4_label_rules(%s,%s,%s,%s,%s)",
                    [lo.pk, name, label, at, at])
        valid, blocked_name, blocked_label = cur.fetchone()
    if blocked_name or blocked_label:
        raise BirthRefused("R49" if blocked_name and blocked_label
                           else "R46" if blocked_name else "R45")
    if not valid:
        raise BirthRefused("R43")
    if _match(alias, lo.pk, label):
        clash(alias, lo, at, name, label)


def clash(alias, lo, at, name, label):
    # The unrestricted check yields keys only. Require an unambiguous,
    # admitted opening and visible description before returning any name.
    matches = _match(alias, lo.pk, label)
    if alias != "default" or len(matches) != 1:
        raise BirthRefused("R63")
    pk = matches[0][0]
    opening = models.CircleStateEvent.objects.filter(
        circle_id=pk, circle__parent_organism_id=lo.pk, sequence=1,
        received_at__lte=at, effective_at__lte=at, recorded_at__lte=at,
    ).select_related("circle").first()
    if opening is None:
        raise BirthRefused("R63")
    circle = opening.circle
    if circle.kind == "GENERIC" and not models.CircleBirthDescription.objects.filter(
        circle=circle, birth_event=opening, effective_at__lte=at, recorded_at__lte=at,
    ).exists():
        raise BirthRefused("R63")
    full, _ = full_name_and_short_label(owner_id=lo.pk, circle=circle, cut=at)
    with connections[alias].cursor() as cur:
        cur.execute("SELECT public.s015_fold_effective_state('core_circle',%s,%s,%s)",
                    [pk, at, at])
        state, = cur.fetchone()
        if state not in models.Circle.State.values:
            raise BirthRefused("R63")
        # Bound alternatives by the actual namespace, not a subscription cap.
        cur.execute("SELECT count(*) FROM public.core_circle WHERE parent_organism_id=%s", [lo.pk])
        options = list(_options(name, label, cur.fetchone()[0]))
        cur.execute("""
            WITH occupied AS MATERIALIZED (
                SELECT held_label COLLATE public.u4_label_ci AS taken
                  FROM public.u4_label_holders(%s) WHERE held_label IS NOT NULL
            )
            SELECT opt.proposal
              FROM unnest(%s::text[]) WITH ORDINALITY AS opt(proposal, pos)
              CROSS JOIN LATERAL public.u4_label_rules(%s,%s,opt.proposal,%s,%s) AS rule
             WHERE rule.valid_shape AND NOT rule.blocked_label AND NOT rule.blocked_name
               AND NOT EXISTS (SELECT FROM occupied WHERE taken = opt.proposal COLLATE public.u4_label_ci)
             ORDER BY opt.pos LIMIT 1
        """, [lo.pk, options, lo.pk, name, at, at])
        row = cur.fetchone()
    if not row:
        raise BirthRefused("R63")
    code = "R55" if state in {"DORMANT", "SUSPENDED", "CLOSED"} else "R53"
    raise BirthRefused(code, label=label, full=full, suggestion=row[0])
