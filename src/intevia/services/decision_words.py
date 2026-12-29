"""Present authorised decision reasons without changing their evidence."""

# These are authored outcomes, never exception diagnostics. Match entire
# reasons only. Keep the plan and receipt byte-for-byte for verification.
_LAW_WORDS = {
    "This collective route opens when DISCUSSION provides the governed CQ vote.":
        "This decision needs a governed vote. That route is unavailable here.",
    "This protected law needs a collective vote. Its CQ route awaits DISCUSSION.":
        "This protected law needs a vote. That route is unavailable here.",
    "This act needs the effective LO Coordinator, recorded in that capacity.":
        "A current Organisation Coordinator must act in that recorded role.",
    "The sole eligible member must act as the recorded LO Coordinator.":
        "The only eligible member must act as the recorded Organisation Coordinator.",
    "Use the effective LO Coordinator’s route for this law.":
        "Use the current Organisation Coordinator’s route for this law.",
    "CQ is active. Put this act to the GOVERNANCE Circle.":
        "Voting is on. Put this decision to the Governance Circle.",
    "This referral needs its competent body or its sole unrecused LO Coordinator.":
        "This referral needs the body authorised to decide it or the only Organisation Coordinator who has not stood aside.",
}

_LEGACY_CODES = {
    "This work passed to the LO Coordinator(s) when the Board stood down. This request cannot change it. Its custody record is unchanged. Ask an LO Coordinator to pick it up or arrange reassignment.":
        "CMT_WORK_STAND_DOWN",
    "Switching voting off was refused. Voting stays on while the Board is active. Nothing changed. Put Board stand-down to the members or the body named in the constitution. Your LO Coordinator(s) can help.":
        "CQ_BOARD_ACTIVE",
    "These CQ settings are already in force.":
        "CQ_SETTINGS_UNCHANGED",
    "Subscriber access is required to select this CQ option. An option already chosen stays in force.":
        "CQ_SUBSCRIBER",
}

# Other literal outcomes of law assessment and vote settlement. A new
# outcome must be admitted explicitly before its text can reach a reader.
_PLAIN = frozenset({
    "A Board became active; voting stays on while a Board is active",
    "A GI needs its exact applicable local law in force. Review its citations.",
    "A cited provision is still in force. Keep it in these settings or change the law first.",
    "A competent body must adopt the forming law.",
    "A different charter text requires separately authorised GRP-13 amendment evidence.",
    "A lower class cannot displace higher law.",
    "A restoration decision already covers this Board.",
    "A value in the cited provision cannot be read. Check the representation of the provision and its dates.",
    "Adoption needs the exact published version of an unarchived LIBRARY instrument.",
    "An adopted version needs unique clause markers of at most 64 characters.",
    "Before Birthing only the founder may change law.",
    "Before Birthing, the founder must make this decision.",
    "Both eligible members must record their agreement separately.",
    "Changing the display name for members’ resolutions is not yet available.",
    "Check the recorded Birthing choice and effective GOVERNANCE configuration before calling this election.",
    "Choose a lawful consequence for this class.",
    "Choose adoption, retirement or a deferral of one of those acts.",
    "Choose an existing eligible Circle of this organisation or return the power to its constitutional holder.",
    "Choose an existing organisation and LIBRARY instrument.",
    "Choose an organisation, platform or Circle scope.",
    "Choose stand-down at the result. A separately dated stand-down is not yet available.",
    "Choose the exact Circle governed by these terms.",
    "Circle delegation of law is not yet available.",
    "Cite a current provision authorising this transfer, including a membership decision for a reserved power.",
    "Cite the constitutional provision and version for this place, or enter the constitution in LIBRARY.",
    "Closing or resolving nominations is not yet available. Defer the change instead.",
    "Deferral needs the current affected nominations and their reference. Refresh the preview.",
    "Each subscribing Circle decides its own reporting. Put a local change to that Circle.",
    "Ending this charter's inherited constitutional protection requires an explicit ruling made outside this route, under GRP-13.",
    "Ending this charter’s inherited constitutional protection requires an explicit ruling from the INTEVIA Founder & Steward.",
    "Fewer than three eligible members can decide the settings by vote.",
    "Identify one exact power, its holder, recipient and constitutional provision.",
    "More than one current provision claims this vacancy.",
    "Only INTEVIA can adopt or retire inherited platform law.",
    "Only INTEVIA can change inherited law or its charters.",
    "Only the competent Board can adopt this transfer Policy.",
    "Only the effective Founder and Steward may authorise this protected root act before collective governance.",
    "Only the members or the body named by the constitution may stand down this Board.",
    "Pending nominations may be affected. Defer this change; existing law continues.",
    "Put restoration to the members or the body named by the constitution.",
    "Record the members’ restoration decision before electing this Board seat.",
    "Removing charter protection requires an explicit ruling from the INTEVIA Founder & Steward.",
    "Removing charter protection requires an explicit ruling made outside this route, under GRP-13.",
    "Retirement must name the open binding at its recorded class.",
    "Review the proposed settings values.",
    "Review the term. Supply an end and any start with a time zone, with the end after the start or current time.",
    "Root authority requires the effective Founder and Steward or a functioning, authorised Circle of Stewards.",
    "Separate issue is not yet available. Put the exact terms and their forming law to the competent body together.",
    "Supply the counting instructions as an object containing only supported counting fields.",
    "That proposal identifier already has a binding.",
    "The Board lifecycle has changed. Review the motion.",
    "The Board no longer holds publication authority.",
    "The Board stood down and the voting-settings power returned to the members.",
    "The Circle reporting version changed. Put forward a proposal against the current version.",
    "The GI owner no longer has authority to make this decision.",
    "The GI predecessor is no longer current or the GI has retired.",
    "The active GOVERNANCE Circle holds Policy. Put this act to the Board.",
    "The adopted version has a different recorded cause.",
    "The authority or proposal changed after receipt. Review the current facts and submit again.",
    "The cited constitutional provision fixes reporting for this Circle. Follow the provision or change the law first.",
    "The cited constitutional version is unavailable for this place.",
    "The cited electoral provision contains an unsupported field. Review the provision before calling the election.",
    "The cited filling instruction requires a governed interpretation.",
    "The cited nomination route is unsupported. Review who may nominate for this place.",
    "The cited provision does not identify this electoral place in a supported form.",
    "The cited provision does not support these settings at this time.",
    "The cited provision gives no confirmed handover date. Supply the provision and evidence of its date.",
    "The cited provision must identify a supported electoral place, either a seat or an office.",
    "The cited seat needs its constitutional term.",
    "The committee mandate is unavailable. Refer the matter to the Board.",
    "The committee refresh cannot be recorded at this date.",
    "The committee work has a different current holder. Review the Policy again.",
    "The committee’s governing terms could not be established.",
    "The constitution requires an active GOVERNANCE Board for this vacancy.",
    "The constitution supplies no filling provision for this vacancy.",
    "The current seat arrangement does not authorise this election.",
    "The draft, authorship or release evidence has changed. Review this exact version.",
    "The effective Founder and Steward must authorise this root decision.",
    "The effective dates or successor conflict with a recorded law.",
    "The exact text differs. Review the proposed version.",
    "The forming law must name this parent.",
    "The governing Policy or its published head has changed.",
    "The interim board route requires an effective Coordinator of the GOVERNANCE Circle.",
    "The members decide these settings by vote. Put the change forward as a Suggestion.",
    "The named Board is no longer active.",
    "The named predecessor differs from this instrument’s latest binding. Review the current version.",
    "The office definition and its cited electoral authority must agree.",
    "The office definition and the cited provision give different nomination routes. Reconcile them before calling the election.",
    "The power has a different holder or predecessor. Review its latest transfer.",
    "The predecessor has no matching publication at this vote.",
    "The proposed reporting date can no longer take effect as specified.",
    "The proposed version must retain the complete contributor record.",
    "The publication receipt differs from this result.",
    "The referral covers only the exact unprotected proposal that went up.",
    "The reserved successor identity is unavailable.",
    "The retirement version differs from its binding.",
    "The seat arrangement and filling provision do not agree.",
    "The settings version changed. Put forward a proposal against the current version.",
    "The signed wording and contributor record could not be confirmed.",
    "The specified class cannot govern this scope.",
    "The stated effective instant differs from this result. No Board has stood down.",
    "The stored binding differs from the voted effect.",
    "The target, term, provision or consent changed. Call a fresh election.",
    "The vacancy is recorded. Obtain direction on the constitutional route before filling it.",
    "The vacancy is unavailable.",
    "The vote or its recorded wording is unavailable.",
    "These settings are already in force.",
    "These terms do not authorise this act in this area. Refer it to the Board.",
    "These terms do not meet at the recorded handover. Check the place and both terms before calling the election.",
    "This Board cannot adopt the proposed Policy.",
    "This GI belongs to a different body.",
    "This GI is unavailable.",
    "This Policy was adopted by Board vote. A change requires another Board vote.",
    "This act needs your active identity.",
    "This board cannot decide this act. Put it forward in the body that owns it.",
    "This body already holds the named power.",
    "This committee can investigate. Give the information to the deciding body.",
    "This committee can recommend; the Board decides.",
    "This committee can report findings. Send them to the deciding body.",
    "This committee’s mandate has ended. Refer new work to the Board.",
    "This counting method is unsupported. Hold the election before opening.",
    "This decision requires eligible membership in this organisation.",
    "This discussion is unavailable to you.",
    "This exact instrument is unavailable.",
    "This identity cannot authorise the requested law change.",
    "This law change is not yet available.",
    "This motion does not identify the current stood-down Board.",
    "This new selection needs current subscriber access.",
    "This ordinary root office needs a recorded authority chain to the Founder and Steward.",
    "This organisation needs a current founding basis and an active or founding state.",
    "This payment has already been approved.",
    "This personal route is not yet available. Use the committee vote and cite the adopted terms and area.",
    "This place has a recorded vacancy. Start from its filling instruction.",
    "This proposal already has a completed act. Submit a fresh proposal.",
    "This proposal cannot be used as a separate personal act. Follow its recorded referral.",
    "This proposal has ended.",
    "This prospective succession needs the term-continuity route. Hold it for that route.",
    "This result reference already identifies a different Policy act.",
    "This version would shadow inherited platform law or disagree with the root copy.",
    "Use a standing resolution for lasting law, or cite an amending resolution on its Article.",
    "Use the filling route and body named for this vacancy.",
    "Use the governed route for this change of authority.",
    "Use the interim route of the active GOVERNANCE Circle.",
    "Voting is off. This Policy needs the active GOVERNANCE Circle’s effective Coordinator.",
    "Voting is on. Put this Policy to the members.",
    "Voting is on. Put this change to the members.",
    "Voting must be on to restore this Board.",
    "Voting was switched off. Review the current settings before putting this change forward again.",
    "Your agreement is already recorded. The other eligible member must decide independently. If the proposal has changed, start a fresh proposal.",
})
_UNKNOWN = "The cause is unknown."


def public_reason(reason):
    """Return a law or decision reason a reader may see.

    None stays None. A sentence on the admitted lists is
    returned, in plainer words where they are set. Any other
    value gives "The cause is unknown." The stored plan and
    receipt are not changed.
    """
    if reason is None:
        return None
    if not isinstance(reason, str):
        return _UNKNOWN
    if reason in _LAW_WORDS:
        return _LAW_WORDS[reason]
    if reason in _PLAIN:
        return reason
    return _UNKNOWN


BOARD_MINIMUM = "A Board vote needs at least 3 trustees in office and at least 1 who can vote."


def empty_election(count):
    """Use the election tally, which has candidate totals instead of For and Against counts."""
    if count.get("kind") != "NOT_QUALIFIED_TIE":
        return ""
    if count.get("participated") == 0:
        return "Nobody voted."
    totals = count.get("totals") or {}
    if count.get("participated") and totals.get("ABSTAIN") == count["participated"]:
        return "No candidate received a vote."
    return ""


def empty_vote(count):
    """Explain a recorded zero tie only where the closing figures establish what happened."""
    if (count.get("kind") != "NOT_QUALIFIED_TIE" or count.get("qualified") != 0
            or count.get("not_qualified") != 0 or "participated" not in count or "eligible" not in count):
        return ""
    if count["participated"]:
        return "No votes for or against counted at the close."
    return "Nobody eligible at the close answered." if count["eligible"] else "Nobody could vote at the close."


def vote_reason(reason, *, board=False):
    """Return a vote's recorded reason for a reader.

    A no-ballot code or a legacy sentence gives its current
    published message. The Level 1 caution and any published
    voting message pass unchanged. Anything else goes
    through public_reason.
    """
    from src.intevia.services.cq import MESSAGES

    if not isinstance(reason, str):
        return public_reason(reason)
    if board and reason in {"CQ_THREE", MESSAGES["CQ_THREE"], BOARD_MINIMUM}:
        return BOARD_MINIMUM
    # A no-ballot reason can itself be the refusal code. Settlement
    # normally has only the published sentence, without the code.
    if reason in {"CQ_LAW", "CQ_FULL_AUDIENCE", "CQ_CDPT", "CQ_THREE", "CQ_OPEN_QUESTION"}:
        return MESSAGES[reason]
    if reason in _LEGACY_CODES:
        return MESSAGES[_LEGACY_CODES[reason]]
    if reason == "Level 1 allows this committee to act for the Board within its terms.":
        return reason
    if reason in MESSAGES.values():
        return reason
    return public_reason(reason)


def trustee_lines(total, eligible, *, closed=False):
    """Keep trustees in office separate from people allowed to answer this ballot."""
    noun = "trustee" if total == 1 else "trustees"
    verb = ("was" if total == 1 else "were") if closed else ("is" if total == 1 else "are")
    when = "when voting closed" if closed else "now"
    can, cannot = ("could", "could not") if closed else ("can", "cannot")
    access = (f"All {total} {can} vote." if total == eligible and total > 1 else
              f"{eligible} {can} vote and {total - eligible} {cannot}.")
    if closed and total and not eligible:
        access = f"None of the {total} could vote." if total > 1 else "The trustee could not vote."
    return [f"{total} {noun} {verb} in office {when}.", access]


def votes_needed(rule, base):
    """Describe the recorded threshold using whole votes, without deciding the outcome."""
    if rule["threshold"] == "FRACTION":
        denominator = rule["denominator"]
        return (base * rule["numerator"] + denominator - 1) // denominator
    return base // 2 + 1


def board_result_lines(count, rule):
    """Use the closing totals, never today's trustees or the names in an answer list."""
    total = count["board_total"]
    lines = trustee_lines(total, count["eligible"], closed=True)
    if total < 3:
        lines.append("A Board needs at least 3 trustees in office.")
        return lines
    if rule.get("threshold_base") == "ELIGIBLE":
        base = total
    elif rule.get("threshold_base") == "PARTICIPANTS":
        base = count["participated"]
    else:
        base = count["qualified"] + count["not_qualified"]
    if base:
        needed = votes_needed(rule, base)
        basis = {"ELIGIBLE": "trustees", "PARTICIPANTS": "person who took part" if base == 1 else "people who took part"}.get(
            rule.get("threshold_base"), "vote cast" if base == 1 else "votes cast")
        votes = "vote for was" if needed == 1 else "votes for were"
        lines.append(f"{needed} {votes} needed out of {base} {basis}.")
    else:
        lines.append("There were no votes to count towards the majority.")
    return lines
