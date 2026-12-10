# Source tests/c500_migration_support.py lines 1-16 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# before_c500 and its dedicated module
r'''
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
'''
