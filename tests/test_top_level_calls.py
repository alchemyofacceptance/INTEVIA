"""No page calls one of main's top-level commands or durable readers inside a transaction (C1-1823).

The check reads the code. It needs no database.
"""
from pathlib import Path

from django.test import SimpleTestCase

from verification import top_level_calls


class TopLevelCallTests(SimpleTestCase):
    def test_no_page_wraps_a_top_level_command_or_durable_reader(self):
        """Every page's code is read, and none calls such a command inside a transaction unless it is on the admitted list."""
        found = top_level_calls.lines(top_level_calls.faults())
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_every_admitted_line_still_matches_a_call(self):
        """An admitted line whose call is gone would let that wrap come back unseen, so it is taken out."""
        self.assertEqual(top_level_calls.unmatched(), [])

    def test_the_holders_page_fault_is_found_if_it_is_put_back(self):
        """The fault the check was written for is found again when its line is put back, in each way of opening a transaction that the check says it sees. A lambda that waits for the commit runs outside, and is no fault."""
        path = "core/office_holders.py"
        text = (Path(top_level_calls.ROOT) / path).read_text(encoding="utf-8")
        line = "        directory, board, facts, reader, _ = _read(request, org, office)\n"
        self.assertEqual(text.count(line), 1)
        moment = "\n\n@contextmanager\ndef one_moment():\n    with transaction.atomic():\n        yield\n"
        call = "_read(request, org, office)"
        for name, wrapped, seen in (
                ("by its name", text.replace(line, "        with transaction.atomic():\n    " + line), True),
                ("a context manager of INTEVIA's own", text.replace(line, "        with one_moment():\n    " + line) + moment, True),
                ("kept in a name first", text.replace(line, "        hold = transaction.atomic()\n        with hold:\n    " + line), True),
                ("a lambda", text.replace(line, f"        with transaction.atomic():\n            read = lambda: {call}\n" + line.replace(call, "read()")), True),
                ("after the commit", text.replace(line, line + f"        with transaction.atomic():\n            transaction.on_commit(lambda: {call})\n"), False)):
            with self.subTest(name=name):
                found = top_level_calls.faults(sources={path: wrapped})
                self.assertEqual([(file, function) for file, _, function, _, _ in found], [(path, "confirm")] if seen else [])
                self.assertEqual("core/office_holders.py:" in "".join(top_level_calls.lines(found)), seen)


class FocusedCallTests(SimpleTestCase):
    def setUp(self):
        """Use small modules to exercise the real parser and resolver."""
        from tempfile import TemporaryDirectory
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.core = self.root / "core"
        self.core.mkdir()
        (self.core / "tasks.py").write_text("""
def durable():
    with transaction.atomic(durable=True):
        pass

class Service:
    def read(self):
        if connection.in_atomic_block:
            raise RuntimeError

def vote():
    with committee_refresh.atomic():
        pass
""", encoding="utf-8")
        self.page = self.core / "page.py"

    def calls(self, text, *, admitted=False):
        self.page.write_text(text, encoding="utf-8")
        return [(name, target) for _, _, name, target, _ in
                top_level_calls.faults(self.root, use_admitted=admitted)]

    def test_each_manager_is_entered_before_the_next_is_evaluated(self):
        """Only calls after entry are inside, including after entry via an annotated variable."""
        self.assertEqual(self.calls("""
from core.tasks import durable
def first():
    with transaction.atomic(), manager(durable()):
        pass
def last():
    with manager(durable()), transaction.atomic():
        pass
def annotated():
    hold: object = transaction.atomic()
    with hold:
        durable()
"""), [("first", "core.tasks.durable"), ("annotated", "core.tasks.durable")])

    def test_named_methods_and_imports_belong_to_their_own_function(self):
        """A local import elsewhere cannot silence a durable reader or turn a safe call into one."""
        (self.core / "other.py").write_text("def durable(): pass", encoding="utf-8")
        self.assertEqual(self.calls("""
from . import tasks
from .tasks import Service, durable
@transaction.atomic
def page():
    tasks.durable()
    durable()
    Service().read()
    tasks.Service().read()
def other():
    from core.other import durable
    with transaction.atomic():
        durable()
"""), [("page", "core.tasks.durable")] * 2 + [("page", "core.tasks.Service.read")] * 2)

    def test_the_opposite_rule_is_not_a_refusal(self):
        """A raise only in the else arm requires an open transaction. A nested definition is not a call."""
        self.assertEqual(self.calls("""
def needs_one():
    if connection.in_atomic_block:
        return True
    else:
        raise RuntimeError
def local():
    def later():
        with transaction.atomic(durable=True):
            pass
@transaction.atomic
def page():
    needs_one()
    local()
"""), [])

    def test_one_admitted_site_cannot_hide_a_second_call(self):
        """One more call fails and a missing site is reported even with another site left."""
        import json
        from unittest.mock import patch

        row = ["core/page.py", "page", "core.tasks.vote"]
        ledger = self.root / "admitted.json"
        with patch.object(top_level_calls, "ADMITTED", ledger):
            text = "from core.tasks import vote\n@transaction.atomic\ndef page():\n    vote()\n"
            ledger.write_text(json.dumps({"admitted": [row]}), encoding="utf-8")
            self.assertEqual(self.calls(text, admitted=True), [])
            self.assertEqual(self.calls(text + "    vote()\n", admitted=True), [("page", row[-1])])
            ledger.write_text(json.dumps({"admitted": [row], "site_counts": [[*row, 2]]}), encoding="utf-8")
            self.assertEqual(self.calls(text, admitted=True), [])
            self.assertEqual(top_level_calls.unmatched(self.root), [tuple(row)])
