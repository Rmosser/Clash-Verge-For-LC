"""One local journal per registration. Never recover by guessing from application files."""
import contextlib
import fcntl
import os
import sqlite3
import time

from .registry import stamp
from .common import (canonical, decode, digest, epoch, integer, require, sync_dir, write)


@contextlib.contextmanager
def exclusive(root):
    fd = os.open(root / "agent.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("busy") from None
        yield
    finally:
        os.close(fd)


class Journal:
    def __init__(self, reg, create=False):
        self.reg = reg
        db = reg.root / "journal.db"
        if create:
            fd = os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        require(not db.is_symlink() and db.is_file() and db.stat().st_nlink == 1
                and db.stat().st_uid == os.geteuid() and not db.stat().st_mode & 0o077,
                "RECOVERY_REQUIRED")
        self.db = sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=1)
        self.db.execute("PRAGMA trusted_schema=OFF")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA temp_store=MEMORY")
        if create:
            self.initialize()
        require(self.get("identity", "registration") == {"digest": reg.fingerprint},
                "RECOVERY_REQUIRED")

    def close(self):
        self.db.close()

    def initialize(self):
        self.db.executescript("""
            CREATE TABLE entries(
                kind TEXT NOT NULL, k TEXT NOT NULL, value BLOB NOT NULL,
                updated INTEGER NOT NULL, PRIMARY KEY(kind,k));
            CREATE TABLE counters(id TEXT PRIMARY KEY, seq INTEGER NOT NULL);
            CREATE TABLE queue(
                id INTEGER PRIMARY KEY, op TEXT NOT NULL, payload BLOB NOT NULL,
                created INTEGER NOT NULL);
        """)
        for name in ("exports", "spools"):
            (self.reg.root / name).mkdir(mode=0o700)
        with self.db:
            for install, mapping in self.reg.mappings.items():
                if not mapping["purposes"]:
                    continue
                out = self.reg.root / "exports" / install
                out.mkdir()
                out.chmod(0o755)
                for directory_name in ("bindings", "spool"):
                    (out / directory_name).mkdir()
                    (out / directory_name).chmod(0o755)
                (self.reg.root / "spools" / install).mkdir(mode=0o700)
                write(out / "installation.json", mapping, 0o444, create=True)
            for key, (_, slot) in self.reg.slots.items():
                binding = self.reg.binding(key, slot["profileRef"], 1)
                if slot["file"]:
                    path = self.reg.location(key)
                    path.parent.mkdir(exist_ok=True)
                    path.parent.chmod(0o755)
                    write(path, binding, 0o444, create=True)
                self.record(key, binding, slot["managed"])
            for parent in ("exports", "spools"):
                sync_dir(self.reg.root / parent)
            sync_dir(self.reg.root)
            self.put("identity", "registration", {"digest": self.reg.fingerprint})

    def put(self, kind, key, value):
        self.db.execute("INSERT OR REPLACE INTO entries VALUES(?,?,?,?)",
                        (kind, key, canonical(value), int(time.time())))

    def get(self, kind, key):
        row = self.db.execute("SELECT value FROM entries WHERE kind=? AND k=?", (kind, key)).fetchone()
        return None if row is None else decode(row[0])

    def rows(self, kind):
        return ((key, decode(blob)) for key, blob in self.db.execute(
            "SELECT k,value FROM entries WHERE kind=? ORDER BY k", (kind,)))

    def record(self, key, binding, managed):
        name = "/".join(key)
        value = {"binding": binding, "managed": managed, "stamp": stamp(self.reg, key)}
        self.put("current", name, value)
        self.put("history", name + "/" + str(binding["bindingRevision"]), value)

    def current(self, key):
        result = self.get("current", "/".join(key))
        require(result is not None, "RECOVERY_REQUIRED")
        return result

    def count(self, boot, op):
        name = boot + "/" + op
        self.db.execute("INSERT INTO counters VALUES(?,1) ON CONFLICT(id) DO UPDATE SET seq=seq+1",
                        (name,))
        return integer(self.db.execute("SELECT seq FROM counters WHERE id=?", (name,)).fetchone()[0])

    def pending(self, op):
        return self.db.execute("SELECT COUNT(*) FROM queue WHERE op=?", (op,)).fetchone()[0]

    def enqueue(self, op, payload):
        # Evidence is bounded. Callers keep a durable gap on overflow; control results never evict.
        self.db.execute("INSERT INTO queue(op,payload,created) VALUES(?,?,?)",
                        (op, canonical(payload), int(time.time())))

    def first(self, op):
        row = self.db.execute("SELECT id,payload FROM queue WHERE op=? ORDER BY id LIMIT 1",
                              (op,)).fetchone()
        return (row[0], decode(row[1])) if row else None

    def ack(self, item_id):
        with self.db:
            self.db.execute("DELETE FROM queue WHERE id=?", (item_id,))

    def require_quiescent(self):
        require(not self.db.execute(
            "SELECT 1 FROM queue WHERE op='receipt' OR op LIKE 'attest/%' LIMIT 1").fetchone())
        for kind in ("intent", "prepared", "fence", "blocked", "unresolved"):
            require(not next(self.rows(kind), None), "RECOVERY_REQUIRED")
        require(all(tx["after"]["validUntil"] is None for _, tx in self.rows("active")),
                "RECOVERY_REQUIRED")

    def discard_stale_evidence(self, now):
        # Expiry is by event, not batch creation. Never re-use a possibly accepted
        # sequence for different bytes. Keep a bounded audit digest, flag a gap,
        # and leave all control streams and acknowledgments untouched.
        with self.db:
            for row, raw in self.db.execute("SELECT id,payload FROM queue WHERE op='evidence' ORDER BY id").fetchall():
                batch = decode(raw)
                if all(epoch(item["observedAt"]) >= now - 7 * 86400 for item in batch["events"]):
                    continue
                self.put("retired-evidence", str(row), {
                    "at": now, "digest": digest(batch), "seq": batch["seq"],
                    "bootRef": batch["bootRef"], "count": len(batch["events"])})
                self.put("flag", "overflow", {"at": now})
                self.db.execute("DELETE FROM queue WHERE op='evidence' AND id=?", (row,))

    def prune(self, now):
        with self.db:
            self.db.execute("DELETE FROM entries WHERE kind IN ('event','job','history','snapshot','retired-evidence') "
                            "AND updated<?", (now - 7 * 86400,))
            # Do not prune current bindings, pending recoveries, leases or unacknowledged receipts.
            self.db.execute("DELETE FROM entries WHERE kind='terminal' AND updated<?",
                            (now - 90 * 86400,))
