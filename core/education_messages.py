"""Exact P4s-1 refusal catalogue. Unknown causes are never copied into a page."""

import re

from core.education_pages import refuse, ERRORS


MESSAGES = {
    'Ask your Circle Coordinator to release this Course.': ('Only a current Coordinator of the owning Circle can release this Course.', 'Ask your Circle Coordinator to release this Course.', 'Red H7'),
    'Choose a current member of this Circle.': ('This version needs a current Educator.', 'Edit the Course. Choose a current member of this Circle.', 'Red H2'),
    'Choose Educator-led or Self-led before release.': ('This version has no delivery choice.', 'Edit the Course. Choose Educator-led or Self-led before release.', 'Red H2'),
    'Remove the Educator for a self-led Course.': ('A self-led Course has no Educator.', 'Edit the Course. Remove the Educator for a self-led Course.', 'Red H2'),
    'CQ_COURSE_STALE': ('Course visibility has changed since you opened the page.', 'Check the current choice in Course visibility and try again. Your Circle Coordinator can explain the latest decision.', 'Red H5'),
    'CQ_COURSE_UNCHANGED': ('This Circle has already chosen that setting.', 'Check who can see releases now in Course visibility. Your Circle Coordinator can explain the choice.', 'Red H5'),
    'CQ_COURSE_REASON': ('The reason is missing or too long.', 'Give a reason of up to 999 characters. If you can’t save it, ask INTEVIA Support.', 'Red H5'),
    'CQ_COURSE_PENDING': ('A vote on this Circle’s course visibility is already under way.', 'Choose View vote to follow it. Your Circle Coordinator can help you find the discussion.', 'Red H5'),
    'CQ_COURSE_HANDOVER': ('Two votes could not decide this question.', 'Check both results in Course visibility. The Circle Coordinator can decide if they have no conflict.', 'Red H5'),
    'CQ_COURSE_RESULTS': ('We couldn’t confirm two undecided votes in order and no conflict for the Coordinator.', 'Check both results and the declarations in Course visibility. Ask the Organisation Coordinator for help if there’s a conflict.', 'Red H5'),
    'CQ_COURSE_OFFICE': ('Only this Circle’s current Coordinator can decide this directly.', 'Return to Courses. Ask the Circle Coordinator about the change.', 'Red H5 or confirmed V0/R H7'),
    'CQ_COURSE_VOTE': ('The Circle needs to vote on this change.', 'Open Course visibility and propose the change. Your Circle Coordinator can help with the vote.', 'Red H5'),
    'CQ_COURSE_SUBSCRIBER': ('Showing released courses to all organisation members needs subscriber access.', 'See Subscription information. Your Organisation Coordinator can check the organisation’s access.', 'Red H5'),
    'CQ_BODY': ('Only the active Circle that owns these courses can decide this.', 'Open Course visibility from that Circle. Your Organisation Coordinator can help you find it.', 'Red H5'),
    'CQ_DISABLED': ('Voting is switched off.', 'Return to Course visibility. The Circle Coordinator can decide directly.', 'Red H5'),
    'CQ_SETTINGS_WORDING': ('The words of the proposal don’t match the choice.', 'Start again from Course visibility. If the words still differ, ask INTEVIA Support.', 'Red H5'),
    'CQ_SETTINGS_INPUT': ('We couldn’t prepare the proposed setting.', 'Choose Yes or No again in Course visibility. If that fails, ask INTEVIA Support.', 'Red H5'),
    'CQ_INPUT': ('We couldn’t check all the details on this form.', 'Reopen Course visibility and check your choice. If that fails, ask INTEVIA Support.', 'Red H5'),
    'CQ_REQUEST': ('This form has already been used for another action.', 'Check the current choice before starting again. Ask INTEVIA Support to check a repeated request.', 'Red H5'),
    'CQ_COMPLETE': ('We couldn’t confirm the authority and full record for this action.', 'Check Course visibility before trying again. Ask INTEVIA Support if this continues.', 'Red H5'),
    'DISC_UNAVAILABLE': ('X1', 'X1', 'Red H5'),
    'committee_refresh.CODE': ('The voting records are being updated.', 'Try again shortly. If this continues, ask INTEVIA Support.', 'Red H5'),
    'The free curriculum belongs to another Circle.': ('X5 for a race. Otherwise “Your Circle doesn’t manage the free curriculum.”', 'Use A22’s named or restricted sentence and choices.', 'H4'),
    'The curriculum has changed.': ('X4', '—', 'H2'),
    'The Course has changed.': ('X4', '—', '–'),
    'Compare the latest order before saving.': ('X4 order', '—', '–'),
    'Include every Course once.': ('The list has missing or repeated courses.', 'Start from the current order and move the courses again.', '–'),
    'Give a reason for this change.': ('X3 with “Give a reason for this change.”', '—', '–'),
    'Choose a new Course identity.': ('X8', '—', '–'),
    'A prior Course cannot be attached by replay.': ('X8', '—', 'H2'),
    'This request already records a deletion.': ('X8', '—', 'H8'),
    'This request already records a different change.': ('X8', '—', '–'),
    'A carried organisation vote is required.': ('This change needs an organisation vote in favour.', 'Choose the vote that approved the change or propose it for a vote.', 'H6'),
    'The vote did not approve this exact transfer.': ('The vote didn’t approve this exact change.', 'Check both Circles and the reason against the decision.', 'H6'),
    'A settings decision must be made directly.': ('Voting is off for this decision.', 'Return to Course ownership for the Organisation Coordinator’s decision.', 'H6'),
    'Decision unavailable.': ('We couldn’t confirm the decision.', 'Return to Course ownership and choose an available vote.', 'H6'),
    'The draft has changed. Check it again.': ('The draft has changed since you reviewed it.', 'Open the current draft before deciding whether to delete it.', 'H8'),
    'A released Course must be kept.': ('This course contains work that must be kept.', 'Check the course history before saving further changes.', 'H8'),
    'This version has already been kept or deleted.': ('This version can’t be deleted.', 'Check Course versions for what remains.', 'H8'),
    'Confirm the exact draft again.': ('X8', '—', 'H8'),
    'Confirm this deletion.': ('X8', '—', 'H8'),
    'The Collection has changed.': ('Someone saved a newer reading list.', 'Check the current list before trying again.', '–'),
    'The Release has changed.': ('The course has a newer release.', 'Check the latest release and review your change again.', '–'),
    'This reading-list request is no longer current.': ('This form belongs to an earlier reading list.', 'Open the current list and check the item.', '–'),
    'This Release request is no longer current.': ('There’s a later release on record.', 'Review the current release before preparing another.', '–'),
    'Confirm this change.': ('X8', '—', '–'),
    'Review the exact change again.': ('X8', '—', '–'),
    'The Session has changed.': ('Someone saved a change to this session.', 'Open the latest session and compare the versions.', '–'),
    'Check the previous Session Version.': ('This change starts from a different session version.', 'Check the previous version before saving.', '–'),
    'This Session Version must be kept or is unavailable.': ('This version isn’t available to delete.', 'Check the versions still available to you.', 'H8'),
    'Give a reason for each contribution that no longer survives.': ('A reason is missing for a credit you removed.', 'Explain for each author why none of their work remains.', 'H1'),
    'Check each contributor.': ('We couldn’t confirm each contributor once.', 'Check the names and remove repeated entries.', 'H1'),
    'Keep each earlier author or explain why none of their work survives.': ('An earlier author is missing.', 'Keep their credit or explain why none of their work remains.', 'H1'),
    'Complete the Session and state what evidence is expected.': ('The session or its expected evidence is incomplete.', 'Complete both parts before saving.', '–'),
    'A new source Release cannot be assigned here.': ('This change would attach a different source release.', 'Keep the existing source.', 'H1'),
    'Check the links before sealing.': ('We couldn’t check every link.', 'Review the links before releasing this course.', '–'),
    'Replace unavailable readings before sealing.': ('A reading is unavailable.', 'Replace or remove unavailable readings and check the list again.', '–'),
    'Check the reading list.': ('We couldn’t read this list.', 'Reopen the current reading list and check the entries.', '–'),
    'Check the reading.': ('A reading or its use is missing or invalid.', 'Choose a document and mark it Required or Recommended.', '–'),
    'Document unavailable.': ('Document unavailable.', 'Choose a document you can open in the Library.', '–'),
    'Check the declaration.': ('We couldn’t check your declaration.', 'Check “I wrote or co-wrote this” for your own work only.', 'H1'),
    'Choose each document once.': ('A document appears more than once.', 'Keep one entry for each document.', '–'),
    'Give a reason of up to 999 characters.': ('The reason is missing or too long.', 'Give a reason of up to 999 characters.', 'H1'),
    'Only the owning Circle’s Coordinator can clear this.': ('Only the Coordinator of the Circle that manages this course can remove someone else’s declaration.', 'Return to the reading-list item.', 'H3'),
    'Withdraw your own declaration instead.': ('This is your own declaration.', 'Untick “I wrote or co-wrote this” on the reading-list item.', 'H1'),
    'The declaration could not be cleared.': ('We couldn’t confirm that removal.', 'Check the current item before trying again.', 'H1'),
    'Choose the definition, reading list and Sessions.': ('The course details, reading list or sessions are missing.', 'Choose all three before reviewing the release.', '–'),
    'Choose one exact version of each selected Session.': ('A session appears more than once.', 'Choose one version of each session.', '–'),
    'Check the Course definition and its detail.': ('We couldn’t confirm this version of the course details.', 'Open the course and review its saved text.', '–'),
    'Check the Session text and evidence.': ('A session has incomplete text or expected evidence.', 'Complete the session and select the saved version.', '–'),
    'Check the source permission.': ('We couldn’t confirm permission to use the source.', 'Review the source before trying again.', 'H1'),
    'Check the Session authors.': ('A session has no confirmed authors.', 'Check the credits and save a corrected version.', 'H1'),
    'A reading names a Session outside the proposed Release.': ('A reading belongs to a session missing from this release.', 'Include that session or change the reading list.', '–'),
    'This request already records another composition.': ('This form was used for a different set of versions.', 'Compare the recorded release before preparing another.', '–'),
    'Check the supplied identifier.': ('X8', '—', '–'),
    'Choose a recognised Session action.': ('X8', '—', '–'),
    'Name one exact version for this action.': ('We couldn’t confirm the selected version.', 'Choose the version again from Sessions.', '–'),
    'No matching Session.': ('X1', '—', 'H5'),
    'No matching version.': ('X1', '—', 'H5'),
    'The Course has been removed.': ('X1', '—', 'H5'),
    'The version has changed.': ('The chosen version has changed.', 'Check the version again before continuing.', '–'),
    'Provide the source and its authors.': ('The source or credits are missing.', 'Check the source and name the authors.', 'H1'),
    'Session source fields must be text.': ('We couldn’t read the session text.', 'Check the text and try again.', '–'),
    'Each contributor needs one credit row.': ('We couldn’t confirm one credit per author.', 'Check each name appears once.', 'H1'),
    'Check the source Release and its permission.': ('We couldn’t confirm the source and permission.', 'Check the original release and permission to use it.', 'H1'),
    'A reading names a Session outside this Course.': ('The chosen session isn’t available here.', 'Choose a session from this course.', '–'),
    'Check your declaration.': ('We couldn’t check your declaration.', 'Review your own tick on the reading-list item.', 'H1'),
    'Choose a current declaration.': ('That declaration is no longer available to remove.', 'Check the item again.', 'H1'),
    'Choose at least one distinct Session Version.': ('The release needs a session.', 'Choose at least one saved session version without repeats.', '–'),
    'Choose the latest Collection revision of this Course.': ('This isn’t the latest reading list for this course.', 'Review the latest list.', '–'),
    'Course removed.': ('X1', '—', 'H5'),
    'Course version erased.': ('This course version has been deleted.', 'Choose a version that still has its text.', 'H8'),
    'Declare interests through the reading-list command.': ('This form can’t record a declaration.', 'Open the item on the reading list to make your declaration.', 'H1'),
    'Each Session must belong to this Course and occur once.': ('We couldn’t confirm one entry per session in this course.', 'Choose each session once from this course.', '–'),
    'Missing or inconsistent Course detail.': ('We couldn’t match the saved course details.', 'Review the course version.', '– support'),
    'Request already used for a different change.': ('X8', '—', '–'),
    'Session Version erased.': ('A chosen session version has been deleted.', 'Choose a version with its text still available.', 'H8'),
    'The previous revision has changed.': ('The reading list has changed.', 'Check the latest list and review the change.', '–'),
    'Wrong Course version.': ('We couldn’t match the chosen course version.', 'Choose a saved version of this course.', '–'),
    'CQ_RESTRICTED': ('Your current membership allows reading only here.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_PROBATION': ('You can discuss the proposal during probation but can’t take a formal vote action.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_PROBATION_VOTE': ('You can’t vote during probation.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_INITIATOR': ('You don’t have permission to start this vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_ATTACHMENT': ('The proposed change doesn’t match what this group can decide.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_LAW': ('We couldn’t confirm which rule authorises this proposal.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_SUBSCRIBER': ('This voting option needs subscriber access.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_SETTINGS_STALE': ('The voting rules have changed since you opened the form.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_SETTINGS_UNCHANGED': ('These voting rules already apply.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_SETTINGS_TIME': ('We couldn’t confirm voting authority at the required time.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_SUGGESTION': ('Only a suggestion can go to a vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_EXISTS': ('This suggestion has already gone forward.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_FULL_AUDIENCE': ('Not everyone entitled to vote can see this suggestion.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_INIT_VERSION': ('The opening words have changed.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_VERSION': ('The wording has changed since you opened it.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_PREPARE_SUGGESTION': ('Only someone responsible for preparing the suggestion can mark it ready.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_PREPARE_OFFICE': ('You don’t hold the role needed to mark this vote ready.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CLARITY_OFFICE': ('You can’t extend or end the time for questions on this vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_FINISH_OFFICE': ('You don’t have authority to move this question to a vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_OPEN_OFFICE': ('Only the current Coordinator can open this vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_PREPARATION': ('Preparation has ended.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CONFIRM_PERIOD': ('This stage doesn’t accept confirmations.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CONFIRM_ELIGIBLE': ('You aren’t eligible to confirm this wording.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_RESPONSE_REPEAT': ('Your confirmation is already recorded.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_QUESTION_REPEAT': ('You’ve already asked a question about these words.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CLARITY_PERIOD': ('The time for questions has ended.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_THREE': ('Fewer than three eligible voters remain.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_WINDOW': ('There’s still time for people to check the wording.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CDPT': ('Too few people have confirmed they understand the wording.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_WITHDRAW_AUTHOR': ('Only the eligible author can withdraw this suggestion.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_WITHDRAW_PHASE': ('This stage doesn’t allow withdrawal.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_AUTHOR_CLEAR': ('As author, you’re already recorded as understanding the proposal.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CONFLICT_PERIOD': ('The time to declare a conflict has ended.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CONFLICT_REPEAT': ('Your conflict is already recorded.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CONFLICT_BASIS': ('A reason for the conflict is missing.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_RESPONSE_DUE': ('The time to respond has ended.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_NOT_READY': ('There’s no separate action to open this vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_NOT_OPEN': ('Voting hasn’t opened.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_VOTE_CLOSED': ('Voting has closed.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_ELECTORATE': ('You aren’t eligible to vote on this question.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_SAT_OUT': ('You didn’t confirm that you understood this wording in time to vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CONFLICTED': ('You declared a conflict and can’t vote on this proposal.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_ABSTAIN_OFF': ('Abstaining isn’t an option for this vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_DUPLICATE': ('You’ve already answered this vote.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_CHOICE': ('Choose one of the answers shown.', 'Return to the proposal and check the details.', 'Red V'),
    'CQ_NO_DUE': ('The next stage isn’t due yet.', 'Return to the proposal and check the details.', 'Red V'),
}


def recovery(page, exc):
    """Return only catalogue wording for an admitted task. Never echo a service exception."""
    from core.education_pages import address

    key = getattr(exc, "code", str(exc))
    if key not in MESSAGES:
        return refuse(page.request)
    cause, action, section = MESSAGES[key]
    if key == "CQ_THREE" and page.task == "visibility" and (page.context.get("circle") or {}).get("kind") == "GOVERNANCE":
        from src.intevia.services.decision_words import BOARD_MINIMUM
        cause = BOARD_MINIMUM
    if cause.startswith("X1"):
        return refuse(page.request)
    if key in {"CQ_INPUT", "CQ_REQUEST", "CQ_COMPLETE"} and page.task != "visibility":
        if key == "CQ_COMPLETE":
            return failed_save(page)
        return refuse(page.request, 8 if key == "CQ_REQUEST" else 3, page)
    if cause.startswith("X"):
        index = int(cause[1])
        if index == 8:
            return refuse(page.request, index, page)
        card = ERRORS[index]
    elif section == "Red V":
        transfer = page.task == "transfer"
        if any(label == "View vote" for label, _, _ in page.context["actions"]):
            action = "Open the vote to check the current stage."
        section = "H6" if transfer else "H5"
        card = ("We couldn’t complete this vote action", cause, "Your request changed nothing.",
                action, "Your Organisation Coordinator can help with this vote." if transfer else
                "Your Circle Coordinator can help with this vote.")
    elif key.startswith("CQ_") or key == "committee_refresh.CODE":
        proposing = page.context.get("proposing")
        card = ("We couldn’t put this change to a vote" if proposing else "We couldn’t change course visibility",
                cause, "This request didn’t start a vote." if proposing else "This request didn’t change the recorded choice.",
                *re.split(r"(?<=\.) ", action))
        if key == "CQ_COURSE_REASON" and page.context.get("form") is not None:
            page.context["form"].add_error("reason", "Give a reason of up to 999 characters.")
        if key == "CQ_COURSE_SUBSCRIBER":
            page.button("Subscription information", address(page.org, "options"))
    else:
        heading = {"write": "change this session", "erase": "change this session", "readings": "save the reading list",
                   "delete": "delete this draft", "prepare": "release this course", "transfer": "change course ownership",
                   "clear": "remove this declaration"}.get(page.task, "save this change")
        contact = ("Your Organisation Coordinator can help you check the decision." if page.task in ("clear", "transfer")
                   else "Your Circle Coordinator can help you review it.")
        if "support" in section:
            contact = "If this continues, ask INTEVIA Support."
        card = ("We couldn’t " + heading, cause, "This request changed nothing.", *re.split(r"(?<=\.) ", action), contact)
    match = re.search(r"H[1-8]", section)
    if match:
        page.context["section"] = match.group()
    if page.course and ("reading list" in action or "reading-list" in action):
        page.button("Reading list", page.url("readings"))
    if page.course and ("session" in action or "Session" in action):
        page.button("Sessions", page.url("sessions"))
    if page.course and "release" in action:
        page.button("Releases", page.url("releases"))
    if page.course and "Course versions" in action:
        page.button("Course versions", page.url("versions"))
    if page.task == "visibility":
        page.button("Course visibility", page.url("visibility"))
    if page.task == "transfer":
        page.button("Course ownership", address(page.org, "ownership"))
    if page.task == "order":
        page.button("Start from current order", page.url("order"))
    if page.context.get("form") is not None:
        page.button("Return to my form", "#education-task")
        page.context.update(reapply=True, preview=False)
    else:
        page.button("Open page again", page.request.get_full_path())
    return page.page(card[0], error=card, save=None, confirm=False)


def failed_save(page):
    card = ("We couldn’t save your changes", ERRORS[6][1], "Nothing was saved.", *ERRORS[6][3:])
    if page.context.get("form") is not None:
        page.button("Return to my form", "#education-task")
    else:
        page.button("Try again", page.request.get_full_path())
    return page.page(card[0], error=card, confirm=False, save=None,
                     reapply=page.context.get("form") is not None, preview=False)
