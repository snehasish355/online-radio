"""My Stations: your own streams, kept in the data folder so every device sees the same list.

Nothing here ever fetches a URL. They are only handed to the browser, which plays them directly.
The Akashvani refresh never touches this file.
"""
import json
import os
import re
import threading
import time
import uuid
from urllib.parse import urlsplit

MAX_STATIONS = 500
FORMAT = "online-radio-my-stations"
# Starting stations, added once on the first run. Stream and logo addresses are the ones on each station's Zeno.FM page.
_Z = "https://proxy.zeno.fm/content/stations/"
SEED = [
    ("Ankora", "https://stream.zeno.fm/v9uh30b1cbruv",
     _Z + "agxzfnplbm8tc3RhdHNyMgsSCkF1dGhDbGllbnQYgICgy7iNqQkMCxIOU3RhdGlvblByb2ZpbGUYgICgy_rwgwgMogEEemVubw/image/?u=1715699520000"),
    ("Arijit Hits", "https://stream.zeno.fm/rfpf8qec94zuv",
     _Z + "agxzfnplbm8tc3RhdHNyMgsSCkF1dGhDbGllbnQYgICgsq7HrQsMCxIOU3RhdGlvblByb2ZpbGUYgICQ3Yv2mQoMogEEemVubw/image/?u=1661384171000"),
    ("Radio BollyFM", "https://stream.zeno.fm/49csmhebs2zuv",
     _Z + "agxzfnplbm8tc3RhdHNyMgsSCkF1dGhDbGllbnQYgICQhYqGrQkMCxIOU3RhdGlvblByb2ZpbGUYgICQ-ebG0AsMogEEemVubw/image/?u=1730269164000"),
    ("New Hits Of Bollywood", "https://stream.zeno.fm/kr08sxc2tfeuv",
     _Z + "agxzfnplbm8tc3RhdHNyMgsSCkF1dGhDbGllbnQYgIDA9NX-3QgMCxIOU3RhdGlvblByb2ZpbGUYgICAgIC5hAoMogEEemVubw/image/?u=1767956385000"),
    ("Red FM", "https://stream.zeno.fm/9phrkb1e3v8uv",
     _Z + "agxzfnplbm8tc3RhdHNyMgsSCkF1dGhDbGllbnQYgICw5vOBogsMCxIOU3RhdGlvblByb2ZpbGUYgICw1sClywgMogEEemVubw/image/?u=1660225740000"),
]


class ValidationError(ValueError):
    pass


def clean_url(value, what="Stream URL", required=True):
    value = (value or "").strip() if isinstance(value, str) else ""
    if not value:
        if required:
            raise ValidationError("%s is required." % what)
        return ""
    if len(value) > 2000 or re.search(r"[\s\x00-\x1f]", value):
        raise ValidationError("%s is not a valid address." % what)
    p = urlsplit(value)
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        raise ValidationError("%s must start with http:// or https://" % what)
    return value


def clean_name(value):
    value = re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""
    if not value:
        raise ValidationError("Name is required.")
    if len(value) > 80:
        raise ValidationError("Name is longer than 80 characters.")
    return value


def _new_id():
    return "my-" + uuid.uuid4().hex[:10]


class MyStations:
    def __init__(self, data_dir):
        self._file = data_dir / "my_stations.json"
        self._lock = threading.Lock()
        self._items = []
        self._seen = None                        # modification stamp of the file as we last read or wrote it
        if self._file.exists():
            self._load()
            self._seen = self._stamp()
        else:                                    # first run only: a deleted seed never comes back
            self._items = [self._record(n, u, logo) for n, u, logo in SEED]
            self._save()

    def _record(self, name, url, logo):
        return {"id": _new_id(), "name": clean_name(name), "url": clean_url(url),
                "logo": clean_url(logo, "Logo URL", required=False), "created": int(time.time())}

    def _load(self):
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            self._items = [i for i in data.get("stations", []) if i.get("id") and i.get("name") and i.get("url")]
        except (ValueError, OSError, AttributeError):
            # Damaged file: keep a copy, do not overwrite it silently.
            try:
                os.replace(self._file, self._file.with_suffix(".damaged"))
            except OSError:
                pass
            self._items = []

    def _stamp(self):
        try:
            st = self._file.stat()
            return (st.st_mtime_ns, st.st_size)       # size too: some file systems have coarse timestamps
        except OSError:
            return None

    def _sync(self):
        """Re-reads the file if something else changed it (a second copy of the app, a restored backup, a manual
        edit). Without this, the next save from stale memory would overwrite that change."""
        stamp = self._stamp()
        if stamp is not None and stamp != self._seen:
            self._load()
            self._seen = self._stamp()

    def _save(self):
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"format": FORMAT, "version": 1, "stations": self._items},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self._file)
        self._seen = self._stamp()

    def list(self):
        with self._lock:
            self._sync()
            return [dict(i, kind="custom", stream=True, languages=[], state="My Stations") for i in self._items]

    def add(self, body):
        with self._lock:
            self._sync()
            if len(self._items) >= MAX_STATIONS:
                raise ValidationError("You can keep at most %d stations." % MAX_STATIONS)
            rec = self._record(body.get("name"), body.get("url"), body.get("logo"))
            self._items.append(rec)
            self._save()
            return rec

    def update(self, sid, body):
        with self._lock:
            self._sync()
            for i, item in enumerate(self._items):
                if item["id"] == sid:
                    new = dict(item, name=clean_name(body.get("name")), url=clean_url(body.get("url")),
                               logo=clean_url(body.get("logo"), "Logo URL", required=False))
                    self._items[i] = new
                    self._save()
                    return new
        return None

    def delete(self, sid):
        with self._lock:
            self._sync()
            kept = [i for i in self._items if i["id"] != sid]
            if len(kept) == len(self._items):
                return False
            self._items = kept
            self._save()
            return True

    def export(self):
        with self._lock:
            self._sync()
            return {"format": FORMAT, "version": 1, "exported": int(time.time()),
                    "stations": [{"name": i["name"], "url": i["url"], "logo": i.get("logo", "")} for i in self._items]}

    def import_(self, data, mode="merge"):
        """merge: add stations whose URL is new. replace: the file's list becomes the list."""
        rows = data.get("stations") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValidationError("This is not a My Stations backup file.")
        if mode not in ("merge", "replace"):
            raise ValidationError("Unknown import mode.")
        good, skipped = [], 0
        for row in rows:
            try:
                good.append(self._record(row.get("name"), row.get("url"), row.get("logo")))
            except (ValidationError, AttributeError):
                skipped += 1
        if not good and rows:
            raise ValidationError("None of the %d entries in the file was valid." % len(rows))
        with self._lock:
            self._sync()
            base = [] if mode == "replace" else list(self._items)
            have = {i["url"] for i in base}
            added = 0
            for rec in good:
                if rec["url"] in have:
                    skipped += 1
                    continue
                if len(base) >= MAX_STATIONS:
                    skipped += 1
                    continue
                have.add(rec["url"])
                base.append(rec)
                added += 1
            self._items = base
            self._save()
            return {"added": added, "skipped": skipped, "total": len(base)}
