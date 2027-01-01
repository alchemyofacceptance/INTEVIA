# What stands beside a choice in the draft of a Board's voting Policy: INTEVIA's advice, or a plain fact (captures AGE, AGF
# and AGJ). One function for a choice and a size of Board. The sentences of the Policy itself are not here: they are cut from
# the one text that the database writes (migration 0560).
from core.board_seats import NUMBERS

YOURS = "The choice is your Board’s."
SHARES = {"half": None, "three_fifths": (3, 5), "two_thirds": (2, 3), "three_quarters": (3, 4), "everyone": (1, 1)}


def number(count):
    return NUMBERS.get(count, str(count))


def most(size):
    return size // 2 + 1


def needed(size, values):
    # How many votes of ``size`` carry a proposal: a share is counted up to a whole person.
    share = (values["carried_percent"], 100) if values["carried"] == "percent" else SHARES[values["carried"]]
    return most(size) if share is None else -(-size * share[0] // share[1])


def _all(count, size):
    return f"all {number(size)}" if count == size else number(count)


def _against(*lines):
    return {"advice": True, "lines": ["INTEVIA does not recommend this.", *lines, YOURS]}


def _fact(*lines):
    return {"advice": False, "lines": list(lines)}


def _few(size, values):
    # The fewest who could decide where the total is not all trustees. Said only where it is fewer than the default asks.
    few = needed(most(size), values)
    return [f"With {number(size)} trustees, {number(few)} could decide for all {number(size)}."] if few < most(size) else []


def beside(rule, values, size):
    # Advice or a fact on this rule for these values and this many trustees, or nothing.
    if rule == "clarity" and values["clarity"] == "off":
        return _against("Trustees lose the time to ask questions and to mend the wording before they vote.",
                        "The number of votes needed stays the same.")
    if rule == "clear" and values.get("clear") == "all":
        return _against("If one trustee says nothing in Clarity, no vote can open.", "The Chair, or whoever acts for the Chair, could not go ahead without them.")
    if rule == "clear" and values.get("clear") == "percent" and size >= 3:
        share = values["clear_percent"]
        return _fact(f"With {number(size)} trustees and {share}%, {_all(-(-size * share // 100), size)} must be clear.", "If fewer are, no vote opens.")
    if rule == "days" and values["days"] < 7:
        said = "1 day" if values["days"] == 1 else f"{values['days']} days"
        # The example of the week is true of five days alone.
        week = ["A vote that opens on a Monday would end on the Saturday, and a trustee who can only vote on a Sunday would miss it."]
        return {"advice": True, "lines": [f"INTEVIA does not recommend {said}.", *(week if values["days"] == 5 else []),
                "Seven days takes in every day of the week, and a vote still ends early once everyone has answered.",
                f"If your constitution says {said}, follow it.", "Otherwise the choice is your Board’s."]}
    if rule == "abstain" and values["abstain"] and values["total"] == "all":
        return _fact("When all trustees are counted, an abstention has the same effect as a vote against.")
    if rule == "total" and values["total"] != "all" and "carried" in values:
        one = ["If trustees may abstain, one could."] if values["total"] == "cast" and values["abstain"] else []
        return _against(*(_few(size, values) if size >= 3 else []), *one)
    if rule == "carried" and values["carried"] == "everyone":
        return _against("One trustee who is silent or has a conflict would stop every decision." if values["total"] == "all"
                        else "One vote against would stop every decision.")
    if rule == "carried" and size >= 3:
        if values["total"] == "all":
            return _fact(f"With {number(size)} trustees, {_all(needed(size, values), size)} must vote for it.")
        few = most(size)
        who = "vote" if values["total"] == "cast" else "take part"
        return _fact(f"If {number(few)} of {number(size)} trustees {who}, {_all(needed(few, values), few)} must vote for it.")
    return None


def given(values, size):
    # Every piece of advice against a choice of this draft, by its rule.
    rules = ("clarity", "clear", "days", "abstain", "total", "carried")
    return {rule: found["lines"] for rule in rules if (found := beside(rule, values, size)) and found["advice"]}
