"""Read system words and distinguish definitions from record destinations in tests."""

from django.urls import reverse

from core.glossary import ENTRIES
from tests.test_f0_ui import Markup


class ReadingMarkup(Markup):
    def handle_data(self, data):
        if self.stack and self.stack[-1]["tag"] == "span" and self.stack[-1]["attrs"] == {
            "class": "glossary-tip", "aria-hidden": "true", "hidden": None,
        }:
            return
        super().handle_data(data)


def main_words(response):
    main, = ReadingMarkup(response.content.decode()).select("main")
    return main["text"]


def definition(node):
    if node["tag"] != "a" or node["text"] not in {"CARE", "ILC"} or not node["parents"]:
        return False
    parent = node["parents"][-1]
    if parent["tag"] != "span" or parent["attrs"] != {"class": "glossary-use"}:
        return False
    return any(
        node["text"] == entry.term and node["attrs"] == {
            "class": "glossary-link", "href": f'{reverse("glossary")}#{entry.anchor}',
            "target": "_blank", "rel": "noopener",
            "aria-label": f"{entry.term} — {entry.expansion}. Opens the INTEVIA Glossary in a new tab.",
        }
        for entry in ENTRIES
    )


def record_links(page, *, within=None):
    return [node for node in page.select("a", within=within) if not definition(node)]
