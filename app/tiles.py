"""Station pictures drawn for this app (static/tiles/<name>.webp), used in place of the website's logos.

A tile is matched by station name: lower case, letters and digits only, without "Akashvani". A station with no
tile keeps the website's logo.
"""
import re

def key(name):
    name = (name or "").lower().replace("akashvani", "").replace("akashwani", "").replace("&", "and")
    return re.sub(r"[^a-z0-9]", "", name)


def available(static_dir):
    """The names that have a tile. A missing folder gives none."""
    return frozenset(p.stem for p in (static_dir / "tiles").glob("*.webp"))


def logo_for(name, site_logo, names):
    k = key(name)
    if k not in names:
        return site_logo
    return "/tiles/%s.webp" % k
