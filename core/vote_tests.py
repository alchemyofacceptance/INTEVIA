"""The words for the tests a vote is decided by: presentation only, no voting decision.

One set of sentence builders (HG captures AT, AX2 and AY of 24 Nov 2026) serves the result page
("How this result was reached") and the Topic while voting is open ("How this vote will be
decided"), so the rule a member reads before the vote and the test they read after it are worded
alike.

Every sentence is built from what the vote recorded and never from today's settings: ``count`` is
the result's own stored count (``public.cq_count_decision``, migration 0075) and ``rule`` is the
rule the ballot fixed when voting opened (the ballot act's ``facts->'rules'``). Nothing is decided
here: the result's ``kind`` says which test failed, and these builders only word it.
"""

import re

from src.intevia.services.decision_words import empty_vote

# The shared chips: INTEVIA's answer chips in the kinds the stylesheet already has.
MET = {"state": "met", "key": "consented", "symbol": "✓", "label": "Met"}
NOT_MET = {"state": "not_met", "key": "declined", "symbol": "✕", "label": "Not met"}
NOT_TESTED = {"state": "not_tested", "key": "pending", "symbol": "—", "label": "Not tested"}
NEEDED = {"state": "needed", "key": "pending", "symbol": "", "label": "Needed"}

FEWER_THAN_THREE = "NO_DECISION_FEWER_THAN_THREE"
INSUFFICIENT = "NOT_QUALIFIED_INSUFFICIENT_PARTICIPATION"
TIE = "NOT_QUALIFIED_TIE"
CARRIED = "QUALIFIED"
NOT_CARRIED = "NOT_QUALIFIED_VOTE"
# The results of an ordinary counted ballot. Any other kind (a result with no ballot, an election's
# changed slate) has no test summary and keeps its own outcome sentence.
COUNTED_KINDS = (CARRIED, NOT_CARRIED, TIE, INSUFFICIENT, FEWER_THAN_THREE)

_FRACTIONS = {(1, 2): "half", (1, 3): "one third", (2, 3): "two thirds", (1, 4): "one quarter",
              (3, 4): "three quarters", (2, 5): "two fifths", (3, 5): "three fifths", (4, 5): "four fifths"}


def outcome_word(kind):
    """The Outcome row's word for a counted ballot (capture AT2), or None for any other result."""
    if kind not in COUNTED_KINDS:
        return None
    return {CARRIED: "Carried", NOT_CARRIED: "Not carried", TIE: "Not carried"}.get(kind, "No decision")


def _row(chip, text):
    return {**chip, "text": text}


def _abstentions(count):
    """", including 1 abstention" after "took part", only where abstentions exist (capture AX2)."""
    number = count.get("abstained") or 0
    if not number:
        return ""
    return f", including {number} abstention{'' if number == 1 else 's'}"


def participation_sentence(count, label="Board members"):
    """How many took part and how many were required, from the result's own count."""
    required = count["required"]
    if "board_total" in count:
        verb = "was" if required == 1 else "were"
        return f"{count['participated']} took part{_abstentions(count)} and {required} {verb} needed."
    needed = ("No minimum was required." if required == 0
              else f"{required} {'was' if required == 1 else 'were'} required.")
    return f"{count['participated']} of {count['eligible']} eligible {label} took part{_abstentions(count)}. {needed}"


def _fraction(rule):
    pair = (rule.get("numerator"), rule.get("denominator"))
    return _FRACTIONS.get(pair, f"{pair[0]}/{pair[1]}")


def _base_words(rule):
    """What the threshold is measured against, as the ballot's rule fixed it."""
    return {"ELIGIBLE": "eligible members", "PARTICIPANTS": "the answers"}.get(
        rule.get("threshold_base"), "the For and Against answers")


def _abstention_note(count, rule):
    """Say that abstentions were left out of the majority's base, only where that is so."""
    number = count.get("abstained") or 0
    if not number or rule.get("threshold_base") in ("ELIGIBLE", "PARTICIPANTS"):
        return ""
    return (" The abstention counted towards participation only." if number == 1
            else f" The {number} abstentions counted towards participation only.")


def _majority_sentence(count, rule, carried):
    """The threshold test's sentence for a ballot whose threshold was applied.

    ``carried`` is the stored outcome. A fraction that was not reached is never said to have been
    reached (HG capture BK of 25 Nov 2026, BK2; GPT Astra's posts-box part 2 review, P2-1): the failed
    sentence gives the count first, then what was required.
    """
    yes, base = count["qualified"], count.get("qualification_denominator")
    if base is None:
        base = yes + count["not_qualified"]
    note = _abstention_note(count, rule)
    of_what = {"ELIGIBLE": "eligible members", "PARTICIPANTS": "answers"}.get(
        rule.get("threshold_base"), "For and Against answers")
    if rule.get("threshold") == "FRACTION":
        if not carried:
            return f"{yes} of {base} {of_what} were For. At least {_fraction(rule)} were required.{note}"
        return f"At least {_fraction(rule)} of {_base_words(rule)} were For: {yes} of {base}.{note}"
    return f"Majority: {yes} of the {base} {of_what} were For. More than half was required.{note}"


def _untested(rule, because):
    name = f"At least {_fraction(rule)} of {_base_words(rule)}" if rule.get("threshold") == "FRACTION" else "Majority"
    return _row(NOT_TESTED, f"{name}: not tested, because {because}.")


def result_tests(count, rule, label="Board members"):
    """The rows of "How this result was reached", in the engine's order, or None where there is no summary.

    The engine tests that at least three members are eligible, then participation, then the
    threshold; once a test fails, a later one is "Not tested". There is no summary for a result
    that is not a counted ordinary ballot, or whose ballot's rule is not at hand.
    """
    kind = (count or {}).get("kind")
    if kind not in COUNTED_KINDS or not rule or "participated" not in count:
        return None
    if "board_total" in count and rule.get("total") == "SEATED_AT_CLOSE":
        return _board_result(count, rule)
    if kind == FEWER_THAN_THREE:
        left = count["eligible"]
        because = "fewer than three eligible members remained"
        return [_row(NOT_MET, f"At least three eligible members: {left} remained."),
                _row(NOT_TESTED, f"Participation: not tested, because {because}."),
                _untested(rule, because)]
    participation = f"Participation: {participation_sentence(count, label)}"
    if kind == INSUFFICIENT:
        return [_row(NOT_MET, participation), _untested(rule, "participation was not met")]
    if kind == TIE:
        tied = empty_vote(count) or f"The vote was tied, {count['qualified']} to {count['not_qualified']}. A tie is not carried."
        return [_row(MET, participation), _row(NOT_MET, tied + _abstention_note(count, rule))]
    carried = kind == CARRIED
    return [_row(MET, participation), _row(MET if carried else NOT_MET, _majority_sentence(count, rule, carried))]


def _tie_could_meet(rule):
    """Whether an even split would meet the stated share: a fraction of one half or lower."""
    numerator, denominator = rule.get("numerator"), rule.get("denominator")
    return bool(numerator and denominator) and 2 * numerator <= denominator


def vote_rule_rows(eligible, required, rule, label="Board members", *, board_total=None):
    """The rows of "How this vote will be decided" while voting is open (capture AY3), or None.

    ``rule`` is the rule the open ballot fixed and ``required`` the engine's own count of how many
    must take part. For ballots counted from all seated trustees the three-person floor
    belongs to the Board, even when only two trustees can answer.
    """
    if rule and rule.get("total") == "SEATED_AT_CLOSE" and required is not None:
        return _board_rows(rule, board_total, required) if board_total is not None else None
    if not rule or required is None or eligible is None or eligible < 3:
        return None
    if required == 0:
        participation = "Participation: no minimum is required."
    else:
        participation = (f"Participation: at least {required} of the {eligible} eligible {label} "
                         f"{'takes' if required == 1 else 'take'} part.")
    if rule.get("abstention"):
        participation += " Abstentions count towards taking part."
    if rule.get("threshold") == "FRACTION":
        threshold = f"At least {_fraction(rule)} of {_base_words(rule)} are For."
        if _tie_could_meet(rule):
            # The engine applies its tie rule before the fraction (capture BK2; Astra's P2-4).
            threshold += " A tie is not carried."
    else:
        threshold = f"Majority: more than half of {_base_words(rule)} are For."
    return [_row(NEEDED, participation), _row(NEEDED, threshold)]


def progress_line(answered, required):
    """How many have answered and how many more must, for the vote to count (capture AY3). Answers are only counted."""
    if answered == 0:
        so_far = "So far nobody has answered."
    else:
        so_far = f"So far {answered} {'has' if answered == 1 else 'have'} answered."
    more = required - answered
    if more <= 0:
        # HG capture BW of 25 Nov 2026, BW4: with no minimum and nobody answered, the line says only that.
        return so_far if answered == 0 else f"{so_far} Enough have taken part for the vote to count."
    if answered == 0:
        return f"{so_far} {more} {'is' if more == 1 else 'are'} needed for the vote to count."
    return f"{so_far} {more} more {'is' if more == 1 else 'are'} needed for the vote to count."


def board_open_words(ballot):
    """Show the current numbers without looking at anyone's choice or predicting the result."""
    from src.intevia.services.decision_words import trustee_lines, votes_needed

    total, eligible = ballot["board_total"], ballot["eligible"]
    rule, required, answered = ballot["rule"], ballot["required"], ballot["answered"]
    words = {"trustees": trustee_lines(total, eligible),
             "joining": "A trustee who joins during this vote counts in the total at the close but cannot vote on it."}
    if total < 3:
        words["warning"] = "A Board needs at least 3 trustees in office."
        return words
    fixed = rule["threshold_base"] == "ELIGIBLE"
    needed = votes_needed(rule, total) if fixed else None
    able = ("Nobody can vote" if not eligible else "Only 1 trustee can vote" if eligible == 1
            else f"Only {eligible} trustees can vote")
    if fixed and needed > eligible:
        votes = "vote for is" if needed == 1 else "votes for are"
        words["warning"] = f"{able}, but {needed} {votes} needed."
    elif required > eligible:
        words["warning"] = f"{able}, but {required} must take part."
    words["progress"] = (f"{answered} trustees have answered." if answered != 1 else "1 trustee has answered.")
    if not answered:
        words["progress"] = "Nobody currently eligible has answered." if eligible else "Nobody can vote now."
    more = required - answered
    if more > 0:
        words["remaining"] = f"{more} more must answer to meet the minimum."
    elif required:
        words["remaining"] = "The minimum number of trustees has taken part."
    return words


def _board_rows(rule, total, required):
    """Show a number for a fixed base and the actual rule when the base depends on future answers."""
    from src.intevia.services.decision_words import votes_needed

    if total < 3:
        return None
    if rule["threshold_base"] == "ELIGIBLE":
        needed = votes_needed(rule, total)
        if rule.get("constitution_confirmation"):
            threshold = f"All {total} trustees in office must vote for the proposal."
        else:
            threshold = f"{needed} of the {total} trustees must vote for the proposal."
    else:
        share = f"At least {_fraction(rule)}" if rule["threshold"] == "FRACTION" else "More than half"
        basis = "those who take part" if rule["threshold_base"] == "PARTICIPANTS" else "the votes cast"
        threshold = f"{share} of {basis} must be for the proposal."
    rows = [_row(NEEDED, threshold)]
    if _tie_could_meet(rule):
        rows.append(_row(NEEDED, "A tie does not carry the proposal."))
    if required:
        noun = "trustee" if required == 1 else "trustees"
        rows.append(_row(NEEDED, f"At least {required} {noun} must take part."))
        if rule.get("abstention"):
            rows.append(_row(NEEDED, "Abstentions count towards taking part."))
    return rows


def _board_result(count, rule):
    """Respect the recorded result and omit the participation test when there was no minimum."""
    kind, yes, no = count["kind"], count["qualified"], count["not_qualified"]
    if kind == FEWER_THAN_THREE:
        return [_row(NOT_TESTED, "The Board had fewer than 3 trustees in office.")]
    rows = []
    if count["required"]:
        rows.append(_row(NOT_MET if kind == INSUFFICIENT else MET, participation_sentence(count)))
    if kind == INSUFFICIENT:
        rows.append(_row(NOT_TESTED, "The majority was not tested because too few trustees took part."))
    elif kind == TIE:
        rows.append(_row(NOT_MET, empty_vote(count) or f"The vote was tied at {yes} for and {no} against."))
    else:
        rows.append(_row(MET if kind == CARRIED else NOT_MET, f"{yes} voted for the proposal."))
    return rows


def clause_words(record, org):
    # The clause a vote was counted by, from the vote's own record: "Constitution, clause 18." Empty where it holds none.
    from core.founding import constitution_words

    def order(number):
        return [(0, int(part)) if part.isdigit() else (1, part) for part in re.split(r"(\d+)", number) if part]

    def listed(numbers):
        numbers = sorted(set(numbers), key=order)
        if not numbers:
            return ""
        return f"clause {numbers[0]}" if len(numbers) == 1 else "clauses " + ", ".join(numbers[:-1]) + " and " + numbers[-1]

    own = str(constitution_words.names(org)["binding"])
    # The vote that confirms the constitution is counted by INTEVIA's own rule, and by no clause.
    found = [] if (record.get("rule") or {}).get("constitution_confirmation") else record.get("rule_clauses") or []
    ours = listed(law["provision"] for law in found if law["binding"] == own)
    other = listed(law["provision"] for law in found if law["binding"] != own)
    return " ".join(([f"Constitution, {ours}."] if ours else []) + ([other[0].upper() + other[1:] + " of another law in force."] if other else []))
