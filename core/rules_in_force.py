"""Current ordinary Discussion rules. A particular ballot has its own frozen rules."""
import json

from django.db import transaction

from core import essential_answers, models, outside_meeting, voting_rules as voting
from core.founding import constitution_import, constitution_words
from src.intevia.services import discussion, person_names, voting_policy


UNKNOWN = "INTEVIA cannot say"
LABELS = dict(voting.LABELS, members="Are there voting members besides the trustees?",
              participates="Does an abstention count as taking part?",
              outside=outside_meeting.QUESTION, tie="If the votes are equal", lasts=voting.LASTS)
FIELDS = {**voting.COUNTED, "tie": ("tie",), "lasts": ("vote_days",)}
PARTS = {"CQPT": "take_part", "CQPT_SHARE": "take_part", "CQT": "carried",
         "BASE": "base", "ABSTENTION": "abstain", "TIE": "tie"}


def _entry(body, line, value, words, *, check=None, source="unknown", clauses=(), choices=()):
    return dict(body=body, line=line, label=LABELS[line], value=value, words=words,
                clauses=list(clauses), choices=list(choices), source=source,
                check=check.pk if check else None, by=check.checked_by_id if check else None,
                at=check.checked_at.isoformat() if check and check.checked_at else None,
                confirmed=False, confirmed_at=None)


def _settings(lo):
    row = discussion._rows("""
        SELECT public.cq_settings(%s)::text AS held, public.intevia_clock_statement() AS cut,
               (SELECT act_uuid FROM public.core_cqact WHERE organism_id=%s AND operation='SETTINGS'
                ORDER BY ordinal DESC LIMIT 1) AS version""", [lo.pk, lo.pk])[0]
    return json.loads(row["held"]), row["cut"], row["version"]


def _named(lo, version):
    if not version:
        return {}
    rows = discussion._rows("""
        SELECT DISTINCT ON (k) k AS field, a.actor_id, a.effective_at, a.ordinal,
               a.authority_source->>'kind' AS kind, a.act_uuid
        FROM public.core_cqact last_act JOIN public.core_cqact a
          ON a.organism_id=last_act.organism_id AND a.ordinal<=last_act.ordinal
        CROSS JOIN LATERAL jsonb_object_keys(a.request->'changes') k
        WHERE last_act.act_uuid=%s AND a.organism_id=%s AND a.operation='SETTINGS'
        ORDER BY k,a.ordinal DESC""", [version, lo.pk])
    return {row["field"]: row for row in rows}


def _effective(lo, held, cut, body, circle):
    # A Discussion board need not have been created yet. Resolve the two scopes
    # cq_applicable uses for an ordinary vote, in original provision order.
    scope = str(circle) if body == "BOARD" else "LO"
    laws = [law for law in held.get("provisions", []) if law["stage"] == "VOTE"
            and law["decision"] == "ALL_DECISIONS" and law["body"] in ("ALL_BOARDS", scope)]
    if laws and not discussion._rows("""
            SELECT bool_and(public.cq_law_current(%s,x,%s)) AS current
              FROM jsonb_array_elements(%s::jsonb) x""", [lo.organism_id, cut, json.dumps(laws)])[0]["current"]:
        return None, laws
    rules = {k: v for k, v in held.items() if k != "provisions"}
    rules["applied_provisions"] = laws
    for law in laws:
        rules.update(law["value"])
    if body == "BOARD":
        rules = json.loads(discussion._rows(
            "SELECT public.cq_board_rules(%s,%s::jsonb,%s)::text AS actual",
            [lo.pk, json.dumps(rules), cut])[0]["actual"])
    return rules, laws


def _choices(copy):
    result = {}
    for choice in models.VotingRuleChoice.objects.filter(fact__reading=copy).select_related("fact").order_by("pk"):
        for key in ("whose", "rounding"):
            value = getattr(choice, key)
            if value:
                at = getattr(choice, key + "_at")
                result.setdefault(choice.fact.clause_id, []).append(dict(
                    fact=choice.pk, kind=key, value=value, rule=choice.fact.key,
                    by=None if getattr(choice, key + "_unnamed") else getattr(choice, key + "_by_id"),
                    at=at.isoformat() if at else None))
    return result


def _citation(row):
    return [dict(id=row.clause_id, number=row.clause_number, words=row.clause_words)] if row.clause_number else []


def _describe(body, line, rules):
    if line == "tie":
        return "The motion does not carry. Nobody has a casting vote" if rules["tie"] == "NOT_QUALIFIED" else UNKNOWN
    if line == "lasts":
        return voting.lasts_words(rules["vote_days"])
    if line == "take_part":
        text = voting.discussion_minimum(rules, voting.WHO[body])
        if not rules.get("waive_minimum"):
            text = text.rstrip(".") + ", with at least three taking part"
        if body == "BOARD" and rules.get("quorum_share_denominator"):
            text = text.replace("of them", "of all trustees in office at the close")
        return text
    if body == "BOARD" and line == "base" and rules["threshold_base"] == "ELIGIBLE":
        return "All trustees in office when the vote closes"
    return voting.words(rules, voting.WHO[body])[line]


def _counted(body, line, rules, laws, named, checks, extras, choices, binding):
    if not rules:
        return _entry(body, line, None, UNKNOWN)
    value = {key: rules.get(key) for key in FIELDS[line]}
    if line == "take_part":
        value["waive_minimum"] = bool(rules.get("waive_minimum"))
    words = _describe(body, line, rules)
    applied = [law for law in laws if PARTS.get(law["setting"]) == line]
    row = extras if line == "abstain" else checks.get((body, "carried" if line == "base" else line))
    if line in ("lasts", "tie"):
        row = None
    unknown = _entry(body, line, value, words)
    if applied:
        unknown["clauses"] = [dict(number=law["provision"], words="", binding=law["binding"],
                                   version=law["version"]) for law in applied]
        if not row or not row.clause_id or any(
                law["binding"] != binding or law["provision"] != row.clause_number for law in applied):
            return unknown
    elif row and row.clause_id:
        return unknown
    written = [named[k] for k in FIELDS[line] if k in named]
    if row:
        if written and not applied and row.checked_at and any(
                a["effective_at"] > row.checked_at and a["kind"] == "CQ_RESULT" for a in written):
            return unknown
        if line == "abstain":
            if (row.rule.get("abstain") not in ("YES", "NO") or
                    rules["abstention"] != (row.rule["abstain"] == "YES")):
                return unknown
        else:
            expected = dict(row.rule)
            if body == "BOARD" and not row.clause_id and expected == voting.usual_rule(row.line):
                # The checking card shows these two defaults beside the usual-rule marker.
                if line == "base" and "threshold_base" not in named and rules["threshold_base"] == "ELIGIBLE":
                    expected["threshold_base"] = "ELIGIBLE"
                if line == "take_part" and "quorum_form" not in named and rules["quorum_form"] == "NO_FLOOR":
                    expected.update(quorum_form="NO_FLOOR", quorum_value=None)
            if FIELDS[line][0] not in expected or line in voting.rules_differ(expected, rules):
                return unknown
        citations = _citation(row)
        if applied:
            citations[0].update(binding=binding, version=applied[0]["version"])
        related = [c for c in choices.get(row.clause_id, [])
                   if c["rule"] == ("quorum" if line == "take_part" else "majority")]
        source = "check" if row.pk else "correction"
        if not citations and line != "abstain":
            source = "usual" if row.rule == voting.usual_rule(row.line) and not written else "choice"
        return _entry(body, line, value, words, check=row, source=source, clauses=citations, choices=related)
    if written:
        if len({r["ordinal"] for r in written}) != 1:
            return unknown
        owner = written[0]
        vote = owner["kind"] == "CQ_RESULT"
        unknown.update(source="vote" if vote else "setting", by=None if vote else owner["actor_id"],
                       at=owner["effective_at"].isoformat(), act=str(owner["act_uuid"]))
    elif line in ("lasts", "tie") or not checks:
        unknown["source"] = "default"
    return unknown


def _entry_of_policy(line, rules, policy):
    value = {key: rules.get(key) for key in FIELDS[line]}
    if line == "take_part":
        value["waive_minimum"] = bool(rules.get("waive_minimum"))
    return dict(_entry("BOARD", line, value, _describe("BOARD", line, rules), source="policy"), at=policy["adopted_at"])


def _extras(lo, copy):
    outside = outside_meeting.latest(lo.organism_id)
    row = essential_answers.latest(lo)
    if not copy or not row or row.rule.get("copy") != copy.pk:
        row = None
    answers = row.rule if row else {}
    clauses = {c.pk: dict(id=c.pk, number=c.number, words=c.words)
               for c in copy.clauses.filter(left_out_note="")} if copy else {}
    sources = {key: [clauses[i] for i in ids if i in clauses] for key, ids in answers.get("sources", {}).items()}
    answer = outside.rule.get("answer") if outside else None
    lines = [_entry("BOARD", "outside", answer, dict(outside_meeting.OPTIONS).get(answer, UNKNOWN),
                    check=outside, source="check" if outside else "unknown", clauses=_citation(outside) if outside else [])]
    sources["where"] = [dict(clauses[one["source"]], where=one.get("where")) for one in answers.get("casting", [])
                        if one.get("source") in clauses]
    members = answers.get("members")
    lines.append(_entry("BOARD", "members", members, essential_answers.CHOICES.get(members, UNKNOWN),
                        check=row, source="check" if row else "unknown", clauses=sources.get("members", [])))
    return row, lines, sources


def _lines(lo, held, cut, version):
    circle = models.Circle.objects.filter(parent_organism=lo, kind="GOVERNANCE").values_list("circle_uuid", flat=True).first()
    copy = constitution_import.approved(lo)
    checks, choices = voting.checked(lo), _choices(copy) if copy else {}
    named = _named(lo, version)
    binding = str(constitution_words.names(lo.organism_id)["binding"])
    extras, lines, sources = _extras(lo, copy) if circle else (None, [], {})
    for body in voting.bodies_of(lo):
        rules, laws = _effective(lo, held, cut, body, circle)
        # The Board's voting Policy is laid over its rules by the database's own step, and a clause stays above it (0650).
        policy = voting_policy.adopted(lo) if body == "BOARD" and rules and held.get("enabled") else None
        ruled = policy["rules"] if policy and policy["state"] == "IN_FORCE" else {}
        if ruled:
            rules = voting_policy.over(rules, laws, policy)
        by_policy = {line for line, fields in FIELDS.items() if fields[0] in ruled and not any(PARTS.get(law["setting"]) == line for law in laws)}
        for line in FIELDS:
            entry = (_entry_of_policy(line, rules, policy) if line in by_policy else
                     _counted(body, line, rules, laws, named, checks, extras, choices, binding))
            if line == "abstain":
                if entry["check"]:
                    entry["clauses"] = sources.get("abstain", [])
                lines.append(entry)
                # cq_count_decision includes every permitted abstention in v_present.
                permitted = rules and rules["abstention"]
                answer = extras and extras.rule["participates"]
                matched = extras if entry["check"] and (not permitted or answer == "YES") else None
                text = ("Yes" if permitted else "Not applicable because abstaining is not allowed") if rules else UNKNOWN
                participation = _entry(body, "participates", bool(permitted) if rules else None, text,
                                       check=matched, source="check" if matched else "unknown",
                                       clauses=sources.get("participates", []) if matched else [])
                if line in by_policy:
                    participation.update(source="policy", at=entry["at"])
                participation["answer"] = answer
                lines.append(participation)
            else:
                where = sources.get("where") if body == "BOARD" and line == "tie" else None
                if (where and rules and rules["tie"] == "NOT_QUALIFIED" and entry["source"] == "default"
                        and all(one["where"] in ("MEETING", "SILENT") for one in where)):
                    # The answer about a casting vote that names no meeting stands with the rule, its clause and its speaker.
                    said = ". ".join(f"The casting vote in clause {one['number']} holds at meetings only" if one["where"] == "MEETING"
                                     else f"Clause {one['number']} does not say where its casting vote holds" for one in where)
                    entry = _entry(body, line, entry["value"], f"{entry['words']} in Discussion. {said}", check=extras, source="check",
                                   clauses=[{key: one[key] for key in ("id", "number", "words")} for one in where])
                lines.append(entry)
    return lines


def at_meetings(lo):
    # The rules a Board meeting counts by, read beside the others where meetings are open (capture APC and row C1-2829).
    if not voting.meetings_open():
        return []
    from core import meeting_rules, meeting_rules_pages
    board = models.Circle.objects.filter(parent_organism=lo, kind="GOVERNANCE").first()
    if board is None:
        return []
    lines = []
    for key, rule in meeting_rules._current(board, meeting_rules.sources(lo)).items():
        clauses = {one["id"]: one for one in rule["evidence"]["source"]["clauses"]}
        checked = rule["confirmation"] if rule["agreement"] else None
        lines.append(dict(_entry_of_meeting(key, rule, meeting_rules_pages), check=None,
                          clauses=[dict(id=k, number=clauses[k]["number"], words=clauses[k]["words"])
                                   for k in dict.fromkeys(one["clause"] for one in rule["citations"])],
                          by=checked.coordinator_id if checked else None,
                          agreed_by=rule["agreement"].trustee_id if checked else None,
                          at=checked.recorded.isoformat() if checked else None))
    return lines


def _entry_of_meeting(key, rule, pages):
    return dict(body="MEETING", line=key, label=pages.LABELS[key], value=rule["value"], words=pages._words(key, rule["value"]),
                choices=[], source="meeting", confirmed=False, confirmed_at=None)


def same(now, line):
    # Who checked a meeting's rule may come after the asking. The rule itself, its words and its clauses may not change.
    if now and line["body"] == "MEETING":
        return all(now[key] == line[key] for key in ("value", "words", "clauses"))
    return now == line


def speakers(lines):
    ids = [entry["by"] for entry in lines] + [entry["agreed_by"] for entry in lines if entry.get("agreed_by")]
    ids.extend(c["by"] for entry in lines for c in entry["choices"])
    return person_names.shown_names(ids)


@transaction.atomic
def read(lo):
    held, cut, version = _settings(lo)
    lines = _lines(lo, held, cut, version)
    if version != _settings(lo)[2]:
        return [_entry(r["body"], r["line"], None, UNKNOWN) for r in lines]
    _confirmations(lo, lines)
    return lines


def named(entry):
    return {key: value for key, value in entry.items() if key not in ("confirmed", "confirmed_at")}


def _confirmations(lo, lines):
    from core import board_confirmation
    copies = models.BoardConfirmationItem.objects.filter(
        living_organism=lo, resource__resource_id=constitution_words.names(lo.organism_id)["reference"])
    items = list(models.RuleCheckItem.objects.filter(
        living_organism=lo, thread_uuid__in=copies.values("thread_uuid")))
    if not items:
        return
    # A vote on an earlier copy does not speak for a later one, even where a usual rule names no clause of either.
    copy = constitution_import.approved(lo)
    items = [item for item in items if copy is None or item.at >= copy.approved_at]
    threads = {item.thread_uuid for item in items}
    carried = {r["thread"]: r["result"]["at"] for r in board_confirmation.rounds_of(list(threads))
               if r["result"] and r["result"]["carried"] and not r["altered"]}
    current = {(line["body"], line["line"]): line for line in lines}
    for item in items:
        line = current.get((item.body, item.line))
        if (item.thread_uuid in carried and line and line["source"] != "unknown"
                and item.check_row_id == line["check"] and item.as_named == named(line)):
            line.update(confirmed=True, confirmed_at=carried[item.thread_uuid])
