import contextlib
import io
import json
import unittest
from unittest import mock

from sniper import cli, sheet
from sniper.config import Config
from sniper.db import Store
from sniper.models import Listing, Reference, WantItem
from sniper.scoring import evaluate


class Tiers(unittest.TestCase):
    def test_tier1_alerts_at_looser_price(self):
        ref = Reference(value=100, basis="x")
        listing = Listing(source="s", source_id="1", title="t", price=70, shipping=0, url="u", currency="USD", exact=True)
        self.assertIsNotNone(evaluate(WantItem("a", "b", tier=1), listing, ref, Config()))
        rest = evaluate(WantItem("a", "b"), listing, ref, Config())
        self.assertFalse(rest and any("60%" in r for r in rest.reasons))


class FakeSource:
    name = "fake"

    def search(self, want, ref):
        return [Listing(source="fake", source_id=want.key, title=want.query, price=20, shipping=0,
                        url="https://example.com/x", currency="USD", exact=True)]


class FakeGuide:
    lookups = failures = 0

    def __init__(self, *a):
        pass

    def reference(self, want):
        return Reference(value=60, basis="Discogs VG+ suggestion")


class SheetScan(unittest.TestCase):
    def test_reads_wantlist_and_writes_back(self):
        posted = []

        def fake(url, method="GET", params=None, data=None, **kw):
            if method == "POST":
                posted.append(data)
                return b'{"ok":true}'
            return json.dumps({"ok": True, "wants": [
                {"artist": "Low", "title": "Rest one", "tier": ""},
                {"artist": "Top", "title": "First one", "tier": "1", "max_price": "", "discogs_id": ""}]}).encode()

        out = io.StringIO()
        cfg = Config(sheet_url="https://script.example/exec?key=SECRETKEY", quiet=True, ntfy_topic="t", discogs_token="d")
        with mock.patch.object(sheet, "request", fake), mock.patch.object(cli, "PriceGuide", FakeGuide), \
                mock.patch.object(cli, "build_sources", lambda *a: [FakeSource()]), \
                mock.patch("sniper.notify.Notifier.send", lambda self, d: self.__dict__.update(delivered=1)), \
                contextlib.redirect_stdout(out):
            cli.scan(cfg, Store(":memory:"))
        prices = [p for body in posted for p in body["prices"]]
        self.assertEqual([p["artist"] for p in prices], ["Top", "Low"])
        self.assertEqual(prices[0]["best_price"], 20)
        self.assertEqual(prices[0]["vg_value"], 60)
        self.assertEqual(posted[-1]["deals"][0]["artist"], "Top")
        self.assertNotIn("SECRETKEY", out.getvalue())
        self.assertNotIn("First one", out.getvalue())

    def test_bad_link_fails_without_printing_it(self):
        with mock.patch.object(sheet, "request", lambda *a, **k: b"<html>sign in</html>"):
            with self.assertRaises(cli.ScanFailed) as cm:
                cli.scan(Config(sheet_url="https://x/?key=SECRETKEY"), Store(":memory:"))
        self.assertNotIn("SECRETKEY", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
