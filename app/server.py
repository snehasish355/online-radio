"""HTTP server (standard library) for the radio app.

  python -m app.server            run the app
  python -m app.server --health   exit 0 when the app answers (used by the container health check)
"""
import hashlib
import json
import mimetypes
import re
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from . import proxy
from .config import Config
from .mystations import MyStations, ValidationError, clean_url
from .service import StationService

mimetypes.add_type("image/webp", ".webp")          # not known to every Python build
VERSION = "1.8"
MAX_BODY = 1024 * 1024
SUBSONIC_VERSION = "1.16.1"
SUBSONIC_CALLS = ("/rest/ping.view", "/rest/getNowPlaying.view", "/rest/getArtists.view", "/rest/getAlbumList2.view")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: http: data:; "
       "media-src 'self' blob: data: https: http:; connect-src 'self' https://api.zeno.fm; worker-src 'self' blob:; "
       "manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")


class NowPlaying:
    """Who is playing what, for dashboards. Memory only: nothing is saved, and a restart empties it."""
    TTL = 60                # seconds without a report before a player is forgotten
    MAX_PLAYERS = 20
    MAX_TEXT = 200

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._players = {}  # playerId -> {"station", "song", "logo", "paused", "muted", "name", "seen"}

    def _expire(self):
        limit = self._clock() - self.TTL
        for pid in [p for p, e in self._players.items() if e["seen"] <= limit]:
            del self._players[pid]

    @classmethod
    def _text(cls, value, what):
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValidationError("%s must be text." % what)
        value = "".join(c if c.isprintable() else " " for c in value)
        return " ".join(value.split())[:cls.MAX_TEXT]

    @staticmethod
    def _logo(value):
        """An http or https address of limited length, otherwise nothing. A bad logo never refuses the report."""
        try:
            return clean_url(value, "Logo URL", required=False)
        except ValueError:
            return ""

    def _name(self, pid):
        """Short and stable for one player, and different from every other current player."""
        digest = hashlib.sha256(pid.encode("ascii")).hexdigest()
        taken = {e["name"] for e in self._players.values()}
        size = 4
        while "player-" + digest[:size] in taken:
            size += 1
        return "player-" + digest[:size]

    def report(self, body):
        if not isinstance(body, dict):
            raise ValidationError("Expected a JSON object.")
        pid = body.get("playerId")
        if not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", pid):
            raise ValidationError("playerId is missing or not valid.")
        stopped = body.get("stopped") is True
        station = "" if stopped else self._text(body.get("station"), "station")
        song = "" if stopped else self._text(body.get("song"), "song")
        logo = "" if stopped else self._logo(body.get("logo"))
        if not stopped and not station:
            raise ValidationError("station is required.")
        with self._lock:
            self._expire()
            if stopped:
                self._players.pop(pid, None)
                return
            old = self._players.get(pid)
            if old is None and len(self._players) >= self.MAX_PLAYERS:      # full: the quietest one makes room
                del self._players[min(self._players, key=lambda p: self._players[p]["seen"])]
            self._players[pid] = {"station": station, "song": song, "logo": logo, "paused": body.get("paused") is True,
                                  "muted": body.get("muted") is True,
                                  "seen": self._clock(),
                                  "name": old["name"] if old else self._name(pid)}

    @staticmethod
    def _state(e):
        """"paused" wins over "muted": a muted player that is also paused is not playing at all."""
        return "paused" if e["paused"] else "muted" if e["muted"] else "playing"

    def players(self):
        """For a custom dashboard widget. The playerId stays private; "player" is the short name."""
        with self._lock:
            self._expire()
            return [{"station": e["station"], "song": e["song"], "logo": e["logo"], "player": e["name"],
                     "state": self._state(e)}
                    for e in self._players.values()]

    def entries(self):
        """In the shape of Subsonic's getNowPlaying entries."""
        with self._lock:
            self._expire()
            # Subsonic has no field for "paused" or "muted", so the title says it.
            return [{"title": (e["song"] or e["station"]) + ("" if self._state(e) == "playing" else " (%s)" % self._state(e)), "artist": e["station"], "album": "Radio",
                     "username": "radio", "playerName": e["name"]} for e in self._players.values()]


class App:
    def __init__(self, cfg, fetcher=None):
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg
        self.stations = StationService(cfg, fetcher=fetcher)
        self.mine = MyStations(cfg.data_dir)
        self.now_playing = NowPlaying()
        self.proxy_slots = threading.BoundedSemaphore(24)
        self.started = time.time()


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "online-radio"
        sys_version = ""
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt, *args):
            message = fmt % args
            if "/rest/" in message:                 # Subsonic clients put a user name and password in the query
                message = re.sub(r"\?.*( HTTP/[\d.]+)", r"\1", message)
                message = message.split("?", 1)[0]  # a malformed request line: drop everything after the "?"
            sys.stderr.write("%s %s\n" % (self.address_string(), message))

        # ----- helpers -----
        def _headers(self, status, ctype, length=None, cache="no-store", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def _json(self, obj, status=200, extra=None):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._headers(status, "application/json; charset=utf-8", len(body), extra=extra)
            if self.command != "HEAD":
                self.wfile.write(body)

        def _error(self, status, message):
            self._json({"error": message}, status)

        def _body_json(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY:
                raise ValidationError("The request body is missing or too large.")
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                raise ValidationError("The request body is not valid JSON.")

        def _guard_write(self):
            """State-changing calls need a custom header, which other websites cannot send."""
            if self.headers.get("X-Radio") != "1":
                self._error(403, "Missing X-Radio header.")
                return False
            return True

        # ----- routing -----
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = urlsplit(self.path).path
            try:
                if path == "/api/stations":
                    self._json(app.stations.snapshot())
                elif path == "/api/health":
                    self._json(self._health())
                elif path == "/api/my":
                    self._json({"stations": app.mine.list()})
                elif path == "/api/now-playing":
                    players = app.now_playing.players()
                    self._json({"count": len(players), "players": players})
                elif path in SUBSONIC_CALLS:
                    self._subsonic(path)
                elif path == "/api/my/export":
                    body = json.dumps(app.mine.export(), ensure_ascii=False, indent=1).encode("utf-8")
                    self._headers(200, "application/json; charset=utf-8", len(body),
                                  extra={"Content-Disposition": 'attachment; filename="my-stations.json"'})
                    self.wfile.write(body)
                elif path.startswith("/hls/"):
                    self._hls()
                elif path.startswith("/api/"):
                    self._error(404, "Unknown API call.")
                else:
                    self._static(path)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass

        def do_POST(self):
            path = urlsplit(self.path).path
            if not self._guard_write():
                return
            try:
                if path == "/api/refresh":
                    q = urlsplit(self.path).query
                    reason = "playfail" if "reason=playfail" in q else "manual"
                    result = app.stations.refresh(reason)
                    self._json(dict(result, **app.stations.snapshot()), 429 if result["status"] == "throttled"
                               and reason == "manual" else 200)
                elif path == "/api/my":
                    self._json(app.mine.add(self._body_json()), 201)
                elif path == "/api/now-playing":
                    app.now_playing.report(self._body_json())
                    self._json({"ok": True})
                elif path == "/api/my/import":
                    body = self._body_json()
                    mode = "replace" if "mode=replace" in urlsplit(self.path).query else "merge"
                    self._json(app.mine.import_(body, mode))
                else:
                    self._error(404, "Unknown API call.")
            except ValidationError as exc:
                self._error(400, str(exc))
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_PUT(self):
            m = re.fullmatch(r"/api/my/([\w-]+)", urlsplit(self.path).path)
            if not m:
                return self._error(404, "Unknown API call.")
            if not self._guard_write():
                return
            try:
                rec = app.mine.update(m.group(1), self._body_json())
                self._json(rec) if rec else self._error(404, "No such station.")
            except ValidationError as exc:
                self._error(400, str(exc))

        def do_DELETE(self):
            m = re.fullmatch(r"/api/my/([\w-]+)", urlsplit(self.path).path)
            if not m:
                return self._error(404, "Unknown API call.")
            if not self._guard_write():
                return
            self._json({"ok": True}) if app.mine.delete(m.group(1)) else self._error(404, "No such station.")

        # ----- pieces -----
        def _health(self):
            snap = app.stations.snapshot()
            meta = snap["meta"]
            return {"ok": True, "version": VERSION, "stations": meta["count"], "with_stream": meta["with_stream"],
                    "updated_at": meta["updated_at"], "warning": (meta["warning"] or {}).get("kind"),
                    "my_stations": len(app.mine.list()), "uptime_s": int(time.time() - app.started)}

        def _subsonic(self, path):
            """Read-only, just enough for a dashboard's Navidrome integration. u, p and other parameters are ignored."""
            reply = {"status": "ok", "version": SUBSONIC_VERSION}
            if path == "/rest/getNowPlaying.view":
                reply["nowPlaying"] = {"entry": app.now_playing.entries()}
            self._json({"subsonic-response": reply})

        def _static(self, path):
            rel = unquote(path).lstrip("/") or "index.html"
            root = app.cfg.static_dir.resolve()
            target = (root / rel).resolve()
            if root not in target.parents or not target.is_file():
                return self._error(404, "Not found.")
            data = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith(("json", "javascript")):
                ctype += "; charset=utf-8"
            long_cache = rel.startswith(("vendor/", "icons/", "tiles/"))
            extra = {"Service-Worker-Allowed": "/"} if rel == "sw.js" else None
            self._headers(200, ctype, len(data), "public, max-age=86400" if long_cache else "no-cache", extra)
            if self.command != "HEAD":
                self.wfile.write(data)

        def _hls(self):
            if not app.proxy_slots.acquire(blocking=False):
                return self._error(503, "Too many streams at once.")
            resp = None
            try:
                raw = self.path[len("/hls/"):]
                host, _, tail = raw.partition("/")
                host = unquote(host).lower()
                resp, final = proxy.open_upstream(host, tail, app.stations.allowed_hosts(), app.cfg.user_agent,
                                                  app.cfg.allow_private_upstream, learn=app.stations.learn_host)
                allowed = app.stations.allowed_hosts()          # now includes any host we were redirected to
                ctype = resp.headers.get("Content-Type", "application/octet-stream")
                chunks = resp.iter_content(16384)
                first = next(chunks, b"")
                path = urlsplit(final).path
                if proxy.is_playlist(path, first[:64]):
                    data = first + b"".join(chunks)
                    if len(data) > proxy.MAX_PLAYLIST_BYTES:
                        raise proxy.ProxyError(502, "The playlist is too large.")
                    text = proxy.rewrite_playlist(data.decode("utf-8", "replace"), final, allowed)
                    body = text.encode("utf-8")
                    self._headers(200, "application/vnd.apple.mpegurl", len(body), "no-store")
                    self.wfile.write(body)
                else:
                    if "mpegurl" in ctype.lower():                   # a segment mislabelled as a playlist
                        ctype = "video/mp2t" if path.lower().endswith(".ts") else "application/octet-stream"
                    length = resp.headers.get("Content-Length")
                    self._headers(200, ctype, int(length) if length and length.isdigit() else None, "public, max-age=30")
                    self.wfile.write(first)
                    for chunk in chunks:
                        self.wfile.write(chunk)
            except proxy.ProxyError as exc:
                sys.stderr.write("proxy refused %s: %s\n" % (self.path[:120], exc.message))
                self._error(exc.status, exc.message)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass
            except Exception as exc:                        # upstream dropped mid-stream, etc.
                try:
                    self._error(502, "Stream error: %s" % type(exc).__name__)
                except Exception:
                    pass
            finally:
                if resp is not None:
                    resp.close()
                app.proxy_slots.release()

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32


def build_server(app, host=None, port=None):
    cfg = app.cfg
    httpd = Server((host or cfg.host, cfg.port if port is None else port), make_handler(app))
    if cfg.tls_cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cfg.data_dir / cfg.tls_cert, cfg.data_dir / (cfg.tls_key or cfg.tls_cert))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


def health_check(cfg):
    """Exit code for the container health check. Only a local TCP connect, so no certificate is involved."""
    try:
        with socket.create_connection(("127.0.0.1", cfg.port), timeout=4):
            return 0
    except OSError:
        return 1


def main():
    cfg = Config.from_env()
    if "--health" in sys.argv:
        sys.exit(health_check(cfg))
    try:
        app = App(cfg)
    except OSError as exc:
        sys.exit("CANNOT USE THE DATA FOLDER %s: %s" % (cfg.data_dir, exc))
    try:
        httpd = build_server(app)
    except (OSError, ssl.SSLError) as exc:
        sys.exit("CANNOT START: %s" % exc)
    stop = threading.Event()
    threading.Thread(target=app.stations.run_forever, args=(stop,), daemon=True, name="refresher").start()
    scheme = "https" if cfg.tls_cert else "http"
    print("online-radio %s on %s://%s:%d  source=%s  data=%s" % (VERSION, scheme, cfg.host, cfg.port,
                                                                  cfg.source_url, cfg.data_dir), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


if __name__ == "__main__":
    main()
