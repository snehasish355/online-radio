"""The second stream source: the channel list of the Akashvani app (apk_channels.csv, bundled).

Both lists carry the same stations on different CDNs. The app list is tried first; the player switches to the
website's link when it buffers or fails, and back again if that one stalls too. Stations are paired by name and
state; a pair is only made when it is clear (one best match, no tie), so a wrong pairing is rare and a missing
one just means that station has a single source.

Only the app's own CDN hosts are accepted here, and their http:// links are used as https://.
"""
import csv
import re
from pathlib import Path
from urllib.parse import urlsplit

BUNDLED = Path(__file__).with_name("apk_channels.csv")
HOSTS = frozenset({"air.pc.cdn.bitgravity.com", "airhlspush.pc.cdn.bitgravity.com"})
MIN_SCORE = 0.66
_DROP = {"akashvani", "akashwani", "air"}


def _https(link):
    p = urlsplit((link or "").strip())
    if p.scheme not in ("http", "https") or p.netloc.lower() not in HOSTS or not p.path:
        return ""
    return "https://" + p.netloc.lower() + p.path + ("?" + p.query if p.query else "")


def _words(text, drop=()):
    text = re.sub(r"[^a-z0-9]+", " ", (text or "").lower())
    return frozenset(w for w in text.split() if w not in _DROP and w not in drop)


def _state(text):
    return re.sub(r"and|[^a-z]", "", (text or "").lower())


def load_rows(path=BUNDLED):
    """[{title, location, state, link}] with a usable https link. A missing or damaged file gives []."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = []
            for r in csv.DictReader(f):
                link = _https(r.get("link"))
                if link and r.get("title"):
                    rows.append({"title": r["title"], "location": r.get("location", ""),
                                 "state": r.get("state", ""), "link": link})
            return rows
    except (OSError, csv.Error, UnicodeDecodeError):
        return []


def _score(station_words, row):
    best = 0.0
    for words in (_words(row["title"]), _words(row["title"], drop=_words(row["location"]))):
        if words and station_words:
            best = max(best, len(words & station_words) / len(words | station_words))
    return best


def match(stations, rows):
    """{station id: app stream link}. One link per station and one station per link."""
    candidates = []
    for s in stations:
        sw, state = _words(s.get("name", "")), _state(s.get("state", ""))
        scored = []
        for i, r in enumerate(rows):
            rs = _state(r["state"])
            if not (rs and state and (rs in state or state in rs)):
                continue
            sc = _score(sw, r)
            if sc >= MIN_SCORE:
                scored.append((sc, i))
        scored.sort(reverse=True)
        if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            candidates.append((scored[0][0], s["id"], scored[0][1]))
    result, used = {}, set()
    for sc, sid, i in sorted(candidates, key=lambda c: -c[0]):
        if i not in used:
            used.add(i)
            result[sid] = rows[i]["link"]
    return result
