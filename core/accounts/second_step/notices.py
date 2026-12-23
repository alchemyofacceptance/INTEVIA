"""The fixed emails two-factor authentication sends to the confirmed address."""
from core.accounts.address import confirmed_record
from core.accounts.common import refused
from email_foundation import address_change, mail


def _tell(name, person, now, *, needed):
    record = confirmed_record(person)
    if record is None:
        if needed:
            raise address_change.MailRefused("Email was not requested: this person has no confirmed address.")
        refused("second_step_notice_no_confirmed_address")
        return None
    return address_change.notify_account(name, record, now)


def turned_on(person, now):
    """Inside the service's transaction: it is on only if there is a confirmed inbox. Sent after the act is saved."""
    return _tell(address_change.TWO_FACTOR_ON, person, now, needed=True)


def paused(person, now):
    """Tell the confirmed inbox that a pause has started.

    The service calls this once for each pause. With no confirmed address nothing is sent.
    """
    return _tell(address_change.TWO_FACTOR_PAUSED, person, now, needed=False)


def reset_asked(person, now):
    return _tell(address_change.TWO_FACTOR_RESET_ASKED, person, now, needed=True)


def reset_done(person, now):
    return _tell(address_change.TWO_FACTOR_RESET_DONE, person, now, needed=False)


def later(person, now):
    # For the operator's command: nothing is sent inside the act. send_reset follows, after the act is saved.
    return None


def send_reset(name, person):
    # After the act is saved. True only when a mail server took the notice for the confirmed address.
    # False with no confirmed address, with email off or not going to a mail server, and when the send failed.
    record = confirmed_record(person)
    if record is None or not mail.delivers():
        return False
    subject, body = address_change.NOTICES[name]
    return mail.send_now(record.verified_address, subject, body)
