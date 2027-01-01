"""The press that removes a person's data (direction 178, F3).

ONE THING FIRST. The design said that the press ends each membership "through the existing leaving service",
inside the press's one transaction. Main does not allow that, twice over:

- main's command for leaving refuses to run inside a transaction (command_intake.py, ``_require_admission_state``);
- main lets only the member end their own membership (organism_membership_service.py: "Only the member may
  confirm leaving"). There is no command by which the Privacy Coordinator, or anyone else, ends it for them.

So leaving is not a step of the press. It is the person's own act, made before the press, on their own page with
their own sign-in. The press refuses while any membership is still open, and names the organisations. Everything
the press itself does is then one database transaction that undoes itself whole: none of its steps is one of
main's top-level commands. Stopped half-way, nothing of the press has happened; pressed again, it starts again.

The order that is safe:
  1. The person leaves each organisation (their own act, recorded by main as theirs).
  2. The press: every step below, in one transaction.
What can be left half-done is only this: the person has left their organisations and the press has not run. That
is the state of anyone who has left. A person who withdraws after leaving stays out, and their page must say so
before they leave.

TT4, an only Coordinator who has not left by day 21, cannot be done until main has a command for it. Put to him.
"""
import logging
from datetime import timezone

from django.contrib.auth.hashers import check_password
from django.contrib.sessions.models import Session
from django.db import connection, transaction

from core import models, removal, support
from core.support import Refused

log = logging.getLogger(__name__)

STILL_A_MEMBER = ("Not carried out. This person is still a member of {names}. They leave each organisation "
                  "themselves, from its page. Nothing was changed.")
NOT_SEEN = ("Not carried out yet. This person has not opened the decision. You can carry it out "
            "once they have, or from {day}, whichever is first. Nothing was changed.")
ALREADY = "Already carried out on {day}. Nothing was changed."


def _double_check(officer, held, *, number, password):
    """The request's number typed again and the Privacy Coordinator's own password. His authenticator code is
    checked by the page before it calls here: main's check of a code takes its own top-level transaction."""
    # The press checks this twice. The second time `_locks` already holds INTEVIA's own organisation, after the person.
    if not support.is_privacy_coordinator(officer):
        raise Refused("Only the INTEVIA Privacy Coordinator can do this. Nothing was changed.")
    if (number or "").strip().upper() != held.number:
        raise Refused("That is not this request's number. Nothing was changed.")
    if not check_password(password or "", officer.credential.password):
        raise Refused("That is not your password. Nothing was changed.")


def _has_name_row(person):
    """Whether the person still has a row in the table of shown names. It does not say whether the name is
    blank."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
        return cursor.fetchone() is not None


NOT_ACTIVE = ("This person's account is not active, and INTEVIA can remove their Study Notes and Reading List only while it is. "
              "Nothing was changed.")


def _private_items(person):
    """Remove the person's Study Notes and Reading List by main's own rule for private items.

    The database lets a private item be touched only for its owner's sign-in, bound for this one transaction
    (migration 0157). The press binds the owner's, on the owner's own request, and the database records each
    note's removal as it records any. It must run before the name row is cut: the rule refuses a cut person.
    The rule also refuses a person whose account is closed or has no name. With no private item there is nothing to
    ask of it; with one, the press says so and changes nothing.
    """
    if not (models.ReadingListEntry.objects.filter(owner=person).exists()
            or models.StudyNoteBody.objects.filter(note__owner=person).exists()):
        return 0, 0
    if not (person.credential.is_active and person.access_state == models.Identity.AccessState.ACTIVE
            and _has_name_row(person)):
        raise Refused(NOT_ACTIVE)
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.library_bind_personal_login(%s)", [person.credential_id])
    reading = models.ReadingListEntry.objects.filter(owner=person).delete()[0]
    notes = models.StudyNoteBody.objects.filter(note__owner=person).delete()[0]
    return reading, notes


def end_sessions(user):
    """End every session of this sign-in, and say how many. Read each session: Django keeps the user inside it."""
    ended = 0
    for session in Session.objects.all().iterator():
        try:
            holder = session.get_decoded().get("_auth_user_id")
        except Exception:  # A session that cannot be read belongs to nobody who can use it.
            continue
        if holder is not None and str(holder) == str(user.pk):
            session.delete()
            ended += 1
    return ended


def _email(person):
    """Blank the address record, delete email still waiting, and blank the address on email already sent."""
    from email_foundation import models as mail

    record = mail.AddressRecord.objects.filter(identity=person).first()
    known = {address for address in (getattr(record, "verified_address", ""), getattr(record, "pending_address", ""),
                                     person.credential.email) if address}
    # The local capture of sent email, used where no provider is set, is keyed by the address itself.
    mail.LocalCapture.objects.filter(recipient__in=known).delete()
    if record and record.verified_address:
        from core import guest_delivery
        # As in email_foundation.contracts.address, only the domain ignores case.
        local = record.verified_address.rsplit("@", 1)[0]
        invitations = models.EventGuest.objects.filter(
            email__iexact=record.verified_address, email__startswith=local + "@")
        guest_delivery.forget(invitations.filter(holder__isnull=True))
        # Another account can hold the link. Keep its answer and Home notices, but stop mail to this address.
        invitations.filter(holder__isnull=False).exclude(holder=person).update(email="")
    mail.AddressRecord.objects.filter(identity=person).update(
        verified_address="", verified_at=None, pending_address="", challenge_digest="", challenge_id=None,
        expires_at=None)
    waiting = mail.Outbox.objects.filter(recipient=person, state__in=("REQUESTED", "QUEUED")).delete()[0]
    mail.Outbox.objects.filter(recipient=person).update(to_address="", subject="", body="")
    return waiting


def _ready(officer, request, *, number, password):
    """Every check of the press, before anything changes. Returns the request, the person and the time, all locked."""
    held, at = support._held(request), support._now()
    _double_check(officer, held, number=number, password=password)
    steps = list(models.RemovalStep.objects.filter(request=held))
    done = next((row for row in steps if row.step == removal.Step.CARRIED_OUT), None)
    if done is not None:
        raise Refused(ALREADY.format(day=support._day(done.at)))
    if removal.state(held, at, steps) != removal.GRANTED:
        raise Refused("This request has not been granted. Nothing was changed.")
    person = models.Identity.objects.select_for_update(of=("self",)).select_related("credential").get(pk=held.sender_id)
    if person.pk == officer.pk:
        raise Refused("You cannot carry out your own request. Another Privacy Coordinator does that. Nothing was changed.")
    still = [removal.named(row["organisation"], at) for row in removal.memberships(person) if row["active"]]
    if still:
        raise Refused(STILL_A_MEMBER.format(names=", ".join(still)))
    from core import removal_decision
    if removal_decision.wait_until(held, at) is not None:
        raise Refused(NOT_SEEN.format(day=removal_decision.moment(removal_decision.wait_until(held, at))))
    return held, person, at


WAITING_NOT_CLOSED = ("This person has a waiting application to join an organisation, and it could not be withdrawn just now. "
                      "Nothing was removed.")


def waiting_applications(person):
    """This person's applications to join an organisation that nobody has answered and they have not withdrawn."""
    return models.Application.objects.filter(applicant=person).exclude(
        pk__in=models.ApplicationDecision.objects.values("application_id")).exclude(
        pk__in=models.ApplicationWithdrawal.objects.values("application_id")).order_by("pk")


def _applications():
    """Give back main's service for applications, on the INTEVIA time that Support reads."""
    from src.intevia.services.organism_application_service import OrganismApplicationService
    return OrganismApplicationService(clock=support._now)


def receive_withdrawals(number, person):
    """Main's own receipt for the withdrawal of each waiting application, before the press's one transaction: main keeps
    a receipt only outside any other. It changes no application. The removal request's number is the reference, so the
    application's own record says why. Returns {application: (command, receipt)}."""
    from uuid import uuid4

    from src.intevia.services.organism_application_service import WithdrawApplicationCommand
    received = {}
    for application in list(waiting_applications(person)):
        now = support._now()
        command = WithdrawApplicationCommand(
            credential=person.credential, application_uuid=application.application_uuid,
            request_reference=f"removal:{number}", idempotency_key=f"removal:{application.pk}:{uuid4().hex}",
            occurred_at=now, effective_at=now)
        try:
            received[application.pk] = command, _applications().receive_withdrawal(command)
        except Exception as error:
            log.warning("The withdrawal of a waiting application was not received. %s", type(error).__name__)
            raise Refused(WAITING_NOT_CLOSED) from error
    return received


def withdraw_applications(held, person, received):
    """Withdraw each waiting application by main's own command, inside the press's one transaction and under the
    request's lock: the decision, the withdrawal and its line in this request's history stand or fall together."""
    for application in list(waiting_applications(person)):
        if application.pk not in received:  # Made in the moment before the lock.
            raise Refused(WAITING_NOT_CLOSED)
        command, bound = received[application.pk]
        try:
            _applications().withdraw_received(command, bound)
        except Exception as error:
            log.warning("A waiting application was not withdrawn. %s", type(error).__name__)
            raise Refused(WAITING_NOT_CLOSED) from error
        models.RemovalClosed.objects.create(kind=removal.Closed.APPLICATION, closed_uuid=application.application_uuid,
                                            request=held, at=command.occurred_at)


def _close_circle_requests(held, person, at):
    """Close each request to join a Circle that still waits, and say why in this request's own list of what it closed.

    An ordinary Circle's request is also withdrawn by main's own answer. Main takes no answer for a Circle with a set
    task once the person has left the organisation: there this row alone closes it, and the Circle's page leaves it out."""
    from src.intevia.services import circle_commands
    waiting = models.CircleJoinRequest.objects.select_related("circle", "membership__identity").filter(
        membership__identity=person, initiated_by="CIRCLE_MEMBER").exclude(
        pk__in=models.CircleAdmissionDecision.objects.values("request_id")).order_by("pk")
    for asked in list(waiting):
        if asked.circle.kind == "GENERIC":
            circle_commands._application_answer("default", asked, person, "WITHDRAWN", support._now())
        models.RemovalClosed.objects.get_or_create(kind=removal.Closed.CIRCLE_REQUEST, closed_uuid=asked.request_uuid,
                                                   defaults={"request": held, "at": at})


def _close_support_requests(held, person, at):
    """The person's other requests to INTEVIA close: nobody is left to read an answer. A look for one ends with it."""
    from core import support_look
    for other in models.SupportRequest.objects.select_for_update().filter(
            sender=person, status__in=(support.Status.NOT_TAKEN, support.Status.TAKEN)).exclude(pk=held.pk):
        removal._close(other, at)
        support_look.end_with_request(other, at)
        if other.tier:
            models.SupportMove.objects.create(request=other, from_tier=other.tier, to_tier=other.tier, moved_by=None, at=at,
                                              why="Closed: the person who sent it has had their data removed")
        models.RemovalClosed.objects.get_or_create(kind=removal.Closed.SUPPORT, closed_uuid=other.request_uuid,
                                                   defaults={"request": held, "at": at})


def _say_removed(held, address, at, kept):
    """The last email, to the address as it was before it was blanked. It goes only once the removal is committed.
    Returns whether one was handed to INTEVIA's mail. Nobody here can know whether it arrives."""
    from email_foundation import mail
    if not address or mail.off():
        return False
    # A telephone may show an email's first line on a locked screen, so that line says nothing of what was done (C1-2203).
    lines = [LAST_EMAIL_OPENS, f"Your personal data was removed from INTEVIA on {support._day(at)}.", f"This was your request {held.number}.",
             "You can no longer sign in.", *removal.closed_with(held), *(removal.STAYS_BY_RULE[:1] if kept else [])]
    from core import removal_decision
    link = removal_decision.open_link(held, at)
    if link is not None:
        lines += ["You can still read INTEVIA's decision, and what was kept.", *removal_decision.email_lines(link, removed=True),
                  removal_decision.address(held)]
    try:
        mail.send(address, removal_decision.SUBJECT, "\n\n".join(lines))
    except Exception as error:  # An email that cannot be sent never stops the removal it reports.
        log.error("The last email of a removal was not sent (%s).", type(error).__name__)
        return False
    return True


LAST_EMAIL_OPENS = "This is INTEVIA's last email about your request."


def first_half(officer, request, *, number, password, received=None):
    """Steps 1 to 6 of the press. It opens no transaction: ``carry_out`` holds the one that all the steps share.

    Returns what was done, in counts, for the "carried out" entry. It raises Refused, with the sentence to show,
    and the caller's transaction then undoes everything.
    """
    held, person, at = _ready(officer, request, number=number, password=password)
    withdraw_applications(held, person, received or {})
    _close_circle_requests(held, person, at)
    reading, notes = _private_items(person)
    from core.accounts.second_step import service as second_step
    authenticator = second_step.erase(person)
    sessions = end_sessions(person.credential)
    waiting = _email(person)
    return {"held": held, "person": person, "at": at, "reading": reading, "notes": notes,
            "authenticator": authenticator, "sessions": sessions, "waiting_email": waiting}


SELECTION_CHANGED = ("The ticked posts have changed since this page was drawn. Nothing was removed. "
                     "Look at the ticked posts again, then press.")


def _locks(held):
    """After the requests, take main's locks before the list of posts is read: the person, then together every
    organisation that the press touches. Main refuses a lesser organisation's lock after a greater one's (migration 0021's
    rule), so one at a time they could stop the press for good. And nobody puts a Topic's question to a body between the
    reading of the ticks and the end of the press: main takes the same lock for that."""
    # Letting Support look or stopping it takes the other request before its organisation.
    # We close those requests below. Take them in the same order, even if no look is open yet.
    list(models.SupportRequest.objects.select_for_update().filter(
        sender_id=held.sender_id, kind__in=support.ASKED, living_organism__isnull=False
    ).order_by("pk").values_list("pk", flat=True))
    models.Identity.objects.select_for_update(of=("self",)).filter(pk=held.sender_id).first()
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT public.s015_lock_organisms(ARRAY(SELECT lo.organism_id FROM public.core_livingorganism lo WHERE lo.platform_root OR lo.id IN (
                SELECT a.living_organism_id FROM public.core_application a WHERE a.applicant_id=%(person)s
                 UNION SELECT c.parent_organism_id FROM public.core_circlejoinrequest j JOIN public.core_circle c ON c.id=j.circle_id
                         JOIN public.core_organismmembership m ON m.id=j.membership_id WHERE m.identity_id=%(person)s
                 UNION SELECT b.organism_id FROM public.core_removalpostopened o JOIN public.core_discpost p ON p.post_uuid=o.post_uuid
                         JOIN public.core_discpostact a ON a.act_uuid=p.creation_act
                         JOIN public.core_discboard b ON b.board_uuid=a.board_uuid WHERE o.request_id=%(held)s AND o.words_go)))""",
                       {"person": held.sender_id, "held": held.pk})


def carry_out(officer, request, *, number, password, texts=(), reasons=()):
    """The one press. First every check, and main's receipt for each withdrawal to come. Then, under the request's lock and
    in one database transaction, every check again and everything it does, which undoes itself whole on any failure.

    ``texts`` is the set of ticked posts that the Privacy Coordinator's page showed. Under the lock it must be the set
    that is saved. That saved set is erased, and nothing else.
    """
    from core.accounts.address import confirmed_record
    with transaction.atomic():
        held, person, _ = _ready(officer, request, number=number, password=password)
    received = receive_withdrawals(held.number, person)
    with transaction.atomic():
        held = support._held(request)  # The person's own withdrawal, and every tick, wait here or have already won.
        _locks(held)
        ticked = removal.ticked_posts(held)
        if removal.state(held) == removal.GRANTED and {str(post) for post in ticked} != {str(post) for post in texts}:
            raise Refused(SELECTION_CHANGED)
        ticked_reasons = removal.ticked_reasons(held)
        if removal.state(held) == removal.GRANTED and {str(one) for one in ticked_reasons} != {str(one) for one in reasons}:
            raise Refused(SELECTION_CHANGED)
        inbox = confirmed_record(person)
        address = inbox.verified_address if inbox is not None else ""
        done = first_half(officer, request, number=number, password=password, received=received)
        carried = second_half(officer, done, texts=ticked, reasons=ticked_reasons)
        from core import removal_decision
        removal_decision.give(held, done["at"])  # The page can be read for its whole time after the removal itself. The line says until when.
        with connection.cursor() as cursor:
            # The removal takes its number last, under one lock, which it holds until it is committed (migration 0279).
            cursor.execute("SELECT public.removal_counted(%s)", [held.request_uuid])
            carried["count"], = cursor.fetchone()
        carried["last_email"] = _say_removed(held, address, done["at"], carried["kept_names"])
    # The removal is committed. Its record goes out now, and nothing that goes wrong with an email can undo the removal.
    carried["record_kept"] = support.keep_outside(held, f"A removal was carried out: {held.number}", [
        f"The data of the person who sent request {held.number} was removed on {done['at'].astimezone(timezone.utc):%d %B %Y at %H:%M} UTC.",
        "Keep this email. It is the record of this removal outside INTEVIA.",
        "The next line is the exact record, with its mark. It holds nobody's name, address or words. Do not change it.",
        record_line(held) or "The line could not be read. Copy it from the request's page."])
    return carried


def record_line(request):
    """The exact line of a removal that was carried out, or "" before that: the text as it was written, once, which the
    nightly list writes too (migration 0279). Nothing here makes it again."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT text FROM public.core_removalcount WHERE request_uuid=%s AND kind='carried-out'", [request.request_uuid])
            found = cursor.fetchone()
    except Exception as error:
        log.error("The line of a removal could not be read (%s).", type(error).__name__)
        return ""
    return found[0] if found else ""


OLD_TEXT = ("Not carried out. The words of one ticked post were recorded before INTEVIA locked a text's fingerprint, "
            "and are in the permanent record. Untick it. Nothing was changed.")
NOT_A_POST = "Not carried out. One ticked post could not be found. Nothing was changed."
TITLE_REMOVED = "Title removed"


def _kept_names(held, person, at):
    """Step 2. One row for each Board the person sat on: its record keeps their name by rule (WX1). No row where
    the Privacy Coordinator decided that showing the name puts the person in danger."""
    name = (person.display_name or "").strip()
    kept = 0
    for organisation in removal.kept_boards(held):
        if name:
            models.KeptName.objects.get_or_create(
                identity=person, living_organism=organisation, defaults={"name": name[:90], "request": held, "at": at})
            kept += 1
    return kept


MEETING_REQUEST_REMOVED = "Request removed"
SUPPORT_WORDS_REMOVED, SUPPORT_SUBJECT_REMOVED = "This text was removed.", "Subject removed"


def _support_words(person):
    """What the person wrote to Support goes with their removal (WX3): the words of every message they wrote on
    their own requests, and the subject of each request they sent, but for requests to remove data. Each request
    stays, with its number and its dates, and so do replies by others. What this person wrote on somebody else's
    request, as Support or as Privacy Coordinator, stays with whoever asked (ADD1), and shows Former member.
    Gives back how many of each were changed."""
    words = models.SupportMessage.objects.filter(author=person, request__sender=person).exclude(words=SUPPORT_WORDS_REMOVED).update(
        words=SUPPORT_WORDS_REMOVED)
    subjects = models.SupportRequest.objects.filter(sender=person).exclude(
        kind=models.SupportRequest.Kind.REMOVAL).exclude(about=SUPPORT_SUBJECT_REMOVED).update(
        about=SUPPORT_SUBJECT_REMOVED, about_record="")
    return words, subjects


def _meeting_requests(person, at):
    # What the person asked a Board to put on a meeting's business goes: their own words, on their own request (row C1-2748).
    # One that nobody has answered waits on nobody any more. An item of business and an account of it are the Board's record.
    own = models.MeetingAgendaRequest.objects.filter(requester=person)
    own.filter(answered_at=None).update(answered_at=at, accepted=False, seen_at=at)
    return own.exclude(title=MEETING_REQUEST_REMOVED, words=SUPPORT_WORDS_REMOVED).update(title=MEETING_REQUEST_REMOVED, words=SUPPORT_WORDS_REMOVED)


def _texts(held, posts, at):
    """Step 10. Empty the words of each ticked post, in every version it has had, and destroy each key. Where the
    post opened a Topic, the Topic's title goes with it. The database allows this only beside the line that says so."""
    emptied = titles = 0
    with connection.cursor() as cursor:
        for post in dict.fromkeys(str(value) for value in posts):
            cursor.execute("""
                SELECT v.version_uuid, p.thread_uuid, p.post_number, length(b.markdown),
                       b.fingerprint_key IS NOT NULL, b.markdown=''
                  FROM public.core_discpost p JOIN public.core_discpostversion v ON v.post_uuid=p.post_uuid
                  JOIN public.core_discbody b ON b.version_uuid=v.version_uuid WHERE p.post_uuid=%s::uuid""", [post])
            versions = cursor.fetchall()
            if not versions:
                raise Refused(NOT_A_POST)
            for version, thread, number, length, keyed, empty in versions:
                if empty and not keyed:
                    continue  # Already removed, by an earlier request.
                if not keyed:
                    raise Refused(OLD_TEXT)
                models.RemovedText.objects.create(kind="POST", version_uuid=version, thread_uuid=thread,
                                                  length=length, request=held, at=at)
                cursor.execute("UPDATE public.core_discbody SET markdown='', fingerprint_key=NULL WHERE version_uuid=%s",
                               [version])
                emptied += 1
            thread, number = versions[0][1], versions[0][2]
            if number == 1:
                cursor.execute("SELECT length(title), title_key IS NOT NULL FROM public.core_discthread WHERE thread_uuid=%s",
                               [thread])
                length, keyed = cursor.fetchone()
                if keyed:
                    models.RemovedText.objects.create(kind="TITLE", thread_uuid=thread, length=length, request=held, at=at)
                    cursor.execute("UPDATE public.core_discthread SET title=%s, title_key=NULL WHERE thread_uuid=%s",
                                   [TITLE_REMOVED, thread])
                    titles += 1
    return emptied, titles


def second_half(officer, done, *, texts=(), reasons=()):
    """Steps 7 to 11, and the kept-name rows of step 2, inside the transaction ``carry_out`` holds.

    7. The password is made unusable and the account is closed.
    8. The name row is cut, which the database records and never undoes. The username is replaced, and the
       person's own row and Django's are blanked.
    9. The locked fingerprint of the old username is stored.
    10. The words of each ticked post go, with its key.
    11. The request is marked carried out, once.
    """
    from uuid import uuid4

    from django.contrib.auth import get_user_model
    from core.identity import canonical_username_v1, retired_username_fingerprint

    held, person, at = done["held"], done["person"], done["at"]
    user = person.credential
    kept = _kept_names(held, person, at)
    retired = retired_username_fingerprint(person.canonical_username)
    user.set_unusable_password()
    replaced = "removed-" + uuid4().hex
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM public.core_eventguest WHERE holder_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_circleeventchoice WHERE person_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_personhours WHERE identity_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_circleeventreply WHERE person_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_announcementopen WHERE recipient_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_informationrequest WHERE %s IN (asked_by_id, asked_id)", [person.pk])
        # The draft of a voting Policy stays with its organisation. Who saved it last is no longer said.
        cursor.execute("UPDATE public.core_votingpolicydraft SET saved_by_id=NULL WHERE saved_by_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_homenotice WHERE recipient_id=%s", [person.pk])
        cursor.execute("DELETE FROM public.core_identityresolution WHERE identity_id=%s", [person.pk])
    models.CancelledEventEmail.objects.filter(person=person).delete()
    models.CancelledEventEmailChoice.objects.filter(person=person).delete()
    # A public learner has no organisation to leave first. End any unfinished
    # taking as a departure; its dates and non-identifying progress stay.
    models.PublicCourseTaking.objects.filter(learner=person, ended_at__isnull=True).update(
        ended_at=at, end_kind="LEFT")
    models.WaitingEmail.objects.filter(person=person).delete()  # With what was told and when.
    get_user_model().objects.filter(pk=user.pk).update(
        username=replaced, first_name="", last_name="", email="", password=user.password, is_active=False)
    models.Identity.objects.filter(pk=person.pk).update(
        canonical_username=canonical_username_v1(replaced), display_name="",
        access_state=models.Identity.AccessState.DEACTIVATED)
    models.RetiredUsername.objects.get_or_create(fingerprint=retired, defaults={"at": at})
    emptied, titles = _texts(held, texts, at)
    # The words of each ticked version of a Board's reasons go, beside the line that says so (direction 592).
    from src.intevia.services import collective_voice
    reasons_emptied = sum(1 for one in dict.fromkeys(str(value) for value in reasons)
                          if collective_voice.remove_words(one, request=held, at=at))
    # A thought for a Chair is the person's own words, kept nowhere else: it goes with them (direction 585).
    models.BallotThought.objects.filter(writer=person).delete()
    models.BallotTick.objects.filter(voter=person).delete()
    support_words, support_subjects = _support_words(person)
    _meeting_requests(person, at)
    _close_support_requests(held, person, at)
    models.RemovalStep.objects.create(request=held, step=removal.Step.CARRIED_OUT, at=at, by=officer)
    removal._close(held, at)
    log.info("A removal request was carried out. %s", held.number)
    return {key: value for key, value in done.items() if key not in ("held", "person")} | {
        "kept_names": kept, "posts_emptied": emptied, "reasons_emptied": reasons_emptied, "titles_removed": titles, "support_messages_emptied": support_words,
        "support_subjects_emptied": support_subjects, "carried_out": at}
