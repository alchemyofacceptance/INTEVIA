"""The template for a jurisdiction: the version in effect on a day, and what a founder is offered."""

from datetime import date

from django.test import TestCase

from core.models import ConstitutionTemplate
from src.intevia.services import constitution_templates as templates


class ConstitutionTemplateTests(TestCase):
    def test_the_version_in_effect_on_the_day_reads_the_file(self):
        """A later version takes over on its own date, an earlier day still gets the earlier one, and "Somewhere else" is always last."""
        ConstitutionTemplate.objects.all().delete()
        make = ConstitutionTemplate.objects.create
        make(jurisdiction="ENGLAND_AND_WALES", label="England and Wales", version=1, offered=True,
             in_effect_from=date(2026, 12, 23), in_effect_until=date(2027, 3, 31), content={"clauses": []})
        make(jurisdiction="ENGLAND_AND_WALES", label="England and Wales", version=2, offered=True,
             in_effect_from=date(2027, 4, 1), content={"clauses": []})
        make(jurisdiction="SCOTLAND", label="Scotland", version=1, offered=False,
             in_effect_from=date(2026, 12, 23), content={"clauses": []})
        self.assertEqual(templates.in_effect("ENGLAND_AND_WALES", date(2027, 1, 10)).version, 1)
        self.assertEqual(templates.in_effect("ENGLAND_AND_WALES", date(2027, 4, 1)).version, 2)
        self.assertIsNone(templates.in_effect("SCOTLAND", date(2027, 1, 10)))
        self.assertEqual(templates.choices(date(2027, 1, 10)),
                         [("ENGLAND_AND_WALES", "England and Wales"), ("ELSEWHERE", "Somewhere else")])
