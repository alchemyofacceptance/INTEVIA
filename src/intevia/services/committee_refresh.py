"""Recognise a failed custody drain only after its transaction has rolled back."""

from contextlib import contextmanager

from django.db import OperationalError, transaction

from src.intevia.services.service_work_words import BUSY


CODE = "CMT_REFRESH_BUSY"
# The four sentences of AG occupy the four existing refusal-card fields.
TITLE, REASON, EFFECT, NEXT = (part + "." for part in BUSY.removesuffix(".").split(". "))


def rolled_back(error, using="default"):
    cause = error.__cause__
    diag = getattr(cause, "diag", None)
    if not (
        isinstance(error, OperationalError)
        and getattr(cause, "sqlstate", None) in {"55P03", "40P01"}
        and getattr(diag, "message_primary", None) == CODE
        and getattr(diag, "constraint_name", None) == "cmt_flush"
    ):
        return False
    connection = transaction.get_connection(using)
    return not connection.in_atomic_block and connection.get_autocommit()


@contextmanager
def atomic(refusal, *, using="default"):
    # An enclosing caller owns its own commit. Never turn a savepoint
    # failure inside a still-live transaction into a public result.
    try:
        with transaction.atomic(using=using):
            yield
    except OperationalError as error:
        if not rolled_back(error, using):
            raise
        raise refusal(BUSY) from None
