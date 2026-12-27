import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sniper import cli, notify
from sniper.config import Config
from sniper.db import Store
from sniper.http import HttpError, safe_error
from sniper.models import Listing, Reference, WantItem
from sniper.wantlist import write_wantlist

SECRET_URL = "https://discord.com/api/webhooks/123/SECRET-TOKEN"


class FakeGuide:
    def __init__(self, cfg, store):
        self.lookups, self.failures = 1, 0

    def reference(self, want):
        return Reference(50, "test", release_id=1, lowest_listed=9.0)


class GoodSource:
    name = "Good"

    def search(self, want, ref):
        return [Listing("Good", "1", f"{want.artist} {want.title}", "https://x/1", 10.0, shipping=0.0)]


class BadSource:
    name = "Bad"

    def search(self, want, ref):
        raise HttpError(401, "https://api.example.com/?token=SECRET-TOKEN", "nope")


def run_scan(td, sources, cfg_kw=None, dry_run=False):
    td = Path(td)
    write_wantlist(td / "wantlist.csv", [WantItem("Secret Artist", "Secret Album", max_price=25)])
    cfg = Config(base_dir=td, discogs_token="tok", **(cfg_kw or {}))
    out = io.StringIO()
    with mock.patch.object(cli, "PriceGuide", FakeGuide), mock.patch.object(cli, "build_sources", lambda c, g: sources), \
            contextlib.redirect_stdout(out):
        try:
            cli.scan(cfg, Store(td / "s.db"), dry_run=dry_run)
            err = None
        except cli.ScanFailed as e:
            err = e
    return out.getvalue(), err, Store(td / "s.db")


class Actions(unittest.TestCase):
    def test_safe_error_hides_urls(self):
        self.assertEqual(safe_error(HttpError(403, SECRET_URL)), "HTTP 403")
        self.assertEqual(safe_error(HttpError(0, SECRET_URL)), "network error")
        self.assertNotIn("SECRET", safe_error(OSError(SECRET_URL)))

    def test_all_sources_failing_is_a_failure_with_clean_logs(self):
        with tempfile.TemporaryDirectory() as td:
            out, err, _ = run_scan(td, [BadSource()], {"quiet": True})
            self.assertIsNotNone(err)
            self.assertNotIn("Secret", out + str(err))
            self.assertNotIn("SECRET-TOKEN", out)
            self.assertIn("HTTP 401", out)

    def test_one_source_failing_is_not_a_failure(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(notify, "request"):
            out, err, store = run_scan(td, [BadSource(), GoodSource()], {"quiet": True, "ntfy_topic": "t"})
            self.assertIsNone(err)
            self.assertIn("1 of 2 source searches failed", out)
            self.assertEqual(len(store.recent_alerts()), 1)

    def test_quiet_logs_hide_records_but_alert_goes_out(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(notify, "request") as req:
            out, err, store = run_scan(td, [GoodSource()], {"quiet": True, "ntfy_topic": "mytopic"})
            self.assertIsNone(err)
            self.assertNotIn("Secret", out)
            self.assertNotIn("x/1", out)
            self.assertNotIn("$", out)
            self.assertEqual(req.call_count, 1)
            self.assertEqual(len(store.recent_alerts()), 1)  # remembered → no repeat next run

    def test_no_channel_in_quiet_mode_fails_loudly(self):
        with tempfile.TemporaryDirectory() as td:
            out, err, store = run_scan(td, [GoodSource()], {"quiet": True})
            self.assertIn("no alert channel", str(err))
            self.assertEqual(store.recent_alerts(), [])

    def test_undeliverable_alert_is_retried_next_run(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(notify, "request", side_effect=HttpError(500, SECRET_URL)):
            out, err, store = run_scan(td, [GoodSource()], {"quiet": True, "discord_webhook": SECRET_URL})
            self.assertIn("could be delivered", str(err))
            self.assertEqual(store.recent_alerts(), [])  # not marked as alerted
            self.assertNotIn("SECRET-TOKEN", out)
            self.assertIn("HTTP 500", out)

    def test_missing_discogs_token_fails_in_quiet_mode(self):
        with tempfile.TemporaryDirectory() as td:
            write_wantlist(Path(td) / "wantlist.csv", [WantItem("A", "B")])
            with self.assertRaises(cli.ScanFailed):
                cli.scan(Config(base_dir=Path(td), quiet=True), Store(Path(td) / "s.db"))

    def test_non_quiet_console_only_still_works(self):
        with tempfile.TemporaryDirectory() as td:
            out, err, store = run_scan(td, [GoodSource()])
            self.assertIsNone(err)
            self.assertIn("Secret Artist", out)

    def test_test_notify(self):
        with mock.patch.object(notify, "request") as req:
            self.assertEqual(cli.cmd_test_notify(Config(ntfy_topic="t", quiet=True)), 0)
            self.assertEqual(req.call_count, 1)
        self.assertEqual(cli.cmd_test_notify(Config()), 1)


if __name__ == "__main__":
    unittest.main()


class EnvOverrides(unittest.TestCase):
    def test_empty_env_does_not_blank_config(self):
        from sniper.config import load_config
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "c.toml"
            p.write_text('[notify]\nntfy_topic = "from-file"\n[discogs]\ntoken = "file-token"\n')
            with mock.patch.dict("os.environ", {"NTFY_TOPIC": "", "DISCOGS_TOKEN": ""}):
                c = load_config(p)
            self.assertEqual((c.ntfy_topic, c.discogs_token), ("from-file", "file-token"))
            with mock.patch.dict("os.environ", {"NTFY_TOPIC": "from-env", "SNIPER_QUIET": "1"}):
                c = load_config(p)
            self.assertEqual(c.ntfy_topic, "from-env")
            self.assertTrue(c.quiet)


class CheckKeys(unittest.TestCase):
    def run_check(self, cfg, **patches):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(cli.DiscogsClient, "get", **patches):
            rc = cli.cmd_check_keys(cfg)
        return rc, out.getvalue()

    def test_good_discogs_token_quiet_hides_username(self):
        rc, out = self.run_check(Config(discogs_token="t", quiet=True), return_value={"username": "someone"})
        self.assertEqual(rc, 0)
        self.assertIn("Discogs: OK", out)
        self.assertNotIn("someone", out)
        self.assertIn("eBay: not set yet", out)

    def test_bad_token(self):
        rc, out = self.run_check(Config(discogs_token="bad"), side_effect=HttpError(401, "https://x/?t=SECRET"))
        self.assertEqual(rc, 1)
        self.assertIn("rejected", out)
        self.assertNotIn("SECRET", out)

    def test_missing_token(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.cmd_check_keys(Config())
        self.assertEqual(rc, 1)
        self.assertIn("MISSING", buf.getvalue())

    def test_ebay_checked_when_set(self):
        cfg = Config(discogs_token="t", ebay_client_id="a", ebay_client_secret="b")
        with mock.patch.object(cli.EbaySource, "_auth", side_effect=HttpError(401, "u")):
            rc, out = self.run_check(cfg, return_value={"username": "u"})
        self.assertEqual(rc, 1)
        self.assertIn("eBay: FAILED (HTTP 401)", out)
