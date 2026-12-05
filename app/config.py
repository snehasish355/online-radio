"""Settings. Everything comes from environment variables, so nothing needs editing in code."""
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_SOURCE_URL = "https://akashvani.gov.in/radio/live.php"


def _int(name, default, lo, hi):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        value = default
    return max(lo, min(hi, value))


@dataclass
class Config:
    source_url: str = DEFAULT_SOURCE_URL     # RADIO_SOURCE_URL: the page the station list is read from
    data_dir: Path = Path("data")            # RADIO_DATA: cached list and My Stations live here
    host: str = "0.0.0.0"                    # RADIO_HOST
    port: int = 8000                         # RADIO_PORT
    refresh_hours: int = 6                   # RADIO_REFRESH_HOURS
    min_ratio_percent: int = 70              # RADIO_MIN_RATIO: smaller new lists are rejected
    manual_gap_s: int = 30                   # least seconds between two manual refreshes
    auto_gap_s: int = 600                    # least seconds between two "station failed" refreshes
    tls_cert: str = ""                       # TLS_CERT / TLS_KEY: file names inside the data folder
    tls_key: str = ""
    static_dir: Path = Path(__file__).resolve().parent.parent / "static"
    allow_private_upstream: bool = False     # tests only: lets the proxy reach 127.0.0.1
    user_agent: str = "online-radio/1.0 (self-hosted, home use)"
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls):
        env = os.environ.get
        cfg = cls(
            source_url=env("RADIO_SOURCE_URL", DEFAULT_SOURCE_URL).strip() or DEFAULT_SOURCE_URL,
            data_dir=Path(env("RADIO_DATA", "data")),
            host=env("RADIO_HOST", "0.0.0.0"),
            port=_int("RADIO_PORT", 8000, 1, 65535),
            refresh_hours=_int("RADIO_REFRESH_HOURS", 6, 1, 168),
            min_ratio_percent=_int("RADIO_MIN_RATIO", 70, 1, 100),
            tls_cert=env("TLS_CERT", "").strip(),
            tls_key=env("TLS_KEY", "").strip(),
        )
        if not cfg.source_url.lower().startswith(("http://", "https://")):
            raise SystemExit("RADIO_SOURCE_URL must start with http:// or https://")
        return cfg
