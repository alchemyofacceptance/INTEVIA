"""No page calls one of main's top-level commands or durable readers inside a transaction (C1-1823).

Some of main's commands and readers must own the outermost transaction. Called inside another one, they refuse,
or a busy database is no longer turned into the page's own refusal. A page that wraps one in
``transaction.atomic()`` reads as correct and fails only when it is run. This check reads the code and names
the file and line. It runs nothing and needs no database.

What must be top-level, found by reading:
- a function that opens ``transaction.atomic(durable=True)``;
- a function that refuses when ``in_atomic_block`` is true;
- a function that opens ``committee_refresh.atomic`` (a busy database is translated only at the top level);
- any function that calls one of these, at any depth.

A fault is a call to one of them while a transaction is open, in a page's own code (``core/``, apart from
migrations and management commands). It sees a transaction that is opened in one of these ways, and in no other:
- ``with ...atomic(...)`` or an ``@...atomic`` decorator, by a name that ends in "atomic";
- ``hold = ...atomic(...)`` and then ``with hold``, in one function;
- ``with`` a function of INTEVIA's own under ``@contextmanager`` that opens one around its ``yield``.

A ``lambda`` that is written inside a transaction is read as if it ran there, unless it is given to ``on_commit``.
What it does not see: a function defined inside another one, a class that is its own context manager, a
transaction that is opened by hand, and a call whose target the code does not name. So a pass says that no page
does this in the ways above, and not that no page does it.

Run it: ``python -m verification.top_level_calls`` prints each fault as ``file:line`` and exits 1 if any.
"""
from __future__ import annotations

import ast
from collections import Counter
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
READ = ("core", "src/intevia")
SKIPPED = ("/migrations/", "/tests/", "/__pycache__/")
# A page's own code. Management commands run from a shell and state their own transaction rules.
PAGES = ("core/",)
NOT_PAGES = ("core/management/",)
# One of main's voting commands. It keeps its own receipt of a refusal, and turns a busy database into the page's
# refusal, only where it owns the transaction. Main's own pages wrap some of these; those are admitted by name
# in top_level_calls_admitted.json. A wrap that is not on that list is a fault.
COMMAND = "is one of main's commands that owns its transaction"
ADMITTED = Path(__file__).with_name("top_level_calls_admitted.json")
# Calls through an object (``service.record(...)``) are matched by name alone. These names are too common to match.
COMMON = {"get", "save", "filter", "create", "update", "delete", "first", "all", "execute", "read", "run", "send",
          "add", "close", "open", "write", "items", "values", "keys", "append", "format", "join", "count", "exists"}


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _opens_transaction(call):
    """``transaction.atomic()``, ``atomic()``, ``command_atomic()``, ``authority_atomic(...)`` and the like."""
    if not isinstance(call, ast.Call):
        return False
    name = _dotted(call.func) or ""
    return name.rsplit(".", 1)[-1].endswith("atomic")


def _is_durable(call):
    return _opens_transaction(call) and any(
        key.arg == "durable" and isinstance(key.value, ast.Constant) and key.value.value is True
        for key in call.keywords)


def _body_nodes(node):
    """Walk one lexical scope. A nested definition has its own calls and imports."""
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from _body_nodes(child)


def _refuses_open_transaction(function):
    """True where the function stops because a transaction is open: ``if connection.in_atomic_block: raise``,
    or ``_require(not connection.in_atomic_block ...)``. ``if not ...in_atomic_block`` is the opposite rule."""
    def positive(test):
        if isinstance(test, ast.Attribute):
            return test.attr == "in_atomic_block"
        if isinstance(test, ast.BoolOp):
            return any(positive(value) for value in test.values)
        return False

    def negative(test):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return positive(test.operand)
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
            return any(negative(value) for value in test.values)
        return False

    for node in _body_nodes(function):
        if isinstance(node, ast.If) and positive(node.test) and any(
                isinstance(inner, ast.Raise) for statement in node.body for inner in _body_nodes(statement)):
            return True
        if isinstance(node, ast.Call) and (_dotted(node.func) or "").rsplit(".", 1)[-1].lstrip("_") == "require" \
                and node.args and negative(node.args[0]):
            return True
    return False


class _Module:
    def __init__(self, path, name, tree):
        self.path, self.name, self.tree = path, name, tree
        self.names = {}       # local name -> dotted module, or (module, function)
        self.local_names = {}
        self.functions = {}   # "f" or "Class.f" -> node


def _module_name(path):
    return ".".join(path.with_suffix("").parts).removesuffix(".__init__")


def read(root=ROOT, sources=None):
    # Read every module. sources maps a path to replacement text, for checking a fault put back.
    modules = {}
    for top in READ:
        for file in sorted((root / top).rglob("*.py")):
            relative = file.relative_to(root)
            text_path = "/" + relative.as_posix()
            if any(part in text_path for part in SKIPPED):
                continue
            text = (sources or {}).get(relative.as_posix())
            if text is None:
                text = file.read_text(encoding="utf-8-sig")
            module = _Module(relative.as_posix(), _module_name(relative), ast.parse(text))
            modules[module.name] = module

    def imports(module, tree):
        names = {}
        for node in _body_nodes(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else \
                        alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    package = Path(module.path).parent.parts
                    if node.level > 1:
                        package = package[:1 - node.level]
                    base = ".".join((*package, base)).rstrip(".")
                for alias in node.names:
                    whole = f"{base}.{alias.name}"
                    names[alias.asname or alias.name] = whole if whole in modules else (base, alias.name)
        return names

    for module in modules.values():
        module.names = imports(module, module.tree)
        for node in module.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                module.functions[node.name] = node
            elif isinstance(node, ast.ClassDef):
                for inner in node.body:
                    if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        module.functions[f"{node.name}.{inner.name}"] = inner
        module.local_names = {name: imports(module, fun) for name, fun in module.functions.items()}
    return modules


def _targets(modules, by_name, module, owner, call):
    """The functions a call may reach, as (module name, function name) pairs."""
    func = call.func
    local = module.local_names.get(owner, {})
    if isinstance(func, ast.Name):
        if func.id in module.functions and func.id not in local:
            return [(module.name, func.id)]
        known = local.get(func.id, module.names.get(func.id))
        if isinstance(known, tuple) and known[0] in modules and known[1] in modules[known[0]].functions:
            return [known]
        return []
    if not isinstance(func, ast.Attribute):
        return []
    dotted = _dotted(func.value.func if isinstance(func.value, ast.Call) else func.value)
    if dotted:
        head, _, rest = dotted.partition(".")
        if head in ("self", "cls") and not rest and "." in owner:
            same = f"{owner.split('.')[0]}.{func.attr}"
            if same in module.functions:
                return [(module.name, same)]
        known = local.get(head, module.names.get(head))
        # A named class still identifies its method when that method has a common name.
        if known is None and not rest and f"{head}.{func.attr}" in module.functions:
            return [(module.name, f"{head}.{func.attr}")]
        if isinstance(known, tuple) and not rest and known[0] in modules:
            method = f"{known[1]}.{func.attr}"
            if method in modules[known[0]].functions:
                return [(known[0], method)]
        if isinstance(known, str):
            target = f"{known}.{rest}" if rest else known
            if target in modules:
                return [(target, func.attr)] if func.attr in modules[target].functions else []
            source, _, cls = target.rpartition(".")
            if source in modules and f"{cls}.{func.attr}" in modules[source].functions:
                return [(source, f"{cls}.{func.attr}")]
        if isinstance(known, tuple) and f"{known[0]}.{known[1]}" in modules:
            target = f"{known[0]}.{known[1]}"
            return [(target, func.attr)] if func.attr in modules[target].functions else []
    if func.attr in COMMON:
        return []
    # A call through an object: every method of that name. It counts only where all of them must be top-level.
    return [("?", func.attr)] if func.attr in by_name else []


def _placed(function, kind, opens):
    """Each node of one kind in a function, with whether a transaction is open around it there. Inner functions are skipped.

    opens says whether an expression, used after ``with``, opens a transaction."""
    found = []
    held = {target.id for node in _body_nodes(function) if isinstance(node, (ast.Assign, ast.AnnAssign))
            and opens(node.value) for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)}

    def walk(node, inside):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.Lambda) and (not inside or isinstance(node, ast.Call) and
                                                  (_dotted(node.func) or "").endswith("on_commit")):
                continue
            if isinstance(child, (ast.With, ast.AsyncWith)):
                # Python enters each manager before evaluating the following expression.
                opened = inside
                for item in child.items:
                    walk(item, opened)
                    expression = item.context_expr
                    opened = opened or opens(expression) or isinstance(expression, ast.Name) and expression.id in held
                for statement in child.body:
                    walk_statement(statement, opened)
                continue
            if isinstance(child, kind):
                found.append((child, inside))
            walk(child, inside)

    def walk_statement(statement, inside):
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(statement, (ast.With, ast.AsyncWith)):
            walk(ast.Module(body=[statement], type_ignores=[]), inside)
            return
        walk(statement, inside)

    decorated = any(_opens_transaction(d) or (_dotted(d) or "").endswith("atomic") for d in function.decorator_list)
    for statement in function.body:
        walk_statement(statement, decorated)
    return found


def faults(root=ROOT, sources=None, use_admitted=True, include_waiting=False):
    # Every fault as (file, line, the page's function, what it calls, why that must be top-level).
    modules = read(root, sources)
    by_name = {}
    for module in modules.values():
        for name in module.functions:
            if "." in name:
                by_name.setdefault(name.split(".")[1], []).append((module.name, name))
    calls, why, managers = {}, {}, set()

    def opener(module, name):
        """Whether an expression in this function opens a transaction: by its name, or as one of INTEVIA's own context managers."""
        def opens(expression):
            if _opens_transaction(expression):
                return True
            if not isinstance(expression, ast.Call):
                return False
            reach = [(place, one) for target, attr in _targets(modules, by_name, module, name, expression)
                     for place, one in (by_name[attr] if target == "?" else [(target, attr)])]
            return bool(reach) and managers.issuperset(reach)
        return opens

    written = [(module, name, function) for module in modules.values() for name, function in module.functions.items()
               if any((_dotted(one) or "").endswith("contextmanager") for one in function.decorator_list)]
    before = None
    while before != len(managers):  # One may open its transaction by way of another.
        before = len(managers)
        managers |= {(module.name, name) for module, name, function in written
                     if any(inside for _, inside in _placed(function, ast.Yield, opener(module, name)))}
    for module in modules.values():
        for name, function in module.functions.items():
            key = (module.name, name)
            calls[key] = [(call, inside, _targets(modules, by_name, module, name, call))
                          for call, inside in _placed(function, ast.Call, opener(module, name))]
            if any(_is_durable(node) for node in _body_nodes(function)):
                why[key] = "opens a durable transaction"
            elif _refuses_open_transaction(function):
                why[key] = "refuses an open transaction"
            elif any(isinstance(node, ast.Call) and (_dotted(node.func) or "") == "committee_refresh.atomic"
                     for node in _body_nodes(function)):
                why[key] = COMMAND

    def reached(targets):
        """The first top-level function among a call's targets, or None."""
        real = [target for target in targets if target[0] != "?"]
        for target in real:
            if target in why:
                return target
        loose = [target for target in targets if target[0] == "?"]
        for _, attr in loose:
            every = by_name.get(attr, [])
            if every and all(one in why for one in every):
                return every[0]
        return None

    def strict(key):
        return not why[key].endswith(COMMAND)

    changed = True
    while changed:
        changed = False
        for key, made in calls.items():
            if key in why and strict(key):
                continue
            hits = [hit for hit in (reached(targets) for _, _, targets in made) if hit]
            hit = next((one for one in hits if strict(one)), None) or (hits[0] if hits and key not in why else None)
            if hit:
                why[key] = f"calls {hit[0]}.{hit[1]}, which {why[hit].split(', which')[0]}"
                if not strict(hit):
                    why[key] = f"calls {hit[0]}.{hit[1]}, which {COMMAND}"
                changed = True
    listed = json.loads(ADMITTED.read_text(encoding="utf-8")) if use_admitted else {}
    admitted = _allowances(listed)
    waiting = {tuple(row) for row in listed.get("found_at_writing_not_ruled", [])}
    found = []
    for (module_name, name), made in calls.items():
        path = modules[module_name].path
        if not path.startswith(PAGES) or path.startswith(NOT_PAGES):
            continue
        for call, inside, targets in made:
            hit = reached(targets) if inside else None
            row = (path, name, f"{hit[0]}.{hit[1]}") if hit else None
            if hit and not strict(hit) and admitted[row]:
                admitted[row] -= 1
                continue
            if hit and row in waiting and not include_waiting:
                continue
            if hit:
                found.append((path, call.lineno, name, f"{hit[0]}.{hit[1]}", why[hit]))
    return sorted(set(found))


def _allowances(listed):
    """One site per admission, with a separate count for existing repeated calls."""
    permitted = Counter({tuple(row): 1 for row in listed.get("admitted", [])})
    for path, name, target, count in listed.get("site_counts", []):
        key = path, name, target
        if key not in permitted or type(count) is not int or count < 2:
            raise ValueError("Invalid top-level call site count")
        permitted[key] = count
    return permitted


def unmatched(root=ROOT):
    # Every unused site would let a wrap come back unseen.
    made = Counter((path, name, target) for path, _, name, target, reason in faults(root, use_admitted=False)
                   if reason.endswith(COMMAND))
    listed = _allowances(json.loads(ADMITTED.read_text(encoding="utf-8")))
    return sorted((listed - made).elements())


def lines(found):
    return [f"{path}:{line}: {name} calls {target} inside a transaction. {target} {reason}."
            for path, line, name, target, reason in found]


if __name__ == "__main__":
    report = lines(faults())
    known = [line for line in lines(faults(include_waiting=True)) if line not in report]
    for line in known:
        print("FOUND WHEN THE CHECK WAS WRITTEN, NOT YET RULED ON: " + line)
    print("\n".join(report) or "No new call to a top-level command or durable reader inside a transaction.")
    sys.exit(1 if report else 0)
