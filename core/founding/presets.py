"""The starting settings an organisation is born with, held as data. The founder's answers pick one."""

CHARITY_WITH_A_BOARD = "CHARITY_WITH_A_BOARD"
TEACHING_PRACTICE = "TEACHING_PRACTICE"

# Each preset carries a name and a version, so a setting can say where it came from.
# Voting is off in both until the people who vote are in place. Applications stay
# closed and unlisted until the founder opens them on the Birth page.
PRESETS = {
    CHARITY_WITH_A_BOARD: {
        "name": "Charity with a Board", "version": 1,
        "governance_enabled": True, "cq_active": False,
        "applications_open": False, "directory_listed": False, "care_assistance": True,
    },
    TEACHING_PRACTICE: {
        "name": "Teaching practice", "version": 1,
        "governance_enabled": False, "cq_active": False,
        "applications_open": False, "directory_listed": False, "care_assistance": True,
    },
}


def for_answers(*, board):
    return PRESETS[CHARITY_WITH_A_BOARD if board else TEACHING_PRACTICE]
