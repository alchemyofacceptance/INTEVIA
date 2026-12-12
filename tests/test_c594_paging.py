"""Exercise the shared list paging contract independently of a page's data source."""
from urllib.parse import parse_qs, urlsplit

from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core.paging import page_list
from tests.test_f0_ui import Markup


def view(count, query="", key="topics"):
    return page_list(range(count), QueryDict(query), page_key=key + "-page", size_key=key + "-size",
                     anchor=key, label=key.title())


class PagingTests(SimpleTestCase):
    def test_threshold_and_page_edges(self):
        """R1. Zero through ten rows hide the pager; eleven rows page at ten and expose only reachable neighbours."""
        for count, query, length, links in ((0, "", 0, []), (10, "", 10, []), (11, "", 10, ["›"]),
                                            (11, "topics-page=2", 1, ["‹"])):
            with self.subTest(count=count, query=query):
                page = view(count, query)
                html = Markup(render_to_string("core/components/list_paging.html", {"paging": page, "part": "links"}))
                self.assertEqual((len(page["rows"]), [a["text"] for a in html.select("a")]), (length, links),
                                 "OH shows a chevron link for each reachable neighbour.")
                if page["pages"] > 1:
                    nav, = html.select("nav")
                    controls = [n for n in html.nodes if n["parents"] and n["parents"][-1] is nav]
                    self.assertEqual([n["text"] for n in controls], ["‹", f"Page {page['page']} of {page['pages']}", "›"],
                                     "OH keeps both arrows on either side of the page count.")
                    for node, name, target in ((controls[0], "Newer Topics", page.get("newer")),
                                               (controls[2], "Older Topics", page.get("older"))):
                        self.assertEqual(node["attrs"]["aria-label"], name, "OH names the direction and the list.")
                        if target:
                            self.assertEqual(node["attrs"].get("href"), target, "OH must keep the page address.")
                        else:
                            self.assertEqual(node["tag"], "button", "An unavailable direction has no link.")
                            self.assertIn("disabled", node["attrs"], "The end-of-list control must be disabled.")
                self.assertEqual(len(html.select("nav")), int(count > 10))

    def test_size_threshold_and_all(self):
        """X1 HQ. Exact and intervening counts offer only attained sizes, then All; All shows every row and has no page links."""
        for count, numeric in ((10, ()), (11, (10,)), (19, (10,)), (20, (10, 20)), (23, (10, 20)),
                               (49, (10, 20)), (50, (10, 20, 50)), (99, (10, 20, 50)),
                               (100, (10, 20, 50, 100)), (199, (10, 20, 50, 100)),
                               (200, (10, 20, 50, 100, 200)), (230, (10, 20, 50, 100, 200))):
            with self.subTest(count=count):
                all_rows = view(count, "topics-size=all")
                html = Markup(render_to_string("core/components/list_paging.html", {"paging": all_rows, "part": "size"}))
                options = [(str(n), str(n)) for n in numeric] + ([("all", "All")] if numeric else [])
                self.assertEqual([(o["attrs"]["value"], o["text"]) for o in html.select("option")], options)
                self.assertEqual([b["text"] for b in html.select("button")], ["Apply"] if numeric else [])
                self.assertEqual(all_rows["size"], "all" if numeric else 10)
                self.assertEqual((list(all_rows["rows"]), all_rows["pages"]), (list(range(count)), 1))
                self.assertFalse(all_rows.get("older") or all_rows.get("newer"))
                if numeric:
                    self.assertEqual(html.select("select")[0]["attrs"]["aria-label"], "Show All Topics at a time")
        invalid = view(23, "topics-size=all&topics-page=2")
        self.assertEqual((invalid["page"], invalid["size"], len(invalid["rows"])), (1, 10, 10))

    def test_independent_query_and_safe_reset(self):
        """R3. Page links and size forms preserve sibling and repeated keys; invalid own inputs reset only this list."""
        address = "questions-page=2&filter=a&filter=b&topics-size=20&topics-page=2"
        page = view(47, address)
        self.assertEqual((list(page["rows"]), page["size"]), (list(range(20, 40)), 20))
        url = urlsplit(page["older"])
        self.assertEqual((url.fragment, parse_qs(url.query)), ("topics", {
            "topics-size": ["20"], "topics-page": ["3"], "questions-page": ["2"], "filter": ["a", "b"]}))
        form = Markup(render_to_string("core/components/list_paging.html", {"paging": page, "part": "size"}))
        retained = [(i["attrs"]["name"], i["attrs"]["value"]) for i in form.select("input", type="hidden")]
        self.assertEqual(retained, [("questions-page", "2"), ("filter", "a"), ("filter", "b")])
        for query in ("topics-page=999&topics-size=20", "topics-page=2&topics-size=99", "topics-page=abc"):
            with self.subTest(query=query):
                result = view(47, query)
                self.assertEqual((result["page"], result["size"]), (1, 10))
