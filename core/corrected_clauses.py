"""Where a page uses a clause the Board has corrected, it says so and links to the right words.

The Board's review of the imported constitution (core/service_project_review.py) holds the corrections. A page
that follows a clause, such as a voting rule, an office or the Board's size, reads here whether that clause was
corrected. Nothing is changed by this: the page still shows what INTEVIA holds, and says the clause was corrected.
"""
import logging

from django.urls import reverse

from core import models
from core.founding import constitution_import, constitution_words

log = logging.getLogger(__name__)
# A corrected clause that sets a voting rule is still counted as it was recorded: main keeps a setting tied to its
# clause while the clause's version is in force, and a confirmed copy makes no new version (direction 150).
STILL_COUNTED = "The Board corrected this clause. Votes are still counted by the earlier words."
SIZE_AND_TERM = {"board_min": "your Board's smallest size", "board_max": "your Board's largest size",
                 "board_both": "your Board's size", "term": "a trustee's term"}


def read(organisation_uuid):
    """Each corrected clause by its number: the sentence and the address of its right words. Empty where none."""
    try:
        from core import service_project_review
        right = service_project_review.right_words(organisation_uuid)
        if not right or not right["by_clause"]:
            return {}
        organisation = models.LivingOrganism.objects.get(organism_id=organisation_uuid)
        copy = constitution_import.approved(organisation)
        numbers = {mark: clause.number for mark, clause in constitution_words._kept(copy)} if copy else {}
        page = reverse("organisation_law_version",
                       args=[organisation_uuid, constitution_words.names(organisation_uuid)["binding"], 1])
        # The amber words go once main counts by the right words: the review's vote carries the corrected rule for
        # the Board's own clauses (direction 162). Where that cannot be told, they stay.
        from core import corrected_rules
        differs = corrected_rules.still_differs(organisation_uuid)
        return {numbers[mark]: {"line": f"The Board corrected this clause on {right['on']}", "url": f"{page}#clause-{mark}",
                                "clause": numbers[mark],
                                "counted": STILL_COUNTED if differs is None or _article(numbers[mark]) in differs else ""}
                for mark, _ in right["by_clause"] if mark in numbers}
    except Exception as exc:
        # A page stands without the note. It never says a clause is uncorrected; it only says nothing.
        log.error("Corrected clauses could not be read. %s", type(exc).__name__)
        return {}


def _article(number):
    return str(number).strip()


def note(corrected, cited):
    """The note for a clause as a page cites it: "14", "14.3" or "14 · CHAIR" all belong to clause 14."""
    if not corrected or not cited:
        return None
    cited = str(cited).split(" · ")[0].strip()
    return corrected.get(cited) or corrected.get(cited.split(".")[0].split("(")[0].strip())


def size_and_term(organisation_uuid, corrected=None):
    """For the Board's page: a line for each corrected clause that the Board's size or a trustee's term was read from."""
    corrected = read(organisation_uuid) if corrected is None else corrected
    if not corrected:
        return []
    organisation = models.LivingOrganism.objects.filter(organism_id=organisation_uuid).first()
    copy = organisation and constitution_import.approved(organisation)
    if not copy:
        return []
    said, seen = [], set()
    for fact in copy.facts.select_related("clause").filter(key__in=SIZE_AND_TERM, clause__isnull=False):
        found = note(corrected, fact.clause.number)
        if found and (fact.key, fact.clause.number) not in seen:
            seen.add((fact.key, fact.clause.number))
            said.append({"words": f"Clause {fact.clause.number} sets {SIZE_AND_TERM[fact.key]}. {found['line']}.",
                         "url": found["url"]})
    return said
