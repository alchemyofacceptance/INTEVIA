"""Runner-local test administration, over the proxy to intevia-test-db only."""

import os
import re
import sys

import psycopg
from psycopg import sql


def main():
    name, action = sys.argv[1:]
    if not re.fullmatch("migrate_[0-9]+", name) or action not in ("create", "delete", "list"):
        raise SystemExit(1)
    with psycopg.connect(host="intevia-test-db.internal", hostaddr="127.0.0.1", port=15432,
                         dbname="intevia", user="postgres", password=os.environ["TEST_DB_ADMIN"],
                         sslmode="disable", gssencmode="disable", connect_timeout=5,
                         options="-c search_path=pg_catalog -c statement_timeout=5000") as db:
        if db.execute("SELECT current_database(), current_user").fetchone() != ("intevia", "postgres"):
            raise SystemExit(1)
        role = sql.Identifier(name)
        if action == "create":
            verifier = db.pgconn.encrypt_password(sys.stdin.buffer.read(), name.encode(), b"scram-sha-256")
            db.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE schema_admin PASSWORD {}").format(
                role, sql.Literal(verifier.decode())))
            db.execute(sql.SQL("ALTER ROLE {} SET role TO schema_admin").format(role))
        elif action == "delete":
            db.execute("SELECT pg_terminate_backend(pid, 2000) FROM pg_stat_activity WHERE usename=%s", (name,))
            db.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(role))
        else:
            rows = db.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'migrate%' OR rolname='intevia_web'").fetchall()
            print(*[r[0] for r in rows], sep="\n")


if __name__ == "__main__":
    main()
