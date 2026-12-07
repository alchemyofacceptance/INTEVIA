"""Ruled Circle birth notices and editable corrections for an admitted caller."""

from src.intevia.services.circle_participation import CircleAccessRefused


# Item 164: outcome, reason, effect, next action, help. No markup.
_NOTICES = {
    "R37": (
        "Enter a Circle name.",
        "People need a name to recognise the Circle.",
        "No Circle was created. We’ve kept your other answers.",
        "Enter the full name, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R38": (
        "The Circle name is too long.",
        "The limit is 90 characters.",
        "No Circle was created. We’ve kept your answers.",
        "Shorten the name, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R39": (
        "Enter a purpose.",
        "People need to know what the Circle will do.",
        "No Circle was created. We’ve kept your other answers.",
        "Describe the Circle’s purpose, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R40": (
        "The purpose is too long.",
        "The limit is 240 characters.",
        "No Circle was created. We’ve kept your answers.",
        "Shorten the purpose, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R41": (
        "The short label is missing.",
        "Each Circle needs a short label so people can find it on a small screen.",
        "No Circle was created. We’ve kept your other answers.",
        "Enter a short label of up to 14 characters, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R42": (
        "The short label has a space in it.",
        "A short label cannot contain spaces.",
        "No Circle was created. We’ve kept your answers.",
        "Try ‘River-Team’ instead of ‘River Team’, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R43": (
        "Check the short label.",
        "Use letters or digits, with a single hyphen between parts.",
        "No Circle was created. We’ve kept your answers.",
        "Change the short label, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R44": (
        "The short label is too long.",
        "The limit is 14 characters so the short label can fit on a small screen.",
        "No Circle was created. We’ve kept your answers.",
        "Shorten the short label to 14 characters or fewer, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R45": (
        "Choose another short label.",
        "This short label is reserved to help people recognise official services.",
        "No Circle was created. We’ve kept your answers.",
        "Enter a different short label, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R46": (
        "Choose another Circle name.",
        "This name could be mistaken for an official service.",
        "No Circle was created. We’ve kept your answers.",
        "Enter a different Circle name, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R49": (
        "Choose another Circle name and short label.",
        "They could be mistaken for an official service.",
        "No Circle was created. We’ve kept your answers.",
        "Change both fields, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R53": (
        "Another Circle here already uses the short label ‘{label}’.",
        "The Circle is called ‘{full}’.",
        "No Circle was created. We’ve kept your other answers and put ‘{suggestion}’ in the short label field.",
        "Keep this suggestion or enter another short label, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R55": (
        "The short label ‘{label}’ is already taken.",
        "The Circle called ‘{full}’ used it.",
        "No Circle was created. We’ve kept your other answers and put ‘{suggestion}’ in the short label field.",
        "Keep this suggestion or enter another short label, then choose Create Circle.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R59": (
        "You can no longer create this Circle.",
        "Only a current Organisation Coordinator can create a Circle.",
        "No Circle was created. This form is now closed.",
        "Go back to Organisation to see what you can do now.",
        "If you think your role is wrong, contact an Organisation Coordinator.",
    ),
    "R60": (
        "This organisation has reached its Circle allowance.",
        "The Free allowance covers nine Circles, including the Board.",
        "No Circle was created.",
        "Open the organisation to see its Circles.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R61": (
        "We could not check the Circle allowance.",
        "The allowance record is unavailable.",
        "No Circle was created.",
        "Open the organisation and try again later.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R62": (
        "We could not use this form again.",
        "The details have changed.",
        "This attempt made no change.",
        "Open the organisation and check its Circles before starting again.",
        "If you need help, contact an Organisation Coordinator.",
    ),
    "R63": (
        "Page unavailable",
        "INTEVIA could not open this page. To protect privacy, INTEVIA does not say whether the page exists or who can read it.",
        "This request changed nothing.",
        "Your organisations in INTEVIA",
        "If you think you should have access, contact an Organisation Coordinator.",
    ),
}

# The two protected names share each field's public explanation.
_SAME = {"R47": "R46", "R48": "R45", "R54": "R53", "R56": "R53", "R57": "R53"}


class BirthRefused(CircleAccessRefused):
    """A Circle birth refusal with a five-part notice.

    Keep the original code and suggestion. Use _SAME to
    find shared notice text. An unknown code raises KeyError.
    Format the five parts with the short label, full name
    and suggestion where needed. For R60 only, a non-empty
    allowance_reason replaces the second part.

    Store the tuple in parts and join it with spaces for
    the exception message. Leave extra_sentence as None
    for a possible later subscription sentence (C1-750).

    A subclass of CircleAccessRefused. label, full,
    suggestion and allowance_reason are keyword-only and
    default to None; a notice that needs one prints "None"
    if it is not given.
    """
    def __init__(self, code, *, label=None, full=None, suggestion=None, allowance_reason=None):
        self.code = code
        self.suggestion = suggestion
        self.parts = tuple(
            part.format(label=label, full=full, suggestion=suggestion)
            for part in _NOTICES[_SAME.get(code, code)]
        )
        if code == "R60" and allowance_reason:
            self.parts = (self.parts[0], allowance_reason, *self.parts[2:])
        # C1-750: keep any future authorised subscription sentence separate.
        self.extra_sentence = None
        super().__init__(" ".join(self.parts))


FIXED_CLASH = (
    "This Circle cannot be created. Another Circle here already uses its fixed short label. "
    "No Circle was created. Check the organisation’s Circles before trying again. "
    "If you need help, contact an Organisation Coordinator."
)
