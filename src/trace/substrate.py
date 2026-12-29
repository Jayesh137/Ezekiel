"""In-process membership hints for incremental trace reads."""
from array import array
from bisect import bisect_left
from pathlib import Path
from zlib import error as ZlibError

from src.chain.collect import decode_records


def _key(address: str) -> int:
    # This index is built and used in one process. Never persist a Python hash.
    return hash(address.lower()) & 0xFFFFFFFF


def _version(path: Path):
    st = path.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _present(keys, wanted):
    for key in wanted:
        i = bisect_left(keys, key)
        if i < len(keys) and keys[i] == key:
            return True
    return False


class AddressFiles:
    """A negative lookup skips a file. Positive hits still check full addresses.

    The first trace read sees every shard. Keep only four bytes per distinct
    address per file so later reads for fresh wallets can skip unrelated days.
    Re-enumeration and file versions let a sweep add and rewrite shards.
    """

    def __init__(self):
        self._files = {}
        self._unreadable = set()
        self._read = self._skipped = 0
        self._wanted = None
        self._keys = ()

    def __call__(self, path, wanted):
        if wanted is not self._wanted:
            self._wanted = wanted
            self._keys = tuple(map(_key, wanted))
        try:
            version = _version(path)
            previous, keys = self._files.get(path, (None, ()))
            if version == previous and not _present(keys, self._keys):
                self._skipped += 1
                return ()
            self._read += 1
            records = decode_records(path)
            if not isinstance(records, list):
                raise ValueError("expected an array of records")
            if version != previous:
                hashes = {_key(addr) for rec in records if isinstance(rec, dict)
                          for addr in (rec.get("src"), rec.get("dst")) if isinstance(addr, str)}
                keys = array("I", sorted(hashes))
            if _version(path) != version:
                raise OSError("shard changed during read")
            self._files[path] = (version, keys)
            self._unreadable.discard(path)
            return records
        except (EOFError, OSError, ValueError, ZlibError):
            self._files.pop(path, None)
            self._unreadable.add(path)
            return ()

    def report(self):
        return {"read": self._read, "skipped": self._skipped,
                "index_bytes": sum(len(k) * k.itemsize for _, k in self._files.values()),
                "unreadable": sorted(f"{p.parent.name}/{p.name}" for p in self._unreadable)}
