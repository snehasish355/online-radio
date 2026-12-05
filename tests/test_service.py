"""Station list service and My Stations: caching, failure handling, throttling, storage."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import Config  # noqa: E402
from app.mystations import MyStations, ValidationError  # noqa: E402
from app.service import FetchError, StationService, proxy_path  # noqa: E402

SAMPLE = (Path(__file__).resolve().parent / "fixtures" / "sample_live.html").read_text(encoding="utf-8")


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg = Config(data_dir=self.dir)
        self.clock = Clock()
        self.page = SAMPLE
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self, url):
        self.calls.append(url)
        if isinstance(self.page, Exception):
            raise self.page
        return self.page

    def svc(self):
        return StationService(self.cfg, fetcher=self.fetch, clock=self.clock)

    def test_refresh_saves_and_reloads(self):
        s = self.svc()
        self.assertEqual(s.refresh("startup")["status"], "ok")
        snap = s.snapshot()
        self.assertEqual(snap["meta"]["count"], 9)
        self.assertEqual(snap["meta"]["with_stream"], 9)
        self.assertIsNone(snap["meta"]["warning"])
        again = self.svc().snapshot()                      # new process: reads the file
        self.assertEqual(again["meta"]["count"], 9)
        self.assertEqual(again["meta"]["updated_at"], self.clock.now)

    def test_api_never_exposes_upstream_urls(self):
        s = self.svc()
        s.refresh("startup")
        text = json.dumps(s.snapshot())
        self.assertNotIn("live_url", text)
        self.assertNotIn("https://radio.wavespb.com", text)
        self.assertTrue(all(x["url"].startswith("/hls/") for x in s.snapshot()["stations"]))

    def test_source_url_is_a_setting(self):
        self.cfg.source_url = "https://example.org/other.php"
        s = self.svc()
        s.refresh("startup")
        self.assertEqual(self.calls, ["https://example.org/other.php"])

    def test_fetch_failure_keeps_last_good_list_and_warns(self):
        s = self.svc()
        s.refresh("startup")
        good_time = self.clock.now
        self.clock.now += 3600
        self.page = FetchError("the site answered HTTP 503")
        res = s.refresh("scheduled")
        self.assertEqual((res["status"], res["kind"]), ("failed", "fetch"))
        snap = s.snapshot()
        self.assertEqual(snap["meta"]["count"], 9)
        w = snap["meta"]["warning"]
        self.assertEqual(w["kind"], "fetch")
        self.assertEqual(w["last_success"], good_time)
        self.assertIn("HTTP 503", w["message"])
        self.assertEqual(self.svc().snapshot()["meta"]["warning"]["kind"], "fetch")   # survives a restart

    def test_layout_change_keeps_list_and_warns(self):
        s = self.svc()
        s.refresh("startup")
        self.page = "<html><body>New design</body></html>"
        res = s.refresh("scheduled")
        self.assertEqual(res["kind"], "parse")
        snap = s.snapshot()
        self.assertEqual(snap["meta"]["count"], 9)
        self.assertEqual(snap["meta"]["warning"]["kind"], "parse")

    def test_much_smaller_list_is_rejected(self):
        s = self.svc()
        s.refresh("startup")
        small = SAMPLE[:SAMPLE.index('data-channel="283"')] + "</ul></body></html>" + SAMPLE[SAMPLE.index("<script"):]
        self.page = small
        res = s.refresh("scheduled")
        self.assertEqual(res["kind"], "shrunk")
        self.assertEqual(s.snapshot()["meta"]["count"], 9)

    def test_recovery_clears_warning(self):
        s = self.svc()
        s.refresh("startup")
        self.page = FetchError("down")
        s.refresh("scheduled")
        self.page = SAMPLE
        self.assertEqual(s.refresh("scheduled")["status"], "ok")
        self.assertIsNone(s.snapshot()["meta"]["warning"])

    def test_first_run_failure_has_no_list_and_says_so(self):
        self.page = FetchError("down")
        s = self.svc()
        s.refresh("startup")
        snap = s.snapshot()
        self.assertEqual(snap["stations"], [])
        self.assertIsNone(snap["meta"]["warning"]["last_success"])

    def test_manual_refresh_is_throttled(self):
        s = self.svc()
        self.assertEqual(s.refresh("manual")["status"], "ok")
        res = s.refresh("manual")
        self.assertEqual(res["status"], "throttled")
        self.assertEqual(len(self.calls), 1)
        self.clock.now += 31
        self.assertEqual(s.refresh("manual")["status"], "ok")

    def test_playfail_refresh_runs_once_per_ten_minutes(self):
        s = self.svc()
        self.assertEqual(s.refresh("playfail")["status"], "ok")
        for _ in range(5):                                   # a dead station retried over and over
            self.clock.now += 60
            self.assertEqual(s.refresh("playfail")["status"], "throttled")
        self.assertEqual(len(self.calls), 1)
        self.clock.now += 600
        self.assertEqual(s.refresh("playfail")["status"], "ok")
        self.assertEqual(len(self.calls), 2)

    def test_stale_list_warns(self):
        s = self.svc()
        s.refresh("startup")
        self.clock.now += 13 * 3600 + 700
        self.assertEqual(s.snapshot()["meta"]["warning"]["kind"], "stale")

    def test_allowed_hosts_come_from_the_list(self):
        s = self.svc()
        s.refresh("startup")
        self.assertEqual(s.allowed_hosts(), {"radio.wavespb.com", "d3r9rhourdc02u.cloudfront.net"})

    def test_http_stream_is_not_proxied(self):
        self.assertEqual(proxy_path("http://h.example/a.m3u8"), "")
        self.assertEqual(proxy_path("https://h.example/a b/c.m3u8?x=1"), "/hls/h.example/a%20b/c.m3u8?x=1")

    def test_damaged_cache_file_starts_empty(self):
        (self.dir / "stations.json").write_text("{not json", encoding="utf-8")
        s = self.svc()
        self.assertEqual(s.snapshot()["meta"]["count"], 0)
        self.assertEqual(s.refresh("startup")["status"], "ok")


class MyStationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_starts_with_the_five_seed_stations(self):
        m = MyStations(self.dir)
        names = [s["name"] for s in m.list()]
        self.assertEqual(names, ["Ankora", "Arijit Hits", "Radio BollyFM", "New Hits Of Bollywood", "Red FM"])
        self.assertEqual(m.list()[0]["url"], "https://stream.zeno.fm/v9uh30b1cbruv")
        self.assertEqual(m.list()[1]["url"], "https://stream.zeno.fm/rfpf8qec94zuv")
        self.assertEqual(m.list()[2]["url"], "https://stream.zeno.fm/49csmhebs2zuv")
        self.assertEqual(m.list()[3]["url"], "https://stream.zeno.fm/kr08sxc2tfeuv")
        self.assertEqual(m.list()[4]["url"], "https://stream.zeno.fm/9phrkb1e3v8uv")
        self.assertTrue(all(s["logo"].startswith("https://proxy.zeno.fm/content/stations/") for s in m.list()))

    def test_seed_does_not_come_back_after_delete(self):
        m = MyStations(self.dir)
        for s in m.list():
            m.delete(s["id"])
        self.assertEqual(MyStations(self.dir).list(), [])

    def test_add_update_delete_persist(self):
        m = MyStations(self.dir)
        rec = m.add({"name": " My  Jazz ", "url": "http://example.com:8000/stream", "logo": ""})
        self.assertEqual(rec["name"], "My Jazz")
        m.update(rec["id"], {"name": "Jazz FM", "url": "https://example.com/j.m3u8", "logo": "https://example.com/l.png"})
        again = MyStations(self.dir)
        got = [s for s in again.list() if s["id"] == rec["id"]][0]
        self.assertEqual((got["name"], got["url"]), ("Jazz FM", "https://example.com/j.m3u8"))
        self.assertTrue(again.delete(rec["id"]))
        self.assertFalse(again.delete(rec["id"]))
        self.assertIsNone(again.update("nope", {"name": "x", "url": "https://a.b/c"}))

    def test_only_http_and_https_accepted(self):
        m = MyStations(self.dir)
        for bad in ("ftp://a.b/c", "javascript:alert(1)", "file:///etc/passwd", "data:audio/mp3;base64,AAA",
                    "//a.b/c", "a.b/c", "", "https://", "https://a.b/c d", "rtmp://a.b/live"):
            with self.assertRaises(ValidationError, msg=bad):
                m.add({"name": "x", "url": bad})
        with self.assertRaises(ValidationError):
            m.add({"name": "x", "url": "https://a.b/c", "logo": "javascript:alert(1)"})
        with self.assertRaises(ValidationError):
            m.add({"name": "  ", "url": "https://a.b/c"})
        with self.assertRaises(ValidationError):
            m.add({"name": "x" * 81, "url": "https://a.b/c"})

    def test_export_import_roundtrip_and_modes(self):
        m = MyStations(self.dir)
        backup = m.export()
        self.assertEqual(backup["format"], "online-radio-my-stations")
        self.assertEqual(len(backup["stations"]), 5)
        m.add({"name": "Extra", "url": "https://a.b/extra"})
        res = m.import_(backup, "merge")                      # all three already there
        self.assertEqual((res["added"], res["skipped"], res["total"]), (0, 5, 6))
        res = m.import_(backup, "replace")
        self.assertEqual((res["added"], res["total"]), (5, 5))
        self.assertEqual([s["name"] for s in m.list()], ["Ankora", "Arijit Hits", "Radio BollyFM", "New Hits Of Bollywood", "Red FM"])

    def test_import_skips_bad_rows_and_rejects_nonsense(self):
        m = MyStations(self.dir)
        data = {"stations": [{"name": "Ok", "url": "https://a.b/ok"}, {"name": "Bad", "url": "ftp://a.b/x"}, "junk"]}
        res = m.import_(data, "merge")
        self.assertEqual((res["added"], res["skipped"]), (1, 2))
        with self.assertRaises(ValidationError):
            m.import_({"stations": [{"name": "Bad", "url": "ftp://a.b/x"}]}, "replace")   # must not wipe the list
        with self.assertRaises(ValidationError):
            m.import_({"nothing": 1}, "merge")
        self.assertEqual(len(m.list()), 6)

    def test_akashvani_refresh_never_touches_my_stations(self):
        m = MyStations(self.dir)
        before = (self.dir / "my_stations.json").read_bytes()
        svc = StationService(Config(data_dir=self.dir), fetcher=lambda u: SAMPLE)
        svc.refresh("startup")
        svc._fetch = lambda u: (_ for _ in ()).throw(FetchError("down"))
        svc.refresh("scheduled")
        self.assertEqual((self.dir / "my_stations.json").read_bytes(), before)
        self.assertEqual(len(MyStations(self.dir).list()), 5)

    def test_changes_made_by_another_copy_are_not_overwritten(self):
        a = MyStations(self.dir)
        b = MyStations(self.dir)                              # a second copy of the app on the same data folder
        b.add({"name": "From B", "url": "https://b.example/live"})
        a.add({"name": "From A", "url": "https://a.example/live"})   # a saves after b: must keep b's station
        names = [s["name"] for s in MyStations(self.dir).list()]
        self.assertIn("From B", names)
        self.assertIn("From A", names)
        self.assertIn("From B", [s["name"] for s in a.list()])       # and a sees it without a restart

    def test_restoring_a_backup_file_takes_effect_without_restart(self):
        m = MyStations(self.dir)
        (self.dir / "my_stations.json").write_text(json.dumps({"stations": [
            {"id": "my-x1", "name": "Restored", "url": "https://r.example/s", "logo": ""}]}), encoding="utf-8")
        self.assertEqual([s["name"] for s in m.list()], ["Restored"])

    def test_damaged_file_is_kept_aside(self):
        (self.dir / "my_stations.json").write_text("{broken", encoding="utf-8")
        m = MyStations(self.dir)
        self.assertEqual(m.list(), [])
        self.assertTrue((self.dir / "my_stations.damaged").exists())


if __name__ == "__main__":
    unittest.main()
