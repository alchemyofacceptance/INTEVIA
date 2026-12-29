"""CI scope for the S015 step: the test modules left out of CI, and the split of the rest into parts.

The Human Governor ruled on 1 Dec 2026 that no CI run may take more than an hour (target under 45 minutes), and
that front-end pages and journeys, which his use-case testing in Alpha covers, leave CI (groups A and B in
ci_scope.json). Excluded modules stay in tests/ because kept modules import helpers from them; they are only left
out of the S015 step's collection and run.

Within an excluded module, the methods listed in "retained" stay in CI: GPT Astra's essential-coverage check of
1 Dec 2026 named them as hidden-risk claims (authority, privacy and disclosure, record integrity, migrations and
database guards, escaping) that no kept test proves.

Membership is decided before placement. "assign" places kept modules. In version 2, "assign_retained" places
only the listed methods of an excluded module together. Unassigned modules use their stable name hash, so new
files are included. Collection and execution share this selection.

Version 3 (landing A, 25 Dec 2026, captures YI, YK, YM and ZP) adds the second set. "archived" names, group by
group, every test that left the landing run and waits for a sweep. "open_groups" names the groups whose modules were
left out whole before that day (A and B): only there may a test be on no list. In every other excluded module each
collected test must be on "retained" (it runs at every landing) or on "archived" (it runs in a sweep); a test on
neither stops the run before any part starts, and so does a listed name that matches no collected test.

The older rule belongs to the modules left out on 1 December, and to them by name (LEGACY_MODULES): no other module can
be put under an open group. "kept_before" names every test that was kept in CI from those modules. Each must be on
"retained", on "archived", or under "departures" with the reason it left; a name on none of them stops the run. A test
listed there later joins "kept_before" too, so it is held in the same way.

Version 4 (landing B, captures ZQ and ZR) adds the full run's own map. "full" gives its number of paths and places
whole modules on them. When INTEVIA_S015_SET is "full", the selection is the landing set and the archived set
together, split by that map; the tests of the open groups that are on no list stay out, and the record counts them.
The full run has a workflow of its own; the release run never sets this variable. Every check of version 3 holds for
version 4 word for word, whichever set is asked for. So does the check of the map: a name on it that holds no test stops
a landing too, so that a module removed or renamed is refused where the change is made and not weeks later.

Version 5 (direction 535) names the previously unlisted tests of the open modules in "known_omissions".
They still run in neither set. Now a collected test in an open module must be named as retained, archived,
a known omission, or a previously kept test with a recorded departure. A known omission must still match
a collected test. Versions 3 and 4 keep their original rules; the earlier guards also apply to version 5.

The selection applies only when INTEVIA_CI_SCOPE is "1" (set by the route for its S015 step). INTEVIA_S015_PART,
"k/N", picks one part; without it, every kept module runs.
"""
import hashlib
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
SCOPE_FILE = os.path.join(HERE, "ci_scope.json")
SCOPE_ENV = "INTEVIA_CI_SCOPE"
PART_ENV = "INTEVIA_S015_PART"
SET_ENV = "INTEVIA_S015_SET"
FULL = "full"
FULL_PARTS_LIMIT = 256
MODULE_NAME = re.compile(r"test_[a-z0-9_]+")
FULL_UNIT = re.compile(r"test_[a-z0-9_]+(\.[A-Za-z_]\w*)?")
PART_VALUE = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")
# The modules left out whole on 1 December 2026, as main 737e4f43 names them. Only these may belong to an open group.
LEGACY_MODULES = frozenset("""
    test_board_discussion_readers test_c500_bundle test_c500_care_guidance test_c500_claim_materialiser
    test_c500_committee_refresh test_c500_deadline_settlement test_c500_decision_pages test_c500_delivery
    test_c500_division test_c500_editions test_c500_film_record test_c500_followups test_c500_guidance_audiences
    test_c500_http_adoption_delivery test_c500_independent test_c500_law_plan test_c500_library_plan
    test_c500_lost_response test_c500_mandates test_c500_office_journeys test_c500_office_policy_history
    test_c500_pages test_c500_pair_clarity test_c500_payment_approval test_c500_payment_gap test_c500_recovery
    test_c500_release_boundaries test_c500_released_restart test_c500_released_result_words test_c500_settled_policy
    test_c500_start test_c594_forms test_c594_forum test_c594_navigation test_c594_paging test_c594_review
    test_c594_topics test_f0_ui test_policy_adoption_pages test_policy_result_links test_policy_revision_pages
    test_policy_vote_pages test_uc1_appearance test_uc1_board_office_route test_uc1_button_family
    test_uc1_circle_description test_uc1_office_chooser test_uc1_office_display test_uc1_office_page
    test_uc1_office_parts test_uc1_office_timeline test_uc1_organisation_pages test_uc1_render test_uc1_routed_fixes
    test_uc2_ballot_page test_uc2_board_page_row test_uc2_closed_vote_ring test_uc2_due_result test_uc2_law_pages
    test_uc2_pages test_uc2_payment_result test_uc2_post_edit test_uc2_posts_who_when test_uc2_result_cards
    test_uc2_result_tests test_uc2_vote_ring test_uc2_vote_rule test_uc4_settings_page test_utb_office_timeline
""".split())


class ScopeError(ValueError):
    pass


def load_scope(path=SCOPE_FILE):
    """Read ci_scope.json and refuse anything that is not exactly the declared shape."""
    with open(path, encoding="utf-8") as handle:
        scope = json.load(handle)
    required = {"version", "rulings", "groups", "parts", "timing_source", "excluded", "retained", "assign"}
    if not isinstance(scope, dict) or type(scope.get("version")) is not int or scope["version"] not in (1, 2, 3, 4, 5):
        raise ScopeError("ci_scope.json must declare version 1, 2, 3, 4 or 5.")
    if scope["version"] >= 2:
        required.add("assign_retained")
    if scope["version"] >= 3:
        required.update(("archived", "open_groups", "kept_before", "departures"))
    if scope["version"] >= 4:
        required.add("full")
    if scope["version"] >= 5:
        required.add("known_omissions")
    if set(scope) != required:
        raise ScopeError("ci_scope.json does not have the declared keys for version %d." % scope["version"])
    parts = scope["parts"]
    if not isinstance(parts, int) or isinstance(parts, bool) or not 1 <= parts <= 17:
        raise ScopeError("ci_scope.json parts must be a whole number from 1 to 17")
    groups = scope["groups"]
    if not isinstance(groups, dict) or not groups:
        raise ScopeError("ci_scope.json groups must name each exclusion group")
    for name, group in scope["excluded"].items():
        if not MODULE_NAME.fullmatch(name) or group not in groups:
            raise ScopeError("excluded module %r is malformed or names an unknown group" % name)
    retained = scope["retained"]
    if not isinstance(retained, list) or len(set(retained)) != len(retained):
        raise ScopeError("ci_scope.json retained must be a list of distinct test ids")
    for test_id in retained:
        if not isinstance(test_id, str) or module_of(test_id) not in scope["excluded"] or test_id.count(".") != 2:
            raise ScopeError("retained test %r is not module.Class.method in an excluded module" % (test_id,))
    for name, part in scope["assign"].items():
        if not MODULE_NAME.fullmatch(name) or not isinstance(part, int) or isinstance(part, bool) or not 1 <= part <= parts:
            raise ScopeError("assigned module %r is malformed or names a part outside 1..%d" % (name, parts))
        if name in scope["excluded"]:
            raise ScopeError("module %r is both excluded and assigned" % name)
    placements = scope.get("assign_retained", {})
    if not isinstance(placements, dict):
        raise ScopeError("ci_scope.json assign_retained must map excluded modules to part numbers.")
    retained_modules = {module_of(test_id) for test_id in retained}
    for name, part in placements.items():
        if name not in retained_modules:
            raise ScopeError("Module %r must be excluded and have a retained test before placement." % name)
        if type(part) is not int or not 1 <= part <= parts:
            raise ScopeError("Retained module %r needs a whole part number from 1 to %d." % (name, parts))
    if scope["version"] >= 3:
        _check_archived(scope)
        _check_kept_before(scope)
    if scope["version"] >= 4:
        _check_full(scope)
    if scope["version"] >= 5:
        _check_known_omissions(scope)
    return scope


def _check_full(scope):
    """Version 4: the full run's map places whole modules, or the whole classes of a module too heavy for one path."""
    full = scope["full"]
    if not isinstance(full, dict) or set(full) != {"parts", "assign"}:
        raise ScopeError("ci_scope.json full must hold exactly parts and assign.")
    parts, assign = full["parts"], full["assign"]
    if type(parts) is not int or not 1 <= parts <= FULL_PARTS_LIMIT:
        raise ScopeError("ci_scope.json full parts must be a whole number from 1 to %d." % FULL_PARTS_LIMIT)
    if not isinstance(assign, dict):
        raise ScopeError("ci_scope.json full assign must map test modules or classes to path numbers.")
    for name, part in assign.items():
        if not FULL_UNIT.fullmatch(name) or type(part) is not int or not 1 <= part <= parts:
            raise ScopeError("full run unit %r is malformed or names a path outside 1..%d" % (name, parts))
    empty = sorted(set(range(1, parts + 1)) - set(assign.values()))
    if empty:
        raise ScopeError("full run path %d holds nothing." % empty[0])


def _check_archived(scope):
    """Version 3: the second set is named test by test, in groups, and overlaps nothing."""
    groups, archived, open_groups = scope["groups"], scope["archived"], scope["open_groups"]
    if (not isinstance(open_groups, list)
            or any(not isinstance(name, str) or name not in groups for name in open_groups)
            or len(set(open_groups)) != len(open_groups)):
        raise ScopeError("ci_scope.json open_groups must be a list of distinct, declared groups.")
    if not isinstance(archived, dict):
        raise ScopeError("ci_scope.json archived must map a declared group to its list of test ids.")
    seen, retained = set(), set(scope["retained"])
    for group, names in archived.items():
        if (not isinstance(group, str) or group not in groups or group in open_groups
                or not isinstance(names, list) or not names):
            raise ScopeError("archived group %r must be a declared, closed group with a list of test ids." % (group,))
        for test_id in names:
            if not isinstance(test_id, str) or test_id.count(".") != 2 or module_of(test_id) not in scope["excluded"]:
                raise ScopeError("archived test %r is not module.Class.method in an excluded module" % (test_id,))
            if test_id in retained:
                raise ScopeError("test %s is on both lists, retained and archived (group %s)." % (test_id, group))
            if test_id in seen:
                raise ScopeError("archived test %s is listed twice." % test_id)
            seen.add(test_id)


def _check_kept_before(scope):
    """Version 3: the older rule is bound to its modules by name, and no test kept there before leaves unseen."""
    excluded, before, departures = scope["excluded"], scope["kept_before"], scope["departures"]
    open_modules = {name for name, group in excluded.items() if group in scope["open_groups"]}
    strange = sorted(open_modules - LEGACY_MODULES)
    if strange:
        raise ScopeError("module %s was not left out on 1 December 2026, so it cannot be in an open group. Give it a "
                         "closed group and list its tests." % strange[0])
    if (not isinstance(before, list) or any(not isinstance(name, str) or name.count(".") != 2 for name in before)
            or len(set(before)) != len(before)):
        raise ScopeError("ci_scope.json kept_before must be a list of distinct module.Class.method names.")
    if not isinstance(departures, dict) or any(not isinstance(why, str) or not why.strip() for why in departures.values()):
        raise ScopeError("ci_scope.json departures must give a reason in words for each test that left.")
    listed = set(scope["retained"]) | set(archived_ids(scope))
    wrong = sorted(name for name in departures if name not in before or name in listed)
    if wrong:
        raise ScopeError("departed test %s must be on kept_before and on neither list." % wrong[0])
    unheld = sorted(name for name in listed - set(before) if module_of(name) in open_modules)
    if unheld:
        raise ScopeError("%d listed test(s) of an open module are not on kept_before (first: %s). Add it there too, so "
                         "that it cannot leave unseen." % (len(unheld), unheld[0]))
    gone = [name for name in before if module_of(name) in excluded and name not in listed and name not in departures]
    if gone:
        raise ScopeError("%d test(s) kept before are on neither list (first: %s). Put it on retained or on archived, or "
                         "write why it left under departures." % (len(gone), gone[0]))


def _check_known_omissions(scope):
    """Only named methods of the original open modules, on neither run list, may be known omissions."""
    names = scope["known_omissions"]
    if (not isinstance(names, list)
            or any(not isinstance(name, str) or name.count(".") != 2 for name in names)
            or len(set(names)) != len(names)):
        raise ScopeError("ci_scope.json known_omissions must be a list of distinct module.Class.method names.")
    listed = set(scope["retained"]) | set(archived_ids(scope))
    for name in names:
        if scope["excluded"].get(module_of(name)) not in scope["open_groups"]:
            raise ScopeError("known omission %s must be a test of an open module." % name)
        if name in listed:
            raise ScopeError("known omission %s is also on retained or archived. Keep it on only one list." % name)


def archived_ids(scope):
    """The second set in its listed order, group by group. Empty before version 3."""
    return [test_id for names in scope.get("archived", {}).values() for test_id in names]


def _check_listed(ids, scope, retained):
    """Version 3, before any part runs: no test leaves the landing run unless a list says so by name."""
    archived = archived_ids(scope)
    collected = {canonical(test_id) for test_id in ids}
    missing = [test_id for test_id in archived if test_id not in collected]
    if missing:
        raise ScopeError("%d archived test(s) match no collected test (first: %s). Correct the archived list."
                         % (len(missing), missing[0]))
    listed, open_groups = retained | set(archived), set(scope["open_groups"])
    unlisted = [canonical(test_id) for test_id in ids
                if module_of(test_id) in scope["excluded"]
                and scope["excluded"][module_of(test_id)] not in open_groups
                and canonical(test_id) not in listed]
    if unlisted:
        raise ScopeError("%d test(s) of an excluded module are on no list (first: %s). Put it on retained to run it "
                         "at every landing, or on archived to run it in the sweeps." % (len(unlisted), unlisted[0]))
    if scope["version"] >= 5:
        known = set(scope["known_omissions"])
        missing = sorted(known - collected)
        if missing:
            raise ScopeError("%d known omission(s) match no collected test (first: %s). "
                             "Correct known_omissions in verification/ci_scope.json." % (len(missing), missing[0]))
        named = listed | known | set(scope["departures"])
        unseen = [canonical(test_id) for test_id in ids
                  if module_of(test_id) in scope["excluded"] and canonical(test_id) not in named]
        if unseen:
            raise ScopeError("%d test(s) of an excluded module are on no list (first: %s). "
                             "In verification/ci_scope.json, put it on retained to run it at every landing, "
                             "or on archived to run it in the sweeps; name an approved omission under known_omissions."
                             % (len(unseen), unseen[0]))


def canonical(test_id):
    """A collected id without the tests. prefix, so both spellings of one method compare equal."""
    return test_id[len("tests."):] if test_id.startswith("tests.") else test_id


def in_ci(test_id, scope, retained):
    return module_of(test_id) not in scope["excluded"] or canonical(test_id) in retained


def module_of(test_id):
    """The test module of a collected test id, with or without the tests. prefix."""
    parts = test_id.split(".")
    return parts[1] if parts[0] == "tests" and len(parts) > 1 else parts[0]


def part_of(module, scope):
    assigned = scope["assign"].get(module)
    if assigned is None:
        assigned = scope.get("assign_retained", {}).get(module)
    if assigned is not None:
        return assigned
    return int(hashlib.sha256(module.encode("utf-8")).hexdigest(), 16) % scope["parts"] + 1


def parse_part(value, scope, declared=None):
    """Read "k/N"; N must equal the declared number of parts."""
    declared = scope["parts"] if declared is None else declared
    match = PART_VALUE.fullmatch(value or "")
    if not match:
        raise ScopeError("%s must be k/N, got %r" % (PART_ENV, value))
    part, total = int(match.group(1)), int(match.group(2))
    if total != declared or not 1 <= part <= total:
        raise ScopeError("%s=%s does not match the declared %d parts" % (PART_ENV, value, declared))
    return part


def full_units(test_id):
    """The two names a test can be placed by on the full run's map: its class, then its module."""
    module, _, rest = canonical(test_id).partition(".")
    return module + "." + rest.split(".")[0], module


def full_part_of(test_id, scope):
    """The full run's path for a test: by its class if the map names it, else by its module. A module that is not
    on the map yet goes by its stable name hash, so a new file still runs."""
    full = scope["full"]
    for unit in full_units(test_id):
        if unit in full["assign"]:
            return full["assign"][unit]
    return int(hashlib.sha256(module_of(test_id).encode("utf-8")).hexdigest(), 16) % full["parts"] + 1


def _check_full_names(ids, scope, retained):
    # Version 4, whichever set is asked for: every name on the full run's map still holds a test of the full set
    archived = set(archived_ids(scope))
    kept = [t for t in ids if in_ci(t, scope, retained) or canonical(t) in archived]
    # A test file that could not load is not a removed one: the collection names it, and it must stay on the map.
    marker = "unittest.loader._FailedTest."
    unread = {module_of(t.removeprefix(marker)) for t in ids if t.startswith(marker)}
    stale = sorted(name for name in set(scope["full"]["assign"]) - {unit for t in kept for unit in full_units(t)}
                   if module_of(name) not in unread)
    if stale:
        raise ScopeError("%d name(s) on the full run's map hold no test of the full run (first: %s). In "
                         "verification/ci_scope.json, under full, then assign: take out a module or class that was "
                         "removed. If it was renamed, put its new name there with the same path number."
                         % (len(stale), stale[0]))
    return kept


def _select_full(kept, scope, raw):
    """The full run: the landing set and the archived set together, on the full run's own paths."""
    if scope.get("version") not in (4, 5):
        raise ScopeError("%s=%s needs ci_scope.json version 4, which holds the full run's map." % (SET_ENV, FULL))
    total = scope["full"]["parts"]
    part = parse_part(raw, scope, total) if raw else None
    selected = kept if part is None else [t for t in kept if full_part_of(t, scope) == part]
    return kept, selected, "%d/%d" % (part, total) if part else None


def digest(ids):
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()


def select(ids, environ=None):
    """Return (selected ids, record). Without the scope switch, every id is returned and the record is None."""
    environ = os.environ if environ is None else environ
    if environ.get(SCOPE_ENV) != "1":
        return list(ids), None
    scope = load_scope()
    retained = set(scope["retained"])
    # Fable's CI1H review M1: a retained method that matches no collected test must stop the run, so a renamed or
    # moved method cannot leave CI with a green check.
    missing = sorted(retained - {canonical(test_id) for test_id in ids})
    if missing:
        raise ScopeError("%d retained test(s) match no collected test (first: %s)" % (len(missing), missing[0]))
    if scope.get("version") in (3, 4, 5):
        _check_listed(ids, scope, retained)
    full = _check_full_names(ids, scope, retained) if scope.get("version") in (4, 5) else None
    raw = environ.get(PART_ENV)
    chosen = environ.get(SET_ENV) or None
    if chosen not in (None, FULL):
        raise ScopeError("%s must be absent or %r, got %r" % (SET_ENV, FULL, chosen))
    if chosen == FULL:
        kept, selected, label = _select_full(full, scope, raw)
    else:
        kept = [test_id for test_id in ids if in_ci(test_id, scope, retained)]
        part = parse_part(raw, scope) if raw else None
        selected = kept if part is None else [t for t in kept if part_of(module_of(t), scope) == part]
        label = "%d/%d" % (part, scope["parts"]) if part else None
    record = {
        "part": label,
        "excluded_modules": sorted(scope["excluded"]),
        "excluded_count": len(ids) - len(kept),
        "retained_count": sum(1 for t in kept if module_of(t) in scope["excluded"]),
        "archived_count": len(archived_ids(scope)),
        "discovered_ids": list(ids),
        "kept_count": len(kept),
        "kept_digest": digest(kept),
        "kept_ids": kept,
        "selected_count": len(selected),
        "selected_digest": digest(selected),
    }
    if chosen == FULL:
        record["set"] = FULL
    return selected, record
