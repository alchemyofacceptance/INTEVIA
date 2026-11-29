"""Apply or reverse anchored edits to a pinned, installed PostgreSQL rule."""
from hashlib import sha256
from core.migrations._clock_conversion import swap


def edit_rules(editor, rules, *, forward):
    with editor.connection.cursor() as cursor:
        for signature, digest, old, new, *extra in (rules if forward else reversed(rules)):
            cursor.execute("SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [signature])
            installed, = cursor.fetchone()
            converted = installed
            edits = [(old, new), *extra]
            for before, after in edits if forward else reversed(edits):
                find, put = (before, after) if forward else (after, before)
                if converted.count(find) != 1:
                    raise RuntimeError("Unexpected function body for " + signature)
                converted = converted.replace(find, put)
            original = installed if forward else converted
            if sha256(original.encode()).hexdigest() != digest:
                raise RuntimeError("Unexpected predecessor digest for " + signature)
            swap(cursor, signature, installed, converted)
