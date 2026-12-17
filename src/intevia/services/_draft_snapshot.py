"""One read-only database snapshot for the editor GET used by draft recovery.

Only the probe owns this context. Ordinary reads and commands retain their
locks. The marker cannot be selected by request data or escape its transaction.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import connections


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
