"""Direction 185, box 2: names reserved by INTEVIA (rulings C1-238, BJ, BK, BL, WZ1, XA1, XB). Offline."""

import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase

from core import reserved_names as names, root_genesis_contract as contract
from core.care_identity import RESERVED_NAME


class ReservedNamesTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.object(names, "this_site", return_value=None))

    def test_intevia_is_refused_anywhere_in_a_persons_name_however_it_is_dressed(self):
        """TAR-1: WZ1, XA1. INTEVIA is refused anywhere in a username or a person's name: in any capitals, spaced out, joined to a team's name, with dots, and in look-alike letters. The words say why."""
        for name in ("INTEVIA", "intevia_support", "Intevia.Support", "I N T E V I A", "my-intevia-page", "1ntev1a",
                     "INTEVIA Relationships", "\u0406NTEV\u0406A", "\u03b9n\u03c4\u03b5\u03bd\u03b9\u03b1", "xINTEVIAx",
                     "INTEVIA_Founder_Steward"):
            with self.subTest(name=name):
                self.assertEqual(names.person_refusal(name), names.INTEVIA_WORDS)
                self.assertEqual(names.person_refusal("rowan", name), names.INTEVIA_WORDS)
        self.assertIn("so that people can trust a message from INTEVIA", names.INTEVIA_WORDS)

    def test_letters_written_as_numbers_are_found_and_ordinary_names_with_numbers_pass(self):
        """TAR-1: XB. A reserved name written with numbers and signs for letters is found: 1NT3V14, C4RE. An ordinary name with a number in it is untouched."""
        for name in ("1NT3V14", "!ntev!a", "|NTEV|A", "in+evia", "INTEVI@", "1nt3v1a_5upport"):
            with self.subTest(name=name):
                self.assertEqual(names.person_refusal(name), names.INTEVIA_WORDS)
        for name in ("C4RE", "c@re", "C4RE Team"):
            with self.subTest(name=name):
                self.assertEqual(names.person_refusal(name), RESERVED_NAME)
        self.assertEqual(names.person_refusal("5upport C1rcle"), names.ROLE_WORDS)
        for name in ("Rosie3", "James 1984", "kit_07", "Mira 4 Alder", "user1", "3 Rivers Runner", "e$me"):
            with self.subTest(allowed=name):
                self.assertIsNone(names.person_refusal(name))
                self.assertIsNone(names.person_refusal("rowan", name))

    def test_intevias_circles_and_offices_are_reserved_and_the_word_team_is_free(self):
        """TAR-1: XA1 as amended by XB. A person's whole name may not be one of INTEVIA's Circles followed by Circle, nor one of INTEVIA's own offices. "Support" alone and "Support Team" are allowed, and so is every office that any organisation has. CARE is refused as a whole name and as a first word."""
        for name in ("Support Circle", "support_circle", "SupportCircle", "Legal and Compliance Circle", "Legal Circle",
                     "Marketing Circle", "People Circle", "Privacy Coordinator", "Founder Steward",
                     "founder.and.steward", "Guiding Steward", "Emergency Steward"):
            with self.subTest(refused=name):
                self.assertEqual(names.person_refusal(name), names.ROLE_WORDS)
        for name in ("CARE", "care", "CARE Team", "care_support", "Care Smith"):
            with self.subTest(refused=name):
                self.assertEqual(names.person_refusal(name), RESERVED_NAME)
        for name in ("Support", "Support Team", "Official Support", "Legal", "People", "Finance Smith", "Steward",
                     "Organisation Coordinator", "Chair", "Treasurer", "Circle Coordinator", "Carey", "Caretaker",
                     "Community Care", "Carey Mulligan", "Hope Carer", "Mira Alder", "alpha-rowan", "Book Circle"):
            with self.subTest(allowed=name):
                self.assertIsNone(names.person_refusal(name))
                self.assertIsNone(names.person_refusal("rowan", name))

    def test_every_circle_intevia_opens_is_covered_from_its_own_list(self):
        """TAR-1: XA1, XB. The Circles come from the list that opens INTEVIA's own Circles, so a new Circle is covered by itself."""
        from src.intevia.services import root_circles
        for full, _ in root_circles.INVENTORY:
            with self.subTest(circle=full):
                self.assertEqual(names.person_refusal(full[len("INTEVIA "):] + " Circle"), names.ROLE_WORDS)

    def test_an_organisation_may_not_hold_intevia_and_may_hold_care(self):
        """TAR-1: BK. INTEVIA is refused anywhere in an organisation's name. "Care" in an organisation's name is allowed, and so is a team's name."""
        for name in ("INTEVIA Trust", "Friends of Intevia", "The I.N.T.E.V.I.A. Society"):
            self.assertEqual(names.organisation_refusal(name), names.ORGANISATION_WORDS)
        for name in ("Brackenlight Care", "Care for Carers", "Support in Lambeth", "People First"):
            self.assertIsNone(names.organisation_refusal(name))

    def test_only_the_founder_named_in_this_sites_pinned_instruction_is_exempt(self):
        """TAR-1: BL, direction 185. The founder named in this site's pinned founding instruction registers under that exact username. Nobody else is exempt, and another site's instruction exempts nobody here."""
        text = "\n".join(["Site: a-test-site", "Scope: A_SCOPE", "Founder: intevia_founder_steward", ""]).encode()
        with TemporaryDirectory() as folder:
            (Path(folder) / "issued.txt").write_bytes(text)
            pinned = {"test": ("A_SCOPE", "issued.txt", sha256(text).hexdigest())}
            with patch.object(names, "_INVOCATIONS", Path(folder)), patch.object(contract, "SITE_INVOCATIONS", pinned):
                self.assertEqual(names.person_refusal("INTEVIA_Founder_Steward"), names.INTEVIA_WORDS)
                with patch.object(names, "this_site", return_value="another-site"):
                    self.assertEqual(names.person_refusal("INTEVIA_Founder_Steward"), names.INTEVIA_WORDS)
                with patch.object(names, "this_site", return_value="a-test-site"), \
                        patch.dict(os.environ, {names.FOUNDER_ADDRESS: "his@example.invalid"}):
                    self.assertIsNone(names.person_refusal("INTEVIA_Founder_Steward", "", "His@Example.invalid"))
                    # Only the username is his. The name shown to others is checked for him as for anybody (direction 248).
                    self.assertIsNone(names.person_refusal("INTEVIA_Founder_Steward", "Carmian", "his@example.invalid"))
                    for shown, words in (("INTEVIA Support", names.INTEVIA_WORDS), ("CARE Team", names.CARE_WORDS),
                                         ("Support Circle", names.ROLE_WORDS)):
                        self.assertEqual(names.person_refusal("INTEVIA_Founder_Steward", shown, "his@example.invalid"), words)
                    # His own tries are counted apart from everybody else's at that username.
                    self.assertNotEqual(names.joins_as("intevia_founder_steward", "His@Example.invalid"), "intevia_founder_steward")
                    for name, other in (("intevia_founder_steward", "hers@example.invalid"), ("rowan", "his@example.invalid")):
                        self.assertEqual(names.joins_as(name, other), name)
                    for other in (None, "", "hers@example.invalid", "his@example.invalid.example"):
                        self.assertEqual(names.person_refusal("INTEVIA_Founder_Steward", "", other), names.INTEVIA_WORDS)
                    for kept in ("", " ", "not an address"):
                        with patch.dict(os.environ, {names.FOUNDER_ADDRESS: kept}):
                            self.assertEqual(names.person_refusal("INTEVIA_Founder_Steward", "", kept),
                                             names.INTEVIA_WORDS, "With no address set, nobody takes the name.")
                    self.assertEqual(names.person_refusal("intevia_founder_steward2"), names.INTEVIA_WORDS)
                    self.assertEqual(names.person_refusal("rowan", "INTEVIA Founder"), names.INTEVIA_WORDS)
                with patch.object(names, "this_site", return_value="a-test-site"), \
                        patch.object(contract, "SITE_INVOCATIONS", {"test": ("A_SCOPE", "issued.txt", "0" * 64)}):
                    self.assertEqual(names.person_refusal("INTEVIA_Founder_Steward"), names.INTEVIA_WORDS,
                                     "An instruction whose bytes do not match its pin exempts nobody.")
