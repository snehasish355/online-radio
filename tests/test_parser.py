"""Parser tests against a saved excerpt of the real page, plus broken and changed layouts."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.parser import ParseError, parse_channels_script, parse_page  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"
SAMPLE = (FIX / "sample_live.html").read_text(encoding="utf-8")
BASE = "https://akashvani.gov.in/radio/live.php"


def by_id(stations):
    return {s["id"]: s for s in stations}


def page(items, script):
    return "<html><body><ul>%s</ul></body></html><script>%s</script>" % (items, script)


ITEM = ('<li class="selectchannel aligncont" data-channel="%s"><img src="%s"><div class="channel-name">%s</div>'
        '<div class="station-search"><p class="channel-name">%s</p><p class="channel-state">%s</p>'
        '<p class="channel-language">%s</p></div></li>')


class SampleTests(unittest.TestCase):
    def setUp(self):
        self.stations = parse_page(SAMPLE, BASE)
        self.by = by_id(self.stations)

    def test_counts_and_west_bengal(self):
        self.assertEqual(len(self.stations), 9)
        wb = [s for s in self.stations if s["state"] == "West Bengal"]
        self.assertEqual(len(wb), 6)
        self.assertEqual({s["id"] for s in wb}, {"283", "284", "289", "290", "291", "293"})

    def test_fields(self):
        s = self.by["284"]
        self.assertEqual(s["name"], "Akashvani Kolkata Geetanjali")
        self.assertEqual(s["languages"], ["Bengali"])
        self.assertTrue(s["live_url"].startswith("https://") and s["live_url"].endswith(".m3u8"))
        self.assertTrue(s["logo"].startswith("https://"))

    def test_commented_out_link_is_ignored(self):
        # The page keeps the old link as "//live_url: ..." above the real one.
        self.assertIn("radio.wavespb.com", self.by["290"]["live_url"])
        self.assertNotIn("bitgravity", self.by["290"]["live_url"])

    def test_national_and_other_states(self):
        self.assertEqual(self.by["5"]["state"], "National")
        self.assertEqual(self.by["68"]["state"], "Bihar")
        self.assertEqual(self.by["271"]["state"], "Uttar Pradesh")

    def test_channels_script_alone(self):
        ch = parse_channels_script(SAMPLE)
        self.assertEqual(len(ch), 9)
        self.assertEqual(ch["283"]["name"], "Akashvani Bangla")


class MissingDataTests(unittest.TestCase):
    def test_station_without_script_entry_has_no_stream(self):
        html = SAMPLE.replace("'283': {", "'9999': {")
        s = by_id(parse_page(html, BASE))["283"]
        self.assertEqual(s["live_url"], "")
        self.assertIn("radio.wavespb.com", by_id(parse_page(html, BASE))["289"]["live_url"])

    def test_no_streams_at_all_is_an_error(self):
        with self.assertRaises(ParseError):
            parse_page(SAMPLE.replace("live_url:", "liveurl:"), BASE)

    def test_channels_script_missing(self):
        html = SAMPLE.replace("var channels = {", "var other = {")
        with self.assertRaisesRegex(ParseError, "channels script"):
            parse_page(html, BASE)

    def test_list_missing(self):
        html = SAMPLE.replace("selectchannel", "somethingelse")
        with self.assertRaisesRegex(ParseError, "li.selectchannel"):
            parse_page(html, BASE)

    def test_empty_and_garbage(self):
        for bad in ("", "   ", "<html><body>Maintenance</body></html>", "\x00\x01 not html", None):
            with self.assertRaises(ParseError):
                parse_page(bad, BASE)

    def test_truncated_script(self):
        cut = SAMPLE[:SAMPLE.index("'291': {") + 40]
        with self.assertRaises(ParseError):
            parse_page(cut, BASE)

    def test_truncated_list_still_reads_what_is_there(self):
        cut = SAMPLE[:SAMPLE.index('data-channel="289"')]
        # list is cut but the script is gone too, so this must fail cleanly, not crash
        with self.assertRaises(ParseError):
            parse_page(cut, BASE)


class ChangedLayoutTests(unittest.TestCase):
    def test_double_quotes_json_keys_and_reordered_fields(self):
        script = 'var channels = {"7": {"live_url": "https://h.example/a.m3u8", "image": "https://h.example/l.png", "name": "Seven"}};'
        out = parse_page(page(ITEM % ("7", "/x.png", "Seven", "Seven", "GOA", "Konkani, Hindi"), script), BASE)
        self.assertEqual(out[0]["live_url"], "https://h.example/a.m3u8")
        self.assertEqual(out[0]["languages"], ["Konkani", "Hindi"])
        self.assertEqual(out[0]["state"], "Goa")

    def test_extra_classes_and_other_tags(self):
        item = ('<li data-x="1" data-channel="7" class="new selectchannel big"><img src="l.png">'
                '<span class="channel-name">Seven</span><span class="channel-state">GOA</span>'
                '<em class="channel-language">Hindi</em></li>')
        script = "var channels = { '7': { name: 'Seven', live_url: 'https://h.example/a.m3u8' } };"
        s = parse_page(page(item, script), BASE)[0]
        self.assertEqual((s["name"], s["state"], s["languages"]), ("Seven", "Goa", ["Hindi"]))
        self.assertEqual(s["logo"], "https://akashvani.gov.in/radio/l.png")      # relative logo resolved

    def test_state_taken_from_heading_when_item_has_none(self):
        item = ('<p class="state-name">————KERALA————</p><li class="selectchannel" data-channel="7">'
                '<div class="channel-name">Seven</div></li>')
        script = "var channels = { '7': { name: 'Seven', live_url: 'https://h.example/a.m3u8' } };"
        self.assertEqual(parse_page(page(item, script), BASE)[0]["state"], "Kerala")

    def test_name_falls_back_to_script(self):
        item = '<li class="selectchannel" data-channel="7"><div class="channel-state">GOA</div></li>'
        script = "var channels = { '7': { name: 'From Script', live_url: 'https://h.example/a.m3u8' } };"
        self.assertEqual(parse_page(page(item, script), BASE)[0]["name"], "From Script")

    def test_escaped_apostrophe_and_unicode(self):
        script = r"var channels = { '7': { name: 'Rock \'n\' Roll অ', live_url: 'https://h.example/a.m3u8' } };"
        item = '<li class="selectchannel" data-channel="7"><div class="channel-state">GOA</div></li>'
        self.assertEqual(parse_page(page(item, script), BASE)[0]["name"], "Rock 'n' Roll অ")

    def test_braces_and_comments_inside_strings(self):
        script = ("var channels = { /* old */ '7': { name: 'A } B', live_url: 'https://h.example/a.m3u8?x=//y' }, "
                  "'8': { name: 'C', live_url: 'https://h.example/c.m3u8' } };")
        items = ITEM % ("7", "", "A } B", "A } B", "GOA", "Hindi") + ITEM % ("8", "", "C", "C", "GOA", "Hindi")
        out = by_id(parse_page(page(items, script), BASE))
        self.assertEqual(out["7"]["live_url"], "https://h.example/a.m3u8?x=//y")
        self.assertEqual(out["8"]["name"], "C")

    def test_unclosed_items_do_not_merge(self):
        items = ('<li class="selectchannel" data-channel="7"><div class="channel-name">Seven</div>'
                 '<div class="channel-state">GOA</div>'
                 '<li class="selectchannel" data-channel="8"><div class="channel-name">Eight</div>'
                 '<div class="channel-state">KERALA</div>')
        script = ("var channels = { '7': { name: 'Seven', live_url: 'https://h.example/7.m3u8' }, "
                  "'8': { name: 'Eight', live_url: 'https://h.example/8.m3u8' } };")
        out = by_id(parse_page(page(items, script), BASE))
        self.assertEqual((out["7"]["name"], out["7"]["state"]), ("Seven", "Goa"))
        self.assertEqual((out["8"]["name"], out["8"]["state"]), ("Eight", "Kerala"))

    def test_duplicate_ids_first_wins_and_items_without_id_are_skipped(self):
        items = (ITEM % ("7", "", "First", "First", "GOA", "Hindi") + ITEM % ("7", "", "Second", "Second", "GOA", "Hindi")
                 + '<li class="selectchannel"><div class="channel-name">No id</div></li>')
        script = "var channels = { '7': { name: 'x', live_url: 'https://h.example/a.m3u8' } };"
        out = parse_page(page(items, script), BASE)
        self.assertEqual([s["name"] for s in out], ["First"])

    def test_only_http_links_are_accepted(self):
        script = ("var channels = { '7': { name: 'x', live_url: 'javascript:alert(1)' }, "
                  "'8': { name: 'y', live_url: 'https://h.example/y.m3u8' } };")
        items = ITEM % ("7", "data:text/html,x", "X", "X", "GOA", "Hindi") + ITEM % ("8", "", "Y", "Y", "GOA", "Hindi")
        out = by_id(parse_page(page(items, script), BASE))
        self.assertEqual(out["7"]["live_url"], "")
        self.assertEqual(out["7"]["logo"], "")
        self.assertTrue(out["8"]["live_url"])

    def test_script_text_is_never_executed(self):
        script = ("var channels = { '7': { name: 'x', live_url: 'https://h.example/a.m3u8' } };"
                  "throw new Error('should never run'); document.write('<li>');")
        items = ITEM % ("7", "", "X", "X", "GOA", "Hindi")
        self.assertEqual(len(parse_page(page(items, script), BASE)), 1)


class FullPageTests(unittest.TestCase):
    """Runs only when a full saved copy of the page exists (it is git-ignored because it is large)."""

    def test_full_page(self):
        path = FIX / "live_full.html"
        if not path.exists():
            self.skipTest("tests/fixtures/live_full.html not saved")
        stations = parse_page(path.read_text(encoding="utf-8"), BASE)
        self.assertGreater(len(stations), 200)
        self.assertEqual(sum(1 for s in stations if s["state"] == "West Bengal"), 11)


if __name__ == "__main__":
    unittest.main()
