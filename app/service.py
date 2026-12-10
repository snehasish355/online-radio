"""The Akashvani station list: fetch, check, cache on disk, refresh on a timer or on request."""
import json
import os
import threading
import time
from urllib.parse import quote, urlsplit

import requests

from . import apk, tiles
from .parser import ParseError, parse_page

MAX_PAGE_BYTES = 6 * 1024 * 1024
SAFE_PATH = "/:@!$&'()*+,;=-._~%"


class FetchError(Exception):
    pass


def fetch_page(url, user_agent):
    """Downloads the page with certificate checking on. Raises FetchError with a plain message."""
    try:
        with requests.get(url, timeout=(8, 25), stream=True,
                          headers={"User-Agent": user_agent, "Accept": "text/html,*/*;q=0.8"}) as r:
            if r.status_code != 200:
                raise FetchError("the site answered HTTP %d" % r.status_code)
            data = bytearray()
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) > MAX_PAGE_BYTES:
                    raise FetchError("the page is larger than %d MB" % (MAX_PAGE_BYTES // 1048576))
            return data.decode(r.encoding or "utf-8", "replace")
    except requests.exceptions.SSLError as exc:
        raise FetchError("secure connection failed (certificate problem): %s" % str(exc)[:120])
    except requests.exceptions.RequestException as exc:
        raise FetchError("could not reach the site: %s" % type(exc).__name__)


def proxy_path(live_url):
    """The local address a stream is played from, or '' when the stream cannot be proxied (https only)."""
    p = urlsplit(live_url or "")
    if p.scheme != "https" or not p.netloc:
        return ""
    return "/hls/" + p.netloc.lower() + quote(p.path or "/", safe=SAFE_PATH) + ("?" + p.query if p.query else "")


class StationService:
    def __init__(self, cfg, fetcher=None, clock=time.time, apk_rows=None):
        self.cfg = cfg
        self._fetch = fetcher or (lambda url: fetch_page(url, cfg.user_agent))
        self._clock = clock
        self._lock = threading.Lock()            # guards the fields below
        self._refresh_lock = threading.Lock()    # one refresh at a time
        self._stations = []
        self._updated_at = None
        self._last_attempt = None
        self._error = None                       # {kind, message, at} of the latest failed refresh
        self._hosts = frozenset()
        self._apk_rows = apk.load_rows() if apk_rows is None else apk_rows
        self._tiles = tiles.available(cfg.static_dir)
        self._apk = {}                           # station id -> link from the app's channel list
        self._learned = {}                       # host -> expiry: hosts a listed host redirected to
        self._last_manual = 0.0
        self._last_auto = 0.0
        self._file = cfg.data_dir / "stations.json"
        self._load()

    # ----- disk -----
    def _load(self):
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            stations = [s for s in data.get("stations", []) if isinstance(s, dict) and s.get("id") and s.get("name")]
            self._stations = stations
            self._updated_at = data.get("updated_at")
            self._last_attempt = data.get("last_attempt")
            self._error = data.get("error")
            self._index(stations)
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            pass                                  # damaged cache: start empty, the first refresh rebuilds it

    def _save(self):
        payload = {"stations": self._stations, "updated_at": self._updated_at, "source": self.cfg.source_url,
                   "last_attempt": self._last_attempt, "error": self._error}
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._file)

    def _index(self, stations):
        """Pairs the stations with the app's list and works out which hosts the proxy may serve."""
        self._apk = apk.match(stations, self._apk_rows)
        links = [s.get("live_url", "") for s in stations] + list(self._apk.values())
        self._hosts = frozenset(urlsplit(u).netloc.lower() for u in links if proxy_path(u))

    # ----- reading -----
    LEARN_SECONDS = 3600
    LEARN_MAX = 64

    def allowed_hosts(self):
        """Hosts in the station list, plus hosts they recently redirected to (CDN hand-offs)."""
        now = self._clock()
        with self._lock:
            live = {h for h, until in self._learned.items() if until > now}
            self._learned = {h: self._learned[h] for h in live}
            return self._hosts | live

    def learn_host(self, host):
        now = self._clock()
        with self._lock:
            if host in self._hosts:
                return
            if len(self._learned) >= self.LEARN_MAX and host not in self._learned:
                oldest = min(self._learned, key=self._learned.get)
                del self._learned[oldest]
            self._learned[host] = now + self.LEARN_SECONDS

    def find(self, station_id):
        with self._lock:
            return next((s for s in self._stations if s["id"] == station_id), None)

    def snapshot(self):
        """What /api/stations returns. Stream addresses are the local proxy paths, never the upstream ones."""
        with self._lock:
            stations = []
            for s in self._stations:
                site, app = proxy_path(s.get("live_url", "")), proxy_path(self._apk.get(s["id"], ""))
                # The app's list is the first choice; the website's link is the other one.
                first, other = (app, site) if app else (site, "")
                stations.append({"id": s["id"], "name": s["name"], "state": s.get("state", ""),
                                 "languages": s.get("languages", []), "logo": tiles.logo_for(s["name"], s.get("logo", ""), self._tiles),
                                 "url": first, "alt": other, "kind": "akashvani"})
            for s in stations:
                s["stream"] = bool(s["url"])
            now = self._clock()
            stale_after = self.cfg.refresh_hours * 3600 * 2 + 600
            warning = None
            if self._error:
                warning = dict(self._error)
            elif self._updated_at and now - self._updated_at > stale_after:
                warning = {"kind": "stale", "at": self._last_attempt,
                           "message": "The station list has not been updated for a long time."}
            elif not self._stations:
                warning = {"kind": "empty", "at": self._last_attempt, "message": "No stations loaded yet."}
            if warning:
                warning["last_success"] = self._updated_at
                if self._stations and warning["kind"] != "empty":
                    warning["message"] += " Showing the last good list."
            return {
                "stations": stations,
                "meta": {"updated_at": self._updated_at, "count": len(stations),
                         "with_stream": sum(1 for s in stations if s["stream"]),
                         "source_host": urlsplit(self.cfg.source_url).netloc,
                         "refresh_hours": self.cfg.refresh_hours, "warning": warning},
            }

    # ----- refreshing -----
    def refresh(self, reason="scheduled"):
        """Fetches and checks the page. Returns {"status": ok|failed|throttled|busy, ...}.

        reason: "scheduled" and "startup" always run; "manual" waits manual_gap_s between runs;
        "playfail" (a station would not play) waits auto_gap_s, so a dead station cannot hammer the site.
        """
        now = self._clock()
        with self._lock:
            if reason == "manual" and now - self._last_manual < self.cfg.manual_gap_s:
                return {"status": "throttled", "retry_after": int(self.cfg.manual_gap_s - (now - self._last_manual)) + 1}
            if reason == "playfail" and now - self._last_auto < self.cfg.auto_gap_s:
                return {"status": "throttled", "retry_after": int(self.cfg.auto_gap_s - (now - self._last_auto)) + 1}
            if reason == "manual":
                self._last_manual = now
            elif reason == "playfail":
                self._last_auto = now
        if not self._refresh_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            return self._do_refresh()
        finally:
            self._refresh_lock.release()

    def _fail(self, kind, message):
        with self._lock:
            self._last_attempt = self._clock()
            self._error = {"kind": kind, "message": message, "at": self._last_attempt}
            try:
                self._save()
            except OSError:
                pass
        return {"status": "failed", "kind": kind, "message": message}

    def _do_refresh(self):
        try:
            html = self._fetch(self.cfg.source_url)
        except FetchError as exc:
            return self._fail("fetch", "The station page could not be downloaded: %s." % exc)
        try:
            new = parse_page(html, self.cfg.source_url)
        except ParseError as exc:
            return self._fail("parse", "The station page was reached but could not be read: %s." % exc)
        with self._lock:
            old = self._stations
        old_streams = sum(1 for s in old if s.get("live_url"))
        new_streams = sum(1 for s in new if s["live_url"])
        ratio = self.cfg.min_ratio_percent / 100.0
        if old and (len(new) < len(old) * ratio or (old_streams >= 10 and new_streams < old_streams * ratio)):
            return self._fail("shrunk", "The new list is much smaller (%d stations, %d with streams, before %d and %d), "
                              "so it was not used." % (len(new), new_streams, len(old), old_streams))
        with self._lock:
            self._stations = new
            self._index(new)
            self._updated_at = self._last_attempt = self._clock()
            self._error = None
            try:
                self._save()
            except OSError as exc:
                return {"status": "ok", "count": len(new), "warning": "could not save to disk: %s" % exc}
        return {"status": "ok", "count": len(new)}

    def next_due_in(self):
        """Seconds until the next scheduled refresh (shorter after a failure)."""
        with self._lock:
            base = self.cfg.refresh_hours * 3600
            if self._error:
                return min(base, 900)
            if not self._updated_at:
                return 0
            return max(0, self._updated_at + base - self._clock())

    def run_forever(self, stop):
        """Background loop: refresh when due. `stop` is a threading.Event."""
        while not stop.is_set():
            wait = self.next_due_in()
            if wait <= 0:
                try:
                    self.refresh("scheduled")
                except Exception:               # never let the loop die
                    pass
                wait = max(60, self.next_due_in())
            stop.wait(min(wait, 3600))
