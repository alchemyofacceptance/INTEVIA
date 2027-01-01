import hashlib
import logging
import os
import threading
import time
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Q
from django.urls import reverse

from core import event_hours, home_discussions, my_service, objective_vote, service_work, waiting_email
from core.accounts.address import confirmed_record
from core.models import WaitingEmail, WaitingEmailSent, WaitingEmailTold
from email_foundation import contracts, limits, mail
from src.intevia.services import _draft_snapshot, information_requests
from src.intevia.services.clock import database_now

log = logging.getLogger("intevia.waiting_email")
Often = waiting_email.Often
WAKE = 300  # Seconds between two rounds.
ROUND = 240  # A round begins no new person after this many seconds.
PACE = 1  # Seconds between two emails, as a new account at the mail service allows.
BATCH = 20
HOLD = timedelta(minutes=10)  # Longer than one person takes. Another machine may take the row after it.
GATHER = timedelta(minutes=15)
# The least time between two emails, whatever the person chose before. A daily or weekly one that was late, because the site was
# down, does not cost them the next one, and a change of clock or choice does not bring two together.
APART = {Often.SOON: timedelta(hours=6), Often.DAY: timedelta(hours=12), Often.WEEK: timedelta(days=3)}
IN_A_DAY = 2
# Emails of this kind that all people together get in 24 hours. It leaves room for account mail, which is never held back.
ALL_IN_A_DAY = 100
KEEP_SENT = timedelta(days=30)
KEEP_TOLD = timedelta(days=60)
WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
CHOSE = {Often.SOON: "You chose an email as things happen.", Often.DAY: "You chose one email a day when something new waits.",
         Often.WEEK: "You chose one email a week when something new waits."}


def _mark(*parts):
    return hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()


def what_waits(person):
    # What Home shows this person as an open vote or as work, read by Home's own readers. A failed read is raised, and never counted as nothing.
    from django.db import connection
    with connection.cursor() as cur:
        cur.execute("SELECT l.organism_id FROM demo_room d JOIN core_livingorganism l ON l.id=d.org WHERE d.founder=%s",
                    [person.pk])
        private = {str(row[0]) for row in cur.fetchall()}

    def ordinary(row):
        return str(row.get("organism_uuid") or row.get("org")) not in private

    votes, work = set(), set()
    with _draft_snapshot.home_read():
        for group in home_discussions.cards(person.credential)["waiting"]:
            votes.update(_mark("vote", item["ballot"]) for item in group["items"] if item.get("ballot") and ordinary(item))
    with _draft_snapshot.home_read():
        at = database_now()
        votes.update(_mark("vote", row["ballot"]) for row in objective_vote.waiting(person, at) if row["ballot"] and ordinary(row))
    with _draft_snapshot.home_read():
        at = database_now()
        work.update(_mark("work", row["url"], row["line"], row["at"].isoformat()) for row in service_work.waiting(person, at) if ordinary(row))
        work.update(_mark("given", row["gift"]) for row in my_service.waiting(person, at) if ordinary(row))
        work.update(_mark("asked", row["key"]) for row in information_requests.waiting(person, at) if ordinary(row))
    return votes, work


def letter(row, votes, work):
    total = votes + work
    lines = ["One vote or piece of work waits for you on Home." if total == 1 else
             f"{WORDS[total].capitalize() if total < 10 else total} votes or pieces of work wait for you on Home."]
    if votes:
        lines.append("1 vote is open to you." if votes == 1 else f"{votes} votes are open to you.")
    if work:
        lines.append("1 piece of work needs your answer." if work == 1 else f"{work} pieces of work need your answer.")
    site, code = contracts.base_url(), waiting_email.code(row)
    lines += ["Sign in to see what still needs you.", site + reverse("shell"), CHOSE[row.often]]
    return dict(subject="Waiting for you in INTEVIA", body="\n\n".join(lines), title="Waiting for you", button="Open Home",
                last=("Stop these emails", site + reverse("waiting_email_stop") + "#" + code),
                headers={"List-Unsubscribe": "<" + site + reverse("waiting_email_unsubscribe", args=[code]) + ">",
                         "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"})


def _again(row, now):
    # When the ceiling lets the next one go, or None where one may go now. A refused email never reached anybody.
    sent = list(row.sent.exclude(outcome=mail.REFUSED).filter(at__gt=now - timedelta(days=7)).order_by("-at").values_list("at", flat=True))
    waits = [sent[0] + APART[row.often]] if sent else []
    if len(sent) >= IN_A_DAY:
        waits.append(sent[IN_A_DAY - 1] + timedelta(days=1))
    return max((at for at in waits if at > now), default=None)


def _later(row, now):
    return now + timedelta(seconds=WAKE) if row.often == Often.SOON else waiting_email.next_look(row.often, now, row.zone)


def _set(row, **changes):
    # Only the machine that holds the row, and only under the choice it read. Else nothing is written.
    return WaitingEmail.objects.filter(pk=row.pk, revision=row.revision, held=row.held).update(held=None, **changes)


def _ready(row, now):
    # Decide about one person: the letter where one is due, and None where it is not, with the next look written down.
    person = row.person
    if confirmed_record(person) is None:
        return _set(row, look=now + timedelta(days=1), gathering=None) and None
    zone = event_hours.own_zone(person)
    if zone != row.zone:
        row.zone = zone
        if row.often != Often.SOON:
            return _set(row, zone=zone, look=waiting_email.next_look(row.often, now, zone)) and None
    again = _again(row, now)
    if again and row.often != Often.SOON:
        return _set(row, look=waiting_email.next_look(row.often, now, zone), zone=zone) and None
    if again and again > now + GATHER:  # The last minutes before it are those in which new things gather.
        return _set(row, look=again - GATHER, zone=zone) and None
    votes, work = what_waits(person)
    told = set(row.told.values_list("key", flat=True))
    row.told.filter(at__lt=now - KEEP_TOLD).exclude(key__in=votes | work).delete()
    new = (votes | work) - told
    if not new:
        return _set(row, look=_later(row, now), gathering=None, zone=zone) and None
    if row.often == Often.SOON:
        since = row.gathering or now
        due = max(since + GATHER, again or now)
        if now < due:
            return _set(row, look=due, gathering=since, zone=zone) and None
    return _commit(row, new, len(votes), len(work), now)


def _commit(row, new, votes, work, now):
    # The email is on the record before it is handed over. A machine that stops in between leaves "uncertain", and nobody sends it again.
    with transaction.atomic():
        live = WaitingEmail.objects.select_for_update(of=("self",)).select_related("person").filter(
            pk=row.pk, revision=row.revision, held=row.held).first()
        address = confirmed_record(live.person) if live else None
        if address is None or _again(live, now):
            return None
        if not limits.take("waiting-email.all", ALL_IN_A_DAY, now, now + timedelta(days=1)):
            log.warning("The emails about waiting work reached their number for a day. The rest wait an hour.")
            WaitingEmail.objects.filter(pk=row.pk).update(look=now + timedelta(hours=1), held=None)
            return None
        sent = WaitingEmailSent.objects.create(choice=live, at=now, outcome=mail.UNCERTAIN)
        WaitingEmailTold.objects.bulk_create(WaitingEmailTold(choice=live, sent=sent, key=key, at=now) for key in sorted(new))
        WaitingEmail.objects.filter(pk=row.pk).update(look=_later(row, now), gathering=None, held=None, zone=row.zone)
    return sent, address.verified_address, letter(live, votes, work)


def _hand_over(sent, address, words):
    # A stop or change may have finished since the reservation. Keep the choice
    # locked through handover so a stop cannot finish in the middle of it.
    with transaction.atomic():
        live = WaitingEmail.objects.select_for_update().filter(pk=sent.choice_id, revision=sent.choice.revision).first()
        record = confirmed_record(sent.choice.person) if live and live.often != Often.NEVER else None
        if not record or record.verified_address != address:
            sent.told.all().delete()
            WaitingEmailSent.objects.filter(pk=sent.pk).delete()
            return None
        outcome = mail.hand_over(address, **words)
        WaitingEmailSent.objects.filter(pk=sent.pk).update(outcome=outcome)
        if outcome == mail.REFUSED:
            # It certainly went nowhere, so its things are new again: in an hour, and after three such in a day, the next day.
            sent.told.all().delete()
            now = database_now()
            tries = WaitingEmailSent.objects.filter(choice=sent.choice_id, outcome=mail.REFUSED, at__gt=now - timedelta(days=1)).count()
            WaitingEmail.objects.filter(pk=sent.choice_id, revision=sent.choice.revision).update(
                gathering=now, look=now + timedelta(hours=1 if tries < 3 else 24))
    return outcome


def _claim(now):
    with transaction.atomic():
        ids = list(WaitingEmail.objects.select_for_update(skip_locked=True).filter(
            Q(held=None) | Q(held__lte=now), look__lte=now).exclude(often=Often.NEVER).order_by("look", "pk").values_list("pk", flat=True)[:BATCH])
        WaitingEmail.objects.filter(pk__in=ids).update(held=now + HOLD)
    return ids


def allowed():
    from intevia.fly_health import cleared

    if not waiting_email.on() or os.environ.get("INTEVIA_MODE") != "live":
        return False
    with connection.cursor() as cursor:
        return cleared(cursor)  # A restored copy writes to nobody.


def send_round(stopping):
    # One look at everybody whose time has come. It gives how many emails the mail server took.
    if not allowed():
        return 0
    began, taken, refused = time.monotonic(), 0, 0
    now = database_now()
    WaitingEmailSent.objects.filter(at__lt=now - KEEP_SENT).delete()
    WaitingEmailTold.objects.filter(at__lt=now - KEEP_TOLD, choice__often=Often.NEVER).delete()
    while not stopping.is_set() and time.monotonic() - began < ROUND:
        claimed = database_now()
        ids = _claim(claimed)
        batch = WaitingEmail.objects.filter(held=claimed + HOLD)
        if not ids:
            break
        for number, pk in enumerate(ids):
            if stopping.is_set() or refused >= 3 or time.monotonic() - began >= ROUND:
                batch.filter(pk__in=ids[number:]).update(held=None)  # The next round takes them.
                break
            try:
                row = batch.select_related("person__credential").filter(pk=pk).first()
                if row is None:  # A later choice or another machine released this claim.
                    continue
                ready = _ready(row, database_now())
                if ready is None:
                    continue
                outcome = _hand_over(*ready)
                taken, refused = taken + (outcome == mail.ACCEPTED), refused + 1 if outcome == mail.REFUSED else 0
                stopping.wait(PACE)
            except Exception as error:
                log.error("One look at what waits failed (%s). It is tried again in an hour.", type(error).__name__)
                batch.filter(pk=pk).update(held=None, look=database_now() + timedelta(hours=1))
        if refused >= 3:
            log.error("The mail server refused three emails in a row. This round ends.")
            break
    return taken


def _keep_looking(stopping):
    while not stopping.wait(WAKE):
        try:
            with connection.cursor() as cursor:
                # A session of its own, closed at the end of the round. It never waits long for a page, nor a page for it.
                cursor.execute("SET lock_timeout='2s'; SET statement_timeout='10s'; SET idle_in_transaction_session_timeout='30s'")
            send_round(stopping)
        except Exception as error:
            log.error("The round about waiting work did not finish (%s).", type(error).__name__)
        finally:
            connection.close()


def start():
    # One quiet thread inside the website's own process. It is a daemon, so a stop of the website never waits for it.
    if not waiting_email.on() or os.environ.get("INTEVIA_MODE") != "live":
        return None
    stopping = threading.Event()
    thread = threading.Thread(target=_keep_looking, args=(stopping,), name="waiting-email", daemon=True)
    thread.start()
    return stopping, thread
