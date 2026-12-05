"""Stream proxy for Akashvani streams only.

Browsers cannot read these streams directly (the stream hosts send no CORS headers), so playlists and
segments pass through here. It is not an open proxy:
  * only https, only GET, only hosts that appear in the current station list;
  * redirects are followed by hand, at most 3 hops, only to https, only to public addresses. A host that a listed
    host redirects to (the Akashvani streams hand off to a CDN) is remembered for an hour so its playlists work;
  * the host must resolve to a public address (no home network, no loopback, no 0.0.0.0);
  * certificates are always verified.
My Stations never go through here.
"""
import ipaddress
import re
import socket
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import requests

from .service import SAFE_PATH

MAX_PLAYLIST_BYTES = 2 * 1024 * 1024
MAX_HOPS = 3
OK_SECONDS = 60                     # a host found to be public is not looked up again for a minute

# One shared session: connections to the CDN are reused instead of a new TCP + TLS handshake per segment.
_session = requests.Session()
_adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=32)
_session.mount("https://", _adapter)
_ok = {}                            # host -> time it was last found public
_ok_lock = threading.Lock()


class ProxyError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def resolve(name, port):
    """The IP addresses of a host name (its own function so tests can replace it)."""
    return [info[4][0] for info in socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)]


def check_public(host, allow_private=False):
    """Raises ProxyError unless every address of `host` is a public one."""
    now = time.monotonic()
    with _ok_lock:
        if now - _ok.get((host, allow_private), -1e9) < OK_SECONDS:
            return
    name, _, port = host.partition(":")
    try:
        addresses = resolve(name, int(port) if port.isdigit() else 443)
    except socket.gaierror:
        raise ProxyError(502, "The stream host %s could not be found (DNS). If your network has a DNS filter "
                                  "(Pi-hole, AdGuard), it may be blocking this host." % name)
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not allow_private and not ip.is_global:
            raise ProxyError(502, "The stream host %s resolves to %s, which is not a public address. "
                                  "A DNS filter on your network is probably blocking it." % (name, ip))
    with _ok_lock:
        if len(_ok) > 256:
            _ok.clear()
        _ok[(host, allow_private)] = now


def is_playlist(path, head):
    """A playlist has an .m3u8 name or starts with #EXTM3U. The Content-Type is not trusted: one stream host
    labels its .ts audio segments as application/vnd.apple.mpegurl."""
    return path.lower().split("?")[0].endswith(".m3u8") or head.lstrip().startswith(b"#EXTM3U")


def _local(url):
    p = urlsplit(url)
    return "/hls/" + p.netloc.lower() + quote(p.path or "/", safe=SAFE_PATH) + ("?" + p.query if p.query else "")


def rewrite_playlist(text, base_url, allowed):
    """Points every link at this proxy, resolved against the playlist's FINAL address (after redirects).

    Relative names must not be left as they are: the browser would resolve them against the address it asked
    for, and a stream host that redirects its playlist to a CDN does not serve the segments there."""
    def fix(ref):
        ref = ref.strip()
        if not ref or ref.lower().startswith(("data:", "javascript:")):
            return ref
        p = urlsplit(urljoin(base_url, ref))
        if p.scheme == "https" and p.netloc.lower() in allowed:
            return _local(p.geturl())
        return ref

    out = []
    for line in text.splitlines():
        if line.startswith("#"):
            line = re.sub(r'URI="([^"]*)"', lambda m: 'URI="%s"' % fix(m.group(1)), line)
        elif line.strip():
            line = fix(line)
        out.append(line)
    return "\n".join(out) + "\n"


def open_upstream(host, tail, allowed, user_agent, allow_private=False, learn=None):
    """Returns (requests.Response, final_url). The caller must close the response.

    The first host must be in `allowed`. After a redirect the new host is accepted if it is https and public,
    and `learn(host)` is called so the proxy will serve it for a while."""
    url = "https://" + host + "/" + tail
    for hop in range(MAX_HOPS + 1):
        p = urlsplit(url)
        h = p.netloc.lower()
        if hop == 0 and (p.scheme != "https" or h not in allowed):
            raise ProxyError(403, "The host %s is not in the current station list." % (h or "?"))
        if hop > 0 and (p.scheme != "https" or not h):
            raise ProxyError(403, "The stream host redirected to %s://%s, which is not allowed (https only)."
                             % (p.scheme, h or "?"))
        check_public(h, allow_private)
        try:
            r = _session.get(url, stream=True, allow_redirects=False, timeout=(6, 20),
                             headers={"User-Agent": user_agent, "Accept-Encoding": "identity", "Accept": "*/*"})
        except requests.exceptions.SSLError:
            raise ProxyError(502, "The stream host failed the certificate check.")
        except requests.exceptions.RequestException as exc:
            raise ProxyError(502, "The stream host did not answer (%s)." % type(exc).__name__)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            url = urljoin(url, r.headers["Location"])
            r.close()
            target = urlsplit(url)
            if learn and target.scheme == "https" and target.netloc:
                check_public(target.netloc.lower(), allow_private)      # only public hosts are ever remembered
                learn(target.netloc.lower())
            continue
        if r.status_code != 200:
            r.close()
            raise ProxyError(502 if r.status_code >= 500 else 404, "The stream host answered HTTP %d." % r.status_code)
        return r, url
    raise ProxyError(502, "Too many redirects.")
