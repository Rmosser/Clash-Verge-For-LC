"""Strict wire primitives and small, durable files. No operator data in error strings."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

VERSION = "net003/v1"
MAX = 1048576
I32 = 2147483647
HEX = r"[0-9a-f]{64}"
SOURCES = ("packages", "compose", "docker", "docker-lzc", "systemd",
           "timers", "listeners", "bridges", "namespaces")


class Rejected(Exception):
    pass


def require(ok, reason="INVALID_SPEC"):
    if not ok:
        raise Rejected(reason)


def fields(data, required, more=""):
    needed = set(required.split())
    require(type(data) is dict and needed <= data.keys() <= needed | set(more.split()))
    return data


def text(value, pattern, limit=96):
    require(type(value) is str and len(value) <= limit and re.fullmatch(pattern, value))
    return value


def ref(value):
    return text(value, r"[a-z][a-z0-9_-]*(?:\.[a-z0-9_-]+)*")


def integer(value, lo=1, hi=I32):
    require(type(value) is int and lo <= value <= hi)
    return value


def array(items, maximum, minimum=0):
    require(type(items) is list and minimum <= len(items) <= maximum)
    return items


def index(items, field):
    result = {}
    for item in items:
        key = ref(item[field])
        require(key not in result)
        result[key] = item
    return result


def utc(seconds=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def epoch(stamp):
    text(stamp, r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
    try:
        return int(dt.datetime.fromisoformat(stamp[:-1] + "+00:00").timestamp())
    except (ValueError, OverflowError):
        raise Rejected("INVALID_SPEC") from None


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def digest(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def decode(raw, limit=MAX):
    def obj(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs))
        return value

    def invalid(_):
        raise Rejected("INVALID_SPEC")

    require(0 < len(raw) <= limit)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=obj,
                           parse_float=invalid, parse_constant=invalid)
        require(type(value) is dict)
        canonical(value)  # reject unpaired surrogates
        return value
    except (ValueError, RecursionError):
        raise Rejected("INVALID_SPEC") from None


def directory(path, private=True):
    path = Path(path).absolute()
    mode = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(mode.st_mode)
            and mode.st_uid == os.geteuid() and not (mode.st_mode & (0o077 if private else 0o022)),
            "AUTH_SCOPE")
    return path


def read(path, limit=MAX, private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        mode = os.fstat(fd)
        require(stat.S_ISREG(mode.st_mode) and mode.st_nlink == 1 and mode.st_size <= limit)
        if private:
            require(mode.st_uid == os.geteuid() and not mode.st_mode & 0o077, "AUTH_SCOPE")
        raw = stream.read(limit + 1)
        require(len(raw) <= limit)
        return raw


def load(path, limit=MAX, private=False):
    return decode(read(path, limit, private), limit)


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, content, mode=0o600, *, create=False):
    parent = directory(path.parent, private=False)
    data = content if type(content) is bytes else canonical(content)
    fd, temp = tempfile.mkstemp(dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
        if create:
            os.link(temp, path, follow_symlinks=False)
            os.unlink(temp)
        else:
            os.replace(temp, path)
        sync_dir(parent)
    finally:
        Path(temp).unlink(missing_ok=True)
