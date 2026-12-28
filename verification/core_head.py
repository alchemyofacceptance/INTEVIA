"""The joined migrations keep their original numbers. The offline route cannot import Django settings."""

# Only this stretch is out of filename order. Use full names so an unknown head still needs a declaration.
JOINED = (
    "0301_a_private_page_with_the_decision",
    "0320_nomination_and_answer_history",
    "0280_a_number_that_cannot_be_right",
    "0281_every_page_of_a_clause",
    "0282_what_the_founder_did_to_a_clause",
    "0283_why_a_number_is_not_offered",
    "0284_a_clause_can_be_read_again",
    "0300_what_a_casting_vote_means",
    "0285_an_answer_and_the_words_it_was_given_to",
    "0302_are_you_yourself_on_that_board",
    "0303_the_organisation_coordinator_opens_the_board",
    "0304_the_organisation_coordinator_asks_the_board",
)
_ORDER = {name: ("0280", index) for index, name in enumerate(JOINED)}


def core_head(names):
    """Return the last migration in dependency order, including at a partial forward checkpoint."""
    return max(names, key=lambda name: _ORDER.get(name, (name, 0)), default=None)
