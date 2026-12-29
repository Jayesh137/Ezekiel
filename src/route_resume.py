"""Small restart file for complete, finalized SQD queries inside unfinished routes."""

import base64
import hashlib
import json
import zlib
from pathlib import Path

from src.utils import atomic_write_json

DAY = 86400
RETENTION = 7 * DAY
MAX_BYTES = 2 * 1024 * 1024
MAX_RAW = 8 * 1024 * 1024
VERSION = 1


def _id(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class RouteProgress:
    """One trace writer. Only unfinished historical windows survive the job.

    Timestamp lookups and complete scans are keyed by the exact network,
    bounds and selectors. Never persist issuer decisions or live-tip reads.
    """

    def __init__(self, path, now):
        self.path, self.now = Path(path), now

    def begin(self, start, stop):
        if not 0 < start < stop <= self.now - DAY:
            return False
        self.scope = _id([VERSION, start, stop])
        self.entries = {}
        self.reused = 0
        try:
            if self.path.stat().st_size <= MAX_BYTES:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if saved["version"] == VERSION:
                    self.entries = {k: v for k, v in saved["entries"].items()
                                    if isinstance(v, dict) and type(v.get("at")) is int
                                    and 0 <= self.now - v["at"] < RETENTION
                                    and isinstance(v.get("packed"), str)}
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            pass  # Unreadable progress is a cache miss.
        return True

    def get(self, key):
        identity = _id([self.scope, key])
        item = self.entries.get(identity)
        if not item or item.get("scope") != self.scope:
            return None
        try:
            data = base64.b64decode(item["packed"], validate=True)
            d = zlib.decompressobj()
            raw = d.decompress(data, MAX_RAW + 1)
            if (not d.eof or d.unused_data or len(raw) > MAX_RAW
                    or hashlib.sha256(identity.encode() + raw).hexdigest() != item["checksum"]):
                return None
            value = json.loads(raw)
        except (ValueError, KeyError, TypeError, zlib.error):
            return None
        self.reused += 1
        return value

    def put(self, key, value):
        raw = json.dumps(value, separators=(",", ":")).encode()
        if len(raw) > MAX_RAW:
            return
        packed = base64.b64encode(zlib.compress(raw)).decode("ascii")
        if len(packed) > MAX_BYTES // 2:
            return
        identity = _id([self.scope, key])
        self.entries[identity] = {"scope": self.scope, "at": self.now, "packed": packed,
                                  "checksum": hashlib.sha256(identity.encode() + raw).hexdigest()}

    def finish(self, keep):
        saved = {}
        size = 64
        for key, row in sorted(self.entries.items(), key=lambda p: -p[1]["at"]):
            if not keep and row.get("scope") == self.scope:
                continue
            cost = len(json.dumps({key: row}).encode())
            if size + cost <= MAX_BYTES:
                saved[key] = row
                size += cost
        if saved or self.path.exists():
            atomic_write_json(self.path, {"version": VERSION, "entries": saved}, compact=True)
