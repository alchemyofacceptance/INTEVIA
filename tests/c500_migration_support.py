"""Transactional descent for controls that measure the catalogue before C1-500."""

from contextlib import contextmanager

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor


@contextmanager
def before_c500():
    """Run at the last pre-C1-500 core migration, then restore schema, rows and ledger."""
    with transaction.atomic():
        executor = MigrationExecutor(connection)
        executor.migrate([("core", "0119_board_discussion_read_audience")])
        yield
        transaction.set_rollback(True)
