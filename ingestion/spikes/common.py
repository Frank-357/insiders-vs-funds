"""Shared helpers for spikes: .env loading and a polite SEC HTTP session."""
import os
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]  # repo root (ingestion/spikes/common.py)


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v:
                    os.environ.setdefault(k.strip(), v)


load_env()
# Downloads are large (~500 MB): set DATA_DIR in .env to a folder outside any
# cloud-synced directory. Default data/ is git-ignored.
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


class SecSession:
    """requests wrapper: SEC User-Agent, <=8 req/s, retry on 429/5xx."""

    def __init__(self, max_per_sec=8):
        ua = os.environ.get("SEC_USER_AGENT")
        if not ua:
            raise RuntimeError("Set SEC_USER_AGENT in .env (name + email)")
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self.min_gap = 1.0 / max_per_sec
        self.last = 0.0
        self.lock = threading.Lock()

    def get(self, url, **kw):
        for attempt in range(5):
            with self.lock:
                wait = self.last + self.min_gap - time.time()
                if wait > 0:
                    time.sleep(wait)
                self.last = time.time()
            try:
                r = self.s.get(url, timeout=60, **kw)
            except requests.RequestException:
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 ** attempt * 2)
                continue
            r.raise_for_status()
            return r
        raise RuntimeError(f"giving up on {url}")
