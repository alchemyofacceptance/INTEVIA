"""Witness the provenance, local import graph and immutable bytes of the reviewed editor assets."""
import base64
import shutil
import tempfile
from pathlib import Path
from unittest import TestCase

from tools import text_editor_assets as assets


class EditorAssetTests(TestCase):
    def test_archive_provenance(self):
        """U5-ASSET-01. The cache admits the original pinned archive and refuses changed bytes offline."""
        pins = assets.read_pins()
        name = "orderedmap"
        pin = pins["packages"][name]
        fixture = Path(__file__).parent / "fixtures/text_editor_assets/orderedmap-2.1.1.tgz.b64"
        original = base64.b64decode(fixture.read_text(encoding="ascii"))
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            with self.assertRaisesRegex(ValueError, "missing from offline cache", msg="An offline miss must stop."):
                assets.archive_bytes(name, pin, cache, offline=True)
            path = cache / (assets.tar_digest(pin).hex() + ".tgz")
            path.write_bytes(original)
            data = assets.archive_bytes(name, pin, cache, offline=True)
            source, notice, _ = assets.inputs(name, pin, data)
            self.assertEqual(assets.sha(source), pin["esm"], "Check the original module in the admitted archive.")
            self.assertEqual(assets.sha(notice), pin["MIT"], "Keep the entire upstream licence.")
            self.assertEqual(notice, (assets.VENDOR / pins["set_id"] / "orderedmap.LICENSE.txt").read_bytes(),
                             "Distribute the original notice byte for byte.")
            path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "archive integrity", msg="Reject a changed byte at the digest path."):
                assets.archive_bytes(name, pin, cache, offline=True)
            bad = cache / "pins.json"
            bad.write_bytes(assets.PINS.read_bytes().replace(b"1.44.1", b"1.44.3"))
            with self.assertRaisesRegex(ValueError, "pins differ", msg="Refuse a substitution of the waiting version."):
                assets.read_pins(bad)

    def test_closed_graph(self):
        """U5-ASSET-02. All fifteen local imports resolve to the reviewed exports of the ten pinned modules."""
        pins = assets.read_pins()
        folder = assets.VENDOR / pins["set_id"]
        imports, exports = {}, {}
        for name, pin in pins["packages"].items():
            served = (folder / (name + ".js")).read_bytes()
            source = served
            for line in pin["imports"]:
                before, target = line.split(" from ")
                local = before + " from './" + target[1:-2] + ".js';"
                self.assertEqual(source.count(local.encode()), 1, f"{name} must contain the exact local import.")
                source = source.replace(local.encode(), line.encode(), 1)
            rebuilt, imports[name], exports[name] = assets.module(name, pin, source)
            self.assertEqual(rebuilt, served, f"{name} must reproduce the committed bytes from its upstream hash.")
            self.assertEqual(assets.sha((folder / (name + ".LICENSE.txt")).read_bytes()), pin["MIT"],
                             f"Distribute the pinned notice for {name}.")
        assets.check_graph(imports, exports)
        self.assertEqual(assets.sha((folder / "prosemirror.css").read_bytes()), pins["css"], "Pin the view stylesheet.")
        exports["orderedmap"].remove(b"default")
        with self.assertRaisesRegex(ValueError, "unresolved binding", msg="A present file must export the imported name."):
            assets.check_graph(imports, exports)

    def test_served_tampering(self):
        """U5-ASSET-03. The offline comparison rejects a changed module and an extra file in the served set."""
        pins = assets.read_pins()
        source = assets.VENDOR / pins["set_id"]
        expected = {name + suffix for name in pins["packages"] for suffix in (".js", ".LICENSE.txt")}
        expected.add("prosemirror.css")
        self.assertEqual({p.name for p in source.iterdir()}, expected, "Serve exactly the approved file set.")
        with tempfile.TemporaryDirectory() as temp:
            deployment = Path(temp) / "assets"
            shutil.copytree(source, deployment)
            extra = deployment / "extra.js"
            extra.touch()
            with self.assertRaisesRegex(ValueError, "file set differs", msg="An unlisted file must fail the check."):
                assets.compare(source, deployment)
            extra.unlink()
            path = deployment / "prosemirror-view.js"
            path.write_bytes(path.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "Committed bytes differ", msg="A one-byte edit must fail the check."):
                assets.compare(source, deployment)
