"""Reads the All India Radio live page. Pure text parsing: no JavaScript from the site is ever run.

Two things are combined by station ID:
  * the visible list:  <li class="selectchannel" data-channel="ID"> with .channel-name/.channel-state/.channel-language
  * the script data:   var channels = { 'ID': { name, image, live_url, ... }, ... }
"""
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


class ParseError(Exception):
    """The page was received but does not look like the station page any more."""


_VOID = {"img", "br", "hr", "input", "meta", "link", "source", "area", "base", "col", "embed", "wbr"}
_FIELDS = {"channel-name": "name", "channel-state": "state", "channel-language": "language"}


def _clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


class _ListParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []          # dicts: id, name, state, language, logo
        self.section = ""        # last ".state-name" heading, used when an item has no state of its own
        self._item = None
        self._li_depth = 0
        self._stack = []         # open non-void tags inside the item
        self._cap = None         # (field, stack depth) currently being captured
        self._buf = []
        self._sec_buf = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        starts_item = tag == "li" and "selectchannel" in classes and (a.get("data-channel") or "").strip()
        if starts_item and self._item is not None:      # the previous item was never closed
            self._finish_item()
        if self._item is None:
            if starts_item:
                self._item = {"id": a["data-channel"].strip(), "name": "", "state": "", "language": "",
                              "logo": "", "section": self.section}
                self._li_depth = 1
                self._stack = []
            elif "state-name" in classes and tag not in _VOID:
                self._sec_buf = []
            return
        if tag == "li":
            self._li_depth += 1
        if tag == "img" and not self._item["logo"]:
            self._item["logo"] = (a.get("src") or "").strip()
        if tag in _VOID:
            return
        self._stack.append(tag)
        if self._cap is None:
            for cls in classes:
                field = _FIELDS.get(cls)
                if field and not self._item[field]:
                    self._cap = (field, len(self._stack))
                    self._buf = []
                    break

    def handle_data(self, data):
        if self._cap is not None:
            self._buf.append(data)
        elif self._sec_buf is not None:
            self._sec_buf.append(data)

    def handle_endtag(self, tag):
        if self._item is None:
            if self._sec_buf is not None:
                text = _clean("".join(self._sec_buf)).strip("—–-_ ")
                if text:
                    self.section = text
                self._sec_buf = None
            return
        if tag == "li":
            self._li_depth -= 1
            if self._li_depth <= 0:
                self._finish_item()
            return
        if tag in _VOID or tag not in self._stack:
            return
        while self._stack:
            popped = self._stack.pop()
            if self._cap is not None and len(self._stack) < self._cap[1]:
                self._item[self._cap[0]] = _clean("".join(self._buf))
                self._cap = None
            if popped == tag:
                break

    def flush(self):
        """Call at the end of the input: keeps an item whose closing tag never came."""
        if self._item is not None:
            self._finish_item()

    def _finish_item(self):
        if self._cap is not None:                      # unclosed capture at the end of the item
            self._item[self._cap[0]] = _clean("".join(self._buf))
        self.items.append(self._item)
        self._item = None
        self._cap = None
        self._stack = []


def _match_brace(text, start):
    """Index of the '}' that closes the '{' at text[start]; quotes and escapes are respected."""
    depth = 0
    quote = ""
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"`":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ParseError("the channels script is cut off (no closing brace)")


def _strip_comments(text):
    """Removes // and /* */ comments that are outside quotes (the page keeps old links as comments)."""
    out = []
    i, n, quote = 0, len(text), ""
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"`":
            quote = c
            out.append(c)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j - 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 1
            out.append(" ")
        else:
            out.append(c)
        i += 1
    return "".join(out)


_UNESC = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.S)
_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _unescape(s):
    def sub(m):
        g = m.group(1)
        if g[0] in "ux" and len(g) > 1:
            return chr(int(g[1:], 16))
        return _SIMPLE.get(g, g)
    return _UNESC.sub(sub, s)


_ENTRY = re.compile(r"""['"]?([\w-]+)['"]?\s*:\s*\{""")
_FIELD = re.compile(r"""['"]?([A-Za-z_]\w*)['"]?\s*:\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""", re.S)
_START = re.compile(r"""(?:\b(?:var|let|const)\s+|\bwindow\.|\b)channels\s*=\s*\{""")


def parse_channels_script(html):
    """{id: {name, image, live_url, ...}} read from the 'channels' object, or {} when there is none."""
    m = _START.search(html)
    if not m:
        return {}
    open_idx = m.end() - 1
    # Comments can hold apostrophes that would confuse the brace matcher, so cut them out first.
    js = _strip_comments(html[open_idx:])
    close_idx = _match_brace(js, 0)
    body = js[1:close_idx]
    out = {}
    pos = 0
    while True:
        e = _ENTRY.search(body, pos)
        if not e:
            break
        brace = e.end() - 1
        end = _match_brace(body, brace)
        fields = {}
        for f in _FIELD.finditer(body[brace + 1:end]):
            raw = f.group(2) if f.group(2) is not None else f.group(3)
            fields.setdefault(f.group(1), _unescape(raw))
        out.setdefault(e.group(1), fields)
        pos = end + 1
    return out


def _title(text):
    t = _clean(text)
    if not t:
        return ""
    return " ".join(w.capitalize() if w.isupper() or w.islower() else w for w in t.split(" "))


def _http_url(value, base):
    value = (value or "").strip()
    if not value:
        return ""
    url = urljoin(base, value)
    parts = urlsplit(url)
    return url if parts.scheme in ("http", "https") and parts.netloc else ""


def parse_page(html, base_url=""):
    """Returns a list of stations: dicts with id, name, state, languages, logo, live_url ('' when none)."""
    if not isinstance(html, str) or not html.strip():
        raise ParseError("the page is empty")
    lp = _ListParser()
    try:
        lp.feed(html)
        lp.close()
        lp.flush()
    except Exception as exc:                         # html.parser is lenient; this is a last resort
        raise ParseError("the page markup could not be read: %s" % exc)
    scripts = parse_channels_script(html)
    if not lp.items and not scripts:
        raise ParseError("no station list and no channels script found (page layout changed?)")
    if not lp.items:
        raise ParseError("station list items (li.selectchannel) not found (page layout changed?)")
    if not scripts:
        raise ParseError("channels script with stream links not found (page layout changed?)")
    stations, seen = [], set()
    for it in lp.items:
        sid = it["id"]
        if sid in seen:
            continue
        seen.add(sid)
        js = scripts.get(sid, {})
        name = _clean(it["name"]) or _clean(js.get("name", ""))
        if not name:
            continue
        state = _title(it["state"] or it["section"])
        langs = [x.strip() for x in it["language"].split(",") if x.strip()]
        stations.append({
            "id": sid,
            "name": name[:120],
            "state": state[:60] or "Other",
            "languages": langs[:6],
            "logo": _http_url(it["logo"] or js.get("image", ""), base_url),
            "live_url": _http_url(js.get("live_url", ""), base_url),
        })
    if not stations:
        raise ParseError("no usable stations found")
    if not any(s["live_url"] for s in stations):
        raise ParseError("stations found but none has a stream link (script format changed?)")
    return stations
