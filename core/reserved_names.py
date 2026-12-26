"""Names reserved by INTEVIA: one list, in one place, for every check on a username, a person's name and an
organisation's name (rulings C1-238, BJ, BK, BL, WZ1, XA1, XB).

A Circle's own name and short label are checked in the database by public.u4_label_rules (migration 0144),
which keeps its own SQL: "Care" at the start of a Circle's name, and INTEVIA anywhere in it. Nothing here
changes that rule.

Nothing here changes a name already on a site. check_reserved_names lists any.
"""
import hashlib
import os
import unicodedata
from functools import lru_cache
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.crypto import constant_time_compare

from core import root_genesis_contract as contract
from core.care_identity import RESERVED_NAME as CARE_WORDS

# The one setting that says whose the founder's name is (direction 226): his own email address, typed on the site by
# him, as he types every secret. "SECRET" is in its name because Django's error page blots out such names. It is read
# where it is used, is in no settings module, and is never printed, logged, shown or returned.
FOUNDER_ADDRESS = "INTEVIA_FOUNDER_SECRET_ADDRESS"

INTEVIA_WORDS = ("\"INTEVIA\" is reserved, so that people can trust a message from INTEVIA. Nothing was registered or "
                 "changed. Choose another name and try again.")
ROLE_WORDS = ("That name is reserved, because it is the name of one of INTEVIA's own Circles or offices, and people "
              "must be able to trust a message from INTEVIA. Nothing was registered or changed. Choose another name "
              "and try again.")
ORGANISATION_WORDS = ("\"INTEVIA\" is reserved, so that people can trust a message from INTEVIA. Choose another name "
                      "for your organisation.")

# Letters of other alphabets that look like the letters of INTEVIA (Cyrillic a, e, i, t and izhitsa for v;
# Greek alpha, epsilon, iota, tau and nu for v), and letters written as numbers and signs (ruling XB). A digit
# is read as a letter for the comparison alone: the name a person typed is never changed.
LOOKS_LIKE = str.maketrans({"\u0430": "a", "\u0435": "e", "\u0456": "i", "\u0442": "t", "\u0475": "v",
                            "\u03b1": "a", "\u03b5": "e", "\u03b9": "i", "\u03c4": "t", "\u03bd": "v",
                            "1": "i", "!": "i", "|": "i", "3": "e", "4": "a", "@": "a", "7": "t", "+": "t",
                            "0": "o", "5": "s", "$": "s"})
# INTEVIA's offices come from the founding contract's own reserved codes. "Founder and Steward" is how the first
# is written out. The bare word Steward is left free: it is a real name, and ruling XB does not list it.
OFFICES = ("Founder and Steward",)
FREE = ("steward",)
_INVOCATIONS = Path(__file__).parent / "root_invocations"


def folded(text):
    """Gives the form in which a name is compared: look-alike letters and signs read as Latin letters, without
    capitals, spaces, dots, hyphens or underscores. Anything that is not text gives an empty string."""
    # A name as it is compared: NFKC, casefolded, look-alike letters as their Latin letter, and every space,
    # dot, hyphen and underscore taken out. "I N T E V I A" and "intevia.support" both hold "intevia".
    if not isinstance(text, str):
        return ""
    plain = unicodedata.normalize("NFKC", text).casefold().translate(LOOKS_LIKE)
    return "".join(c for c in plain if not (c.isspace() or c in "._-\u2010\u2011\u2012\u2013\u2014"))


def holds_intevia(text):
    """Says whether a name, in its compared form, holds INTEVIA anywhere."""
    return "intevia" in folded(text)


def circle_names():
    """Lists the names and short labels of INTEVIA's own Circles, without a leading word INTEVIA, taken from the
    list that opens them."""
    # INTEVIA's own Circles, from the list that opens them, so that a new Circle is covered by itself.
    from src.intevia.services import root_circles
    names = [name for name, _ in root_circles.INVENTORY] + list(root_circles.SHORT_LABELS.values())
    return tuple(name[len("INTEVIA "):] if name.startswith("INTEVIA ") else name for name in names)


@lru_cache(maxsize=1)
def _voices():
    """Gives, in compared form, each whole name that speaks for INTEVIA: its Circles followed by the word Circle,
    and its offices. The bare word Steward is left free."""
    # Every whole name that is one of INTEVIA's Circles followed by the word Circle (full names and short
    # labels), or one of INTEVIA's own offices. Held folded, so spacing and capitals do not matter. Offices
    # that every organisation has (Organisation Coordinator, Chair, Treasurer) are not here.
    offices = [code[len("INTEVIA_"):].replace("_", " ") for code in contract.RESERVED] + list(OFFICES)
    circles = [name + " Circle" for name in circle_names()]
    whole = {folded(name) for name in (*circles, *offices)} | {folded(name.replace(" and ", " ")) for name in circles}
    return frozenset(whole - {folded(name) for name in FREE})


def reads_as_intevias_voice(text):
    """Says whether the whole name is one of INTEVIA's Circles followed by Circle, or one of its offices. A name
    that only contains such words is not. The bare word Steward is free."""
    # True where the whole name is one of INTEVIA's Circles followed by Circle, or one of INTEVIA's offices.
    # "Support" alone and "Support Team" are free; so is a name that merely holds such a word.
    return folded(text) in _voices()


def reads_as_care(text):
    """Says whether the reserved name CARE, look-alike characters included, is the whole name or its first word.
    Longer words such as Carey or Caretaker are allowed, as is care later in a name."""
    # CARE as a person's whole name or as its first word (CARE Team, care_support, C4RE), as for a Circle's name
    # (BJ). Carey, Caretaker and Community Care are other words and are allowed.
    if not isinstance(text, str):
        return False
    plain = unicodedata.normalize("NFKC", text).casefold().translate(LOOKS_LIKE)
    words = "".join(c if c.isalnum() else " " for c in plain).split()
    return bool(words) and words[0] == "care"


def this_site():
    """Gives this site's name as a founding instruction writes it: the Fly application's name, the PC's name under
    the Alpha settings, or None."""
    # The name this site carries on the "Site:" line of its founding instruction, or None.
    from django.conf import settings
    if os.environ.get("FLY_APP_NAME"):
        return os.environ["FLY_APP_NAME"]
    return contract.PC_SITE if settings.SETTINGS_MODULE == "intevia.alpha_settings" else None


def exempt_usernames():
    """Gives the founder's username named in this site's pinned founding instruction. A missing or changed
    instruction file exempts nobody, and so does a site with none."""
    # The founder named in this site's pinned founding instruction, by that exact username, and nobody else.
    #
    # A site knows this before the founding, when he makes his account on the ordinary page: the instruction
    # is pinned in the code the site runs (SITE_INVOCATIONS, with its file and digest). Nothing is switched on
    # or off by a person, so nothing can be left open. A site with no pinned instruction exempts nobody.
    site, names = this_site(), set()
    for scope, name, pin in contract.SITE_INVOCATIONS.values():
        try:
            data = (_INVOCATIONS / name).read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() != pin:
            continue
        lines = data.decode("utf-8", "replace").split("\n")
        if site is not None and f"Site: {site}" in lines:
            names.update(line[len("Founder: "):].strip() for line in lines if line.startswith("Founder: "))
    return frozenset(name for name in names if name)


def founder_address_is_set():
    """Says whether the founder's own email address has been set on this site and reads as an address. It never
    returns the address."""
    kept = os.environ.get(FOUNDER_ADDRESS, "").strip()
    try:
        validate_email(kept)
    except ValidationError:
        return False
    return True


def is_founders_address(address):
    """Says whether an address is the founder's own, ignoring capitals and outer spaces. It is False when none is
    set on the site."""
    # True for the address he set, capitals aside. With none set, or something that is not an address, never true.
    if not founder_address_is_set() or not isinstance(address, str):
        return False
    return constant_time_compare(address.strip().casefold(), os.environ[FOUNDER_ADDRESS].strip().casefold())


def keeps_founders_address(username, confirmed, address):
    """Says whether an account may ask to confirm this address. Until an address has been confirmed on it, the
    founder's username is refused every address but the founder's own."""
    # The founder's account can ask to confirm no other address until his own has been confirmed on it. So a
    # stranger who guessed the address, and opened the account, could never confirm it as theirs.
    return bool(confirmed) or username not in exempt_usernames() or is_founders_address(address)


def joins_as(canonical, address):
    """Gives the name under which tries at joining are counted. The founder's username with the founder's address is
    counted apart, so that a stranger who does not know the founder's address cannot make the founder
    wait."""
    # The name whose tries are counted when somebody joins. The founder's username with the founder's own address is
    # counted apart, so that a stranger's wrong tries at that username never make him wait (direction 248). The
    # answer goes only into the counter's keyed hash. It is not shown, kept or logged.
    if canonical in exempt_usernames() and is_founders_address(address):
        return canonical + "\n" + FOUNDER_ADDRESS
    return canonical


def person_refusal(username, display_name="", address=None):
    """Gives the words that refuse a username or shown name reserved for INTEVIA or CARE, or None if it is allowed.
    Only the founder's username is exempt, and only with the founder's own address."""
    # The words for a person whose username or name is reserved, or None. CARE's own name keeps its own
    # words. The founder named in this site's pinned instruction is exempt, by that exact username, and only with
    # the founder's own address. With any other, or on a site where none is set, the words are the same as for
    # every reserved name. Only the username is exempt: the name shown to others is checked for him as for anybody.
    canonical = unicodedata.normalize("NFKC", username).casefold().strip() if isinstance(username, str) else ""
    exempt = canonical and canonical in exempt_usernames() and is_founders_address(address)
    asked = (display_name,) if exempt else (username, display_name)
    for value in asked:
        if holds_intevia(value):
            return INTEVIA_WORDS
    for value in asked:
        if reads_as_care(value):
            return CARE_WORDS
    for value in asked:
        if reads_as_intevias_voice(value):
            return ROLE_WORDS
    return None


def organisation_refusal(name):
    """Gives the words that refuse an organisation's name holding INTEVIA, or None. Care in an organisation's name
    is allowed."""
    # The words for an organisation's name that holds INTEVIA, or None. "Care" in an organisation's name is
    # allowed. INTEVIA's own organisation is not founded by the ordinary road and is never asked.
    return ORGANISATION_WORDS if holds_intevia(name) else None
