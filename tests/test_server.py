"""HTTP-level tests: API, My Stations calls, static files, and the stream proxy rules."""
import io
import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import proxy, server  # noqa: E402
from app.config import Config  # noqa: E402
from app.server import App, build_server  # noqa: E402

SAMPLE = (Path(__file__).resolve().parent / "fixtures" / "sample_live.html").read_text(encoding="utf-8")
H = {"X-Radio": "1"}


class FakeResp:
    def __init__(self, body=b"", status=200, ctype="audio/aac", headers=None):
        self.status_code = status
        self.headers = {"Content-Type": ctype, **(headers or {})}
        if body and "Content-Length" not in self.headers:
            self.headers["Content-Length"] = str(len(body))
        self._body = body

    def iter_content(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i:i + n]

    def close(self):
        pass


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = Config(data_dir=Path(cls.tmp.name), host="127.0.0.1", port=0)
        cls.app = App(cfg, fetcher=lambda url: SAMPLE)
        cls.app.stations.refresh("startup")
        cls.httpd = build_server(cls.app, "127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        cls.sess = requests.Session()
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.sess.close()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        proxy._ok.clear()                      # the "host is public" memory must not leak between tests

    def get(self, path, **kw):
        # A Session, because some tests patch requests.get (used by the proxy) for the whole module.
        return self.sess.get(self.base + path, timeout=10, **kw)

    # ----- API -----
    def test_stations_health(self):
        d = self.get("/api/stations").json()
        self.assertEqual(d["meta"]["count"], 9)
        self.assertEqual(d["meta"]["source_host"], "akashvani.gov.in")
        h = self.get("/api/health").json()
        self.assertTrue(h["ok"])
        self.assertEqual(h["stations"], 9)
        self.assertGreaterEqual(h["my_stations"], 3)

    def test_security_headers_on_every_kind_of_answer(self):
        for path in ("/", "/api/stations", "/nope"):
            r = self.get(path)
            self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"], path)
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    def test_refresh_needs_the_header_and_returns_the_list(self):
        self.assertEqual(requests.post(self.base + "/api/refresh", timeout=10).status_code, 403)
        r = requests.post(self.base + "/api/refresh?reason=playfail", headers=H, timeout=10)
        self.assertEqual(r.status_code, 200)
        self.assertIn(r.json()["status"], ("ok", "throttled"))
        self.assertEqual(r.json()["meta"]["count"], 9)

    def test_manual_refresh_twice_gives_429(self):
        requests.post(self.base + "/api/refresh", headers=H, timeout=10)
        r = requests.post(self.base + "/api/refresh", headers=H, timeout=10)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["status"], "throttled")

    # ----- My Stations -----
    def test_my_stations_flow(self):
        base = self.base + "/api/my"
        self.assertEqual(requests.post(base, json={"name": "x", "url": "https://a.b/c"}, timeout=10).status_code, 403)
        r = requests.post(base, json={"name": "Test FM", "url": "https://a.b/live.m3u8"}, headers=H, timeout=10)
        self.assertEqual(r.status_code, 201)
        sid = r.json()["id"]
        r = requests.put("%s/%s" % (base, sid), json={"name": "Test FM 2", "url": "http://a.b/live"}, headers=H, timeout=10)
        self.assertEqual(r.json()["url"], "http://a.b/live")
        bad = requests.post(base, json={"name": "Bad", "url": "ftp://a.b/x"}, headers=H, timeout=10)
        self.assertEqual(bad.status_code, 400)
        self.assertIn("http", bad.json()["error"])
        self.assertTrue(any(s["id"] == sid for s in self.get("/api/my").json()["stations"]))
        exp = self.get("/api/my/export")
        self.assertIn("attachment", exp.headers["Content-Disposition"])
        self.assertEqual(exp.json()["format"], "online-radio-my-stations")
        self.assertEqual(requests.delete("%s/%s" % (base, sid), headers=H, timeout=10).status_code, 200)
        self.assertEqual(requests.delete("%s/%s" % (base, sid), headers=H, timeout=10).status_code, 404)

    def test_import_endpoint(self):
        r = requests.post(self.base + "/api/my/import", json={"stations": [{"name": "Imp", "url": "https://i.example/s"}]},
                          headers=H, timeout=10)
        self.assertEqual(r.json()["added"], 1)
        r = requests.post(self.base + "/api/my/import", data="not json", headers=dict(H, **{"Content-Type": "application/json"}),
                          timeout=10)
        self.assertEqual(r.status_code, 400)

    def test_my_station_urls_never_go_through_the_proxy(self):
        # A My Station address is not a station-list host, so the proxy refuses it.
        requests.post(self.base + "/api/my", json={"name": "Z", "url": "https://stream.zeno.fm/zzz"}, headers=H, timeout=10)
        self.assertEqual(self.get("/hls/stream.zeno.fm/zzz").status_code, 403)

    # ----- static -----
    def test_static_files_and_traversal(self):
        self.assertIn("<title>Radio</title>", self.get("/").text)
        self.assertEqual(self.get("/manifest.webmanifest").headers["Content-Type"].split(";")[0], "application/manifest+json")
        self.assertEqual(self.get("/vendor/hls.min.js").status_code, 200)
        self.assertEqual(self.get("/sw.js").headers["Service-Worker-Allowed"], "/")
        for bad in ("/..%2fapp%2fserver.py", "/%2e%2e/app/server.py", "/static/../app/server.py"):
            self.assertEqual(requests.get(self.base + bad, timeout=10).status_code, 404, bad)

    # ----- proxy rules -----
    def test_proxy_refuses_hosts_that_are_not_in_the_list(self):
        for host in ("example.com", "127.0.0.1", "169.254.169.254", "localhost:9"):
            r = self.get("/hls/%s/x.m3u8" % host)
            self.assertEqual(r.status_code, 403, host)

    def test_proxy_refuses_non_public_addresses(self):
        with mock.patch.object(proxy, "resolve", return_value=["0.0.0.0"]):
            r = self.get("/hls/radio.wavespb.com/live/1f781b48497e67d3/1f781b48497e67d3.m3u8")
        self.assertEqual(r.status_code, 502)
        self.assertIn("DNS filter", r.json()["error"])
        with mock.patch.object(proxy, "resolve", return_value=["192.168.1.5"]):
            self.assertEqual(self.get("/hls/radio.wavespb.com/live/x/x.m3u8").status_code, 502)

    def test_proxy_rewrites_playlists_and_passes_segments(self):
        playlist = (b"#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"https://radio.wavespb.com/k/key.bin\"\n"
                    b"#EXTINF:6,\nseg1.aac\n#EXTINF:6,\nhttps://radio.wavespb.com/live/x/seg2.aac\n"
                    b"#EXTINF:6,\nhttps://evil.example/seg3.aac\n")
        public = ["93.184.216.34"]
        with mock.patch.object(proxy, "resolve", return_value=public), \
                mock.patch.object(proxy._session, "get", return_value=FakeResp(playlist, ctype="application/x-mpegURL")):
            r = self.get("/hls/radio.wavespb.com/live/x/x.m3u8")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Content-Type"], "application/vnd.apple.mpegurl")
        text = r.text
        self.assertIn("/hls/radio.wavespb.com/live/x/seg1.aac", text)      # relative becomes a proxy path
        self.assertIn("/hls/radio.wavespb.com/live/x/seg2.aac", text)     # absolute allowed host goes via proxy
        self.assertIn('URI="/hls/radio.wavespb.com/k/key.bin"', text)
        self.assertIn("https://evil.example/seg3.aac", text)               # not rewritten, so the browser cannot use it
        with mock.patch.object(proxy, "resolve", return_value=public), \
                mock.patch.object(proxy._session, "get", return_value=FakeResp(b"\x00\x01" * 100)) as g:
            r = self.get("/hls/radio.wavespb.com/live/x/seg1.aac")
        self.assertEqual(r.content, b"\x00\x01" * 100)
        self.assertEqual(g.call_args.kwargs.get("allow_redirects"), False)
        self.assertNotIn("verify", g.call_args.kwargs)                     # certificate checking stays at the default (on)

    def test_segment_mislabelled_as_playlist_is_passed_through_untouched(self):
        ts = bytes([0x47, 0x40, 0x00, 0x10]) + bytes(range(256)) * 3        # binary, not valid UTF-8 text
        fake = FakeResp(ts, ctype="application/vnd.apple.mpegurl")
        with mock.patch.object(proxy, "resolve", return_value=["93.184.216.34"]), \
                mock.patch.object(proxy._session, "get", return_value=fake):
            r = self.get("/hls/radio.wavespb.com/live/x/seg-1.ts")
        self.assertEqual(r.content, ts)
        self.assertEqual(r.headers["Content-Type"], "video/mp2t")

    def test_playlist_is_found_by_content_even_without_m3u8_name(self):
        fake = FakeResp(b"#EXTM3U\nseg.ts\n", ctype="text/plain")
        with mock.patch.object(proxy, "resolve", return_value=["93.184.216.34"]), \
                mock.patch.object(proxy._session, "get", return_value=fake):
            r = self.get("/hls/radio.wavespb.com/live/x/playlist")
        self.assertEqual(r.headers["Content-Type"], "application/vnd.apple.mpegurl")

    def test_proxy_follows_a_cdn_handoff_and_remembers_the_host(self):
        public = ["93.184.216.34"]
        redirect = FakeResp(status=302, headers={"Location": "https://cdn.example/x/x.m3u8"})
        playlist = FakeResp(b"#EXTM3U\nseg.aac\nhttps://cdn.example/x/seg2.aac\n", ctype="application/vnd.apple.mpegurl")
        with mock.patch.object(proxy, "resolve", return_value=public), \
                mock.patch.object(proxy._session, "get", side_effect=[redirect, playlist]) as g:
            r = self.get("/hls/radio.wavespb.com/live/x/x.m3u8")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(g.call_args_list[1].args[0], "https://cdn.example/x/x.m3u8")
        self.assertIn("/hls/cdn.example/x/seg2.aac", r.text)             # absolute link on the learned host goes via proxy
        # the learned host can now be asked for directly (segments); an unrelated host still cannot
        with mock.patch.object(proxy, "resolve", return_value=public), \
                mock.patch.object(proxy._session, "get", return_value=FakeResp(b"\x01" * 10)):
            self.assertEqual(self.get("/hls/cdn.example/x/seg.aac").status_code, 200)
        self.assertEqual(self.get("/hls/other.example/x/seg.aac").status_code, 403)

    def test_proxy_redirect_rules(self):
        public = ["93.184.216.34"]
        for location, status in (("http://evil.example/x.m3u8", 403), ("https://evil.example/x.m3u8", 502)):
            redirect = FakeResp(status=302, headers={"Location": location})
            # the second host resolves to a home-network address, so https://evil.example must be refused
            answers = iter([public, ["192.168.1.9"]])
            proxy._ok.clear()                  # so both lookups really happen
            with mock.patch.object(proxy, "resolve", side_effect=lambda n, pt: next(answers)), \
                    mock.patch.object(proxy._session, "get", return_value=redirect):
                r = self.get("/hls/radio.wavespb.com/live/x/x.m3u8")
            self.assertEqual(r.status_code, status, location)
        loop = FakeResp(status=302, headers={"Location": "https://loop.example/a"})
        with mock.patch.object(proxy, "resolve", return_value=public), mock.patch.object(proxy._session, "get", return_value=loop):
            self.assertEqual(self.get("/hls/radio.wavespb.com/live/x/x.m3u8").status_code, 502)       # too many hops

    def test_now_playing_report_shows_up_in_subsonic_form(self):
        body = {"playerId": "0123456789abcdef", "station": "Red FM", "song": "A Song"}
        self.assertEqual(requests.post(self.base + "/api/now-playing", json=body, timeout=10).status_code, 403)
        self.assertEqual(requests.post(self.base + "/api/now-playing", json=body, headers=H, timeout=10).status_code, 200)
        self.assertEqual(requests.post(self.base + "/api/now-playing", json={}, headers=H, timeout=10).status_code, 400)
        r = self.get("/rest/getNowPlaying.view?u=someone&p=secret&f=json")
        reply = r.json()["subsonic-response"]
        self.assertEqual((reply["status"], reply["version"]), ("ok", "1.16.1"))
        entry = reply["nowPlaying"]["entry"][0]
        self.assertEqual((entry["title"], entry["artist"]), ("A Song", "Red FM"))
        requests.post(self.base + "/api/now-playing", json={"playerId": body["playerId"], "stopped": True},
                      headers=H, timeout=10)
        self.assertEqual(self.get("/rest/getNowPlaying.view").json()["subsonic-response"]["nowPlaying"], {"entry": []})

    def test_get_now_playing_for_a_widget(self):
        pid = "fedcba9876543210"
        body = {"playerId": pid, "station": "Ankora", "song": "A Song", "logo": "https://img.example/a.png"}
        requests.post(self.base + "/api/now-playing", json=body, headers=H, timeout=10)
        r = self.get("/api/now-playing")
        self.assertNotIn(pid, r.text)
        d = r.json()
        self.assertEqual(d["count"], 1)
        self.assertEqual({k: d["players"][0][k] for k in ("station", "song", "logo")},
                         {k: body[k] for k in ("station", "song", "logo")})
        entry = self.get("/rest/getNowPlaying.view").json()["subsonic-response"]["nowPlaying"]["entry"][0]
        self.assertEqual((entry["title"], entry["playerName"]), ("A Song", d["players"][0]["player"]))
        requests.post(self.base + "/api/now-playing", json={"playerId": pid, "stopped": True}, headers=H, timeout=10)
        self.assertEqual(self.get("/api/now-playing").json(), {"count": 0, "players": []})

    def test_other_subsonic_calls_give_status_and_version_only(self):
        for name in ("ping", "getArtists", "getAlbumList2"):
            r = self.get("/rest/%s.view?u=a&p=b" % name)
            self.assertEqual(r.json(), {"subsonic-response": {"status": "ok", "version": "1.16.1"}}, name)
        self.assertEqual(self.get("/rest/getSong.view").status_code, 404)

    def test_subsonic_credentials_are_never_logged(self):
        log = io.StringIO()
        with mock.patch.object(server.sys, "stderr", log):
            self.get("/rest/ping.view?u=zz-user&p=zz-secret")
            self.get("/rest/nothing.view?u=zz-user&p=zz-secret")
            requests.post(self.base + "/rest/ping.view?p=zz-secret", timeout=10)
            requests.put(self.base + "/rest/ping.view?p=zz-secret", timeout=10)
            host, port = self.base.split("//")[1].split(":")
            for line in (b"GET /rest/ping.view?p=zz-secret extra words HTTP/1.1", b"BOGUS /rest/ping.view?p=zz-secret"):
                with socket.create_connection((host, int(port)), timeout=5) as s:
                    s.sendall(line + b"\r\n\r\n")
                    while s.recv(4096):
                        pass
        self.assertIn("/rest/ping.view", log.getvalue())
        self.assertNotIn("zz-", log.getvalue())

    def test_proxy_is_get_only(self):
        r = requests.post(self.base + "/hls/radio.wavespb.com/x.m3u8", headers=H, timeout=10)
        self.assertEqual(r.status_code, 404)


class NowPlayingStoreTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.store = server.NowPlaying(clock=lambda: self.now)

    def report(self, pid="player-aaaa", station="Red FM", song=""):
        self.store.report({"playerId": pid, "station": station, "song": song})

    def test_title_is_the_song_or_else_the_station(self):
        self.report()
        e = self.store.entries()[0]
        self.assertEqual((e["title"], e["artist"], e["album"], e["username"]), ("Red FM", "Red FM", "Radio", "radio"))
        self.report(song="A Song")
        self.assertEqual([x["title"] for x in self.store.entries()], ["A Song"])
        self.assertEqual(self.store.entries()[0]["playerName"], e["playerName"])

    def test_entries_expire_after_60_seconds(self):
        self.report()
        self.now += 59
        self.assertEqual(len(self.store.entries()), 1)
        self.now += 1
        self.assertEqual(self.store.entries(), [])

    def test_stopped_removes_only_that_player(self):
        self.report("player-aaaa")
        self.report("player-bbbb", station="Ankora")
        self.store.report({"playerId": "player-aaaa", "stopped": True})
        self.assertEqual([x["artist"] for x in self.store.entries()], ["Ankora"])

    def test_at_most_20_players_and_unique_names(self):
        for i in range(25):
            self.now += 1
            self.report("player-%04d" % i, station="S%d" % i)
        entries = self.store.entries()
        self.assertEqual(len(entries), 20)
        self.assertEqual({e["artist"] for e in entries}, {"S%d" % i for i in range(5, 25)})
        self.assertEqual(len({e["playerName"] for e in entries}), 20)

    def test_players_give_logo_and_short_name_but_never_the_id(self):
        self.store.report({"playerId": "player-aaaa", "station": "Red FM", "logo": " https://img.example/a.png "})
        (p,) = self.store.players()
        self.assertEqual(sorted(p), ["logo", "player", "song", "state", "station"])
        self.assertEqual((p["station"], p["song"], p["logo"]), ("Red FM", "", "https://img.example/a.png"))
        self.assertNotIn("player-aaaa", repr(p))
        self.now += 60
        self.assertEqual(self.store.players(), [])

    def test_a_paused_player_stays_listed_and_says_so(self):
        self.report("player-aaaa", station="Ankora")
        self.store.report({"playerId": "player-bbbb", "station": "Red FM", "song": "A Song", "paused": True})
        self.assertEqual([(p["station"], p["state"]) for p in self.store.players()],
                         [("Ankora", "playing"), ("Red FM", "paused")])
        self.assertEqual([e["title"] for e in self.store.entries()], ["Ankora", "A Song (paused)"])
        self.report("player-bbbb", station="Red FM")
        self.assertEqual(self.store.players()[1]["state"], "playing")

    def test_muted_is_a_state_and_paused_wins_over_it(self):
        body = {"playerId": "player-aaaa", "station": "Red FM", "muted": True}
        self.store.report(body)
        self.assertEqual(self.store.players()[0]["state"], "muted")
        self.assertEqual(self.store.entries()[0]["title"], "Red FM (muted)")
        self.store.report(dict(body, paused=True))
        self.assertEqual(self.store.players()[0]["state"], "paused")
        self.store.report(dict(body, muted=False))
        self.assertEqual(self.store.players()[0]["state"], "playing")

    def test_only_http_logos_of_limited_length_are_kept(self):
        for logo in (None, 5, "javascript:alert(1)", "data:image/png;base64,AA", "ftp://h/a.png", "/icons/a.png",
                     "https://h/a b.png", "http://[bad", "https://h/" + "a" * 2000):
            self.store.report({"playerId": "player-aaaa", "station": "S", "logo": logo})
            self.assertEqual(self.store.players()[0]["logo"], "", repr(logo)[:60])
        self.store.report({"playerId": "player-aaaa", "station": "S", "logo": "http://h/a.png"})
        self.assertEqual(self.store.players()[0]["logo"], "http://h/a.png")

    def test_bad_reports_are_refused_and_long_text_is_cut(self):
        for body in (None, [], {}, {"playerId": "short", "station": "x"}, {"playerId": "bad id !!!!", "station": "x"},
                     {"playerId": "player-aaaa"}, {"playerId": "player-aaaa", "station": 5},
                     {"playerId": "player-aaaa", "station": "x", "song": ["y"]}):
            with self.assertRaises(server.ValidationError, msg=repr(body)):
                self.store.report(body)
        self.report(station="n" * 500, song="a\r\nb\x00" + "s" * 500)
        e = self.store.entries()[0]
        self.assertEqual((len(e["artist"]), len(e["title"])), (200, 200))
        self.assertTrue(e["title"].startswith("a b s"))


class ProxyUnitTests(unittest.TestCase):
    def test_rewrite_leaves_comments_and_blank_lines(self):
        out = proxy.rewrite_playlist("#EXTM3U\n\n#EXT-X-VERSION:3\nseg.ts\n", "https://h.example/a/b.m3u8", {"h.example"})
        self.assertEqual(out, "#EXTM3U\n\n#EXT-X-VERSION:3\n/hls/h.example/a/seg.ts\n")

    def test_relative_links_follow_the_final_address_after_a_redirect(self):
        # playlist reached at the CDN address: its relative segment names must point at the CDN, not the first host
        out = proxy.rewrite_playlist("#EXTM3U\n#EXTINF:8,\nseg-1.ts\n", "https://cdn.example/id/id.m3u8",
                                     {"radio.example", "cdn.example"})
        self.assertIn("\n/hls/cdn.example/id/seg-1.ts\n", out)


if __name__ == "__main__":
    unittest.main()
