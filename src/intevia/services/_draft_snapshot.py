"""One read-only database snapshot, for the editor GET used by draft recovery and for Home's cards.

Only those two own this context. Other reads and commands retain their
locks. The marker cannot be selected by request data or escape its transaction.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import connections, transaction


_block = ContextVar("draft_read_transaction", default=None)


@contextmanager
def editor_read():
    db = connections["default"]
    if (db.vendor != "postgresql" or not db.in_atomic_block or
            len(db.atomic_blocks) != 1 or _block.get() is not None):
        raise RuntimeError("Expected an isolated editor read.")
    with db.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        cursor.execute("SELECT current_setting('transaction_read_only'), "
                       "current_setting('transaction_isolation')")
        if cursor.fetchone() != ("on", "repeatable read"):
            raise RuntimeError("Cannot confirm read-only editor snapshot.")
    token = _block.set((db, db.atomic_blocks[0]))
    try:
        yield
    finally:
        _block.reset(token)


@contextmanager
def home_read():
    """Read Home's cards from one picture of the database, and lock nobody (direction 248).

    Home reads and never writes, so it needs no lock on the person's own row or on any organisation's.
    PostgreSQL holds it to that: the transaction is read-only. Every check on the person's account, membership
    and place is made in the same picture as the Topics. Inside another transaction it is an ordinary block,
    with the ordinary locks.
    """
    db = connections["default"]
    with transaction.atomic():
        if db.vendor != "postgresql" or len(db.atomic_blocks) != 1 or _block.get() is not None:
            yield
            return
        with db.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        token = _block.set((db, db.atomic_blocks[0]))
        try:
            yield
        finally:
            _block.reset(token)


def active(alias="default"):
    owner = _block.get()
    if owner is None:
        return False
    db, block = owner
    if (db is not connections[alias] or not db.in_atomic_block or
            not db.atomic_blocks or db.atomic_blocks[0] is not block):
        raise RuntimeError("Editor read left its transaction.")
    return True


def rows(query, **locks):
    """Keep the query and all its filters. Only the locking clause differs."""
    if _block.get() is not None:
        active(query.db)  # Refuse an alias outside the verified transaction.
        return query.all()
    return query.select_for_update(**locks)
