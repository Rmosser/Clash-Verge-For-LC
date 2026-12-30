"""Private host provisioning only. Never imported from the signed request/response path."""
import base64
import contextlib
import errno
import re
import fcntl
import hashlib
import os
import stat
from pathlib import Path
import subprocess

from .common import HEX, directory, fields, integer, read, ref, require, sync_dir, text, write
from .registry import private_address
from .wire import OPS

FIXED = Path("/root/.config/lzc-egress")
KEYS = Path("/root/.ssh/authorized_keys")
PRIMARY = ".ssh/authorized_keys"
DEFAULT = PRIMARY + " .ssh/authorized_keys2"
COMMAND = ('test -z "${SSH_ORIGINAL_COMMAND+x}" && test -z "${SSH_TTY+x}" && '
           'exec /usr/bin/env -i PATH=/usr/bin:/bin:/lzcsys/bin SSH_CONNECTION="$SSH_CONNECTION" '
           '/usr/bin/python3 -I -B /root/.config/lzc-egress/bin/egress-host.py relay')


def host_address(value):
    ip = private_address(value)
    require(not ip.is_loopback)
    return str(ip)


def public_key(value):
    key = text(value, r"AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}")
    decoded = base64.b64decode(key, validate=True)
    require(len(decoded) == 51 and decoded[:19] == b"\0\0\0\x0bssh-ed25519\0\0\0\x20")
    return key


def dedicated_key(root, address, pin, fingerprint):
    """Generate only on Dev. Only the public half goes to the Space operator."""
    root = directory(root)
    pin = public_key(pin)
    expected = "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(pin)).digest()).decode().rstrip("=")
    require(fingerprint == expected, "IDENTITY_MISMATCH")
    known = f"{host_address(address)} ssh-ed25519 {pin}\n".encode()
    key = root / "dev_key"
    require(not any(os.path.lexists(p) for p in (key, root / "dev_key.pub", root / "space_pin")))
    write(root / "space_pin", known, create=True)
    subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-C", "net003-relay",
                    "-N", "", "-f", str(key)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=10, check=True)
    sync_dir(root)
    return public_key(read(root / "dev_key.pub", 256).decode().split()[1])


def restricted(peer, key):
    command = COMMAND.replace('"', '\\"')
    return (f'restrict,from="{host_address(peer)}",command="{command}" '
            f'ssh-ed25519 {public_key(key)} net003-dev-relay\n').encode()


def effective(raw):
    settings = {}
    for line in raw.splitlines():
        name, _, value = line.partition(" ")
        settings.setdefault(name, []).append(value)
    require(settings.get("permituserenvironment") == ["no"] and
            settings.get("forcecommand") == ["none"] and
            settings.get("authorizedkeyscommand") == ["none"] and
            settings.get("authorizedkeysfile") in ([PRIMARY], [DEFAULT]) and
            set(" ".join(settings.get("acceptenv", [])).split()) <= {"LANG", "LC_*", "COLORTERM", "NO_COLOR"},
            "AUTH_SCOPE")

    return settings["authorizedkeysfile"][0]


def key_layout(paths):
    """The default second lookup must introduce no additional key source."""
    require(paths in (PRIMARY, DEFAULT), "AUTH_SCOPE")
    ssh = KEYS.parent
    parents = (ssh.parent, ssh) if paths == DEFAULT else (ssh,)

    def identities():
        result = []
        for folder in parents:
            info = directory(folder).lstat()
            require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700,
                    "AUTH_SCOPE")
            result.append((info.st_dev, info.st_ino))
        return result

    before = identities()
    if paths == DEFAULT:
        try:
            (ssh / "authorized_keys2").lstat()
        except OSError as exc:
            require(exc.errno == errno.ENOENT, "AUTH_SCOPE")
        else:
            require(False, "AUTH_SCOPE")
    require(before == identities(), "EXTERNAL_DRIFT")
    return paths, before


def network_check(config):
    fields(config, "peer address hostRef generation grants")
    peer, address = host_address(config["peer"]), host_address(config["address"])
    require(peer != address and config["hostRef"] == "host-dev")
    integer(config["generation"])
    tokens = set()
    for key, grant in config["grants"].items():
        ref(key)
        fields(grant, "scope keyHex", "registrationOnly" if grant["scope"] == "owner" else "")
        require(type(grant.get("registrationOnly", False)) is bool)
        require(grant["scope"] in set(OPS.values()))
        raw = text(grant["keyHex"], HEX)
        require(raw not in tokens)
        tokens.add(raw)
    require(tokens)
    args = f"user=root,addr={peer},host={peer},laddr={address},lport=22"
    raw = subprocess.check_output(["/usr/sbin/sshd", "-T", "-C", args],
                                  timeout=5, text=True, stderr=subprocess.DEVNULL)
    return key_layout(effective(raw))


def _change(root, path, line, adding, *, recheck=None):
    """Retain later admin edits. Refuse ambiguous duplicate keys and file replacement."""
    directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        require((info.st_mode & 0o777) == 0o600 and info.st_uid == 0 if path == KEYS
                else info.st_uid == os.geteuid())
        old = read(path, 262144, private=True)
        require(not old or old.endswith(b"\n"))
        public = line.split()[-2]
        if adding:
            require(public not in old and b"net003-dev-relay" not in old, "EXTERNAL_DRIFT")
            new = old + line
            write(root / "relay-entry", line, create=True)
        else:
            require(old.count(public) == 1 and old.splitlines(keepends=True).count(line) == 1,
                    "EXTERNAL_DRIFT")
            new = old.replace(line, b"")
        # A private snapshot is never blindly restored over a later operator edit.
        backup = root / ("keys.before-enable" if adding else "keys.before-revoke")
        if backup.exists():
            require(read(backup, 262144, private=True) == old)
        else:
            write(backup, old, create=True)
        if adding and path == KEYS:
            require(recheck is not None, "AUTH_SCOPE")
        if recheck:
            recheck()
        require(os.path.samestat(info, path.lstat()) and read(path, 262144, private=True) == old,
                "EXTERNAL_DRIFT")
        write(path, new)
        if recheck:
            recheck()
        require(read(path, 262144, private=True) == new, "RECOVERY_REQUIRED")


@contextlib.contextmanager
def authorization_lock(root):
    require(root == FIXED and os.geteuid() == 0)
    directory(root)
    fd = os.open(root / "relay-admin.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def enable(root, key, config, scopes):
    require(root == FIXED and os.geteuid() == 0)
    initial = network_check(config)

    def recheck():
        require(network_check(config) == initial, "EXTERNAL_DRIFT")

    line = restricted(config["peer"], key)
    with authorization_lock(root):
        require(not os.path.lexists(root / "relay.json"))
        recheck()
        write(root / "dev-scopes.json", scopes, create=True)
        _change(root, KEYS, line, True, recheck=recheck)
        # Never publish the grant if the effective policy or parent identity changed.
        write(root / "relay.json", config, create=True)


def revoke(root):
    require(root == FIXED and os.geteuid() == 0)
    directory(root)
    line = read(root / "relay-entry", 4096, private=True)
    # Only the exact restricted entry generated here may be revoked. The
    # emergency path must not trust the registry or need a usable SQLite DB.
    match = re.match(rb'restrict,from="([0-9.]+)",command=', line)
    require(match and line == restricted(match.group(1).decode(), line.split()[-2].decode()),
            "AUTH_SCOPE")
    config = root / "relay.json"
    if config.exists():
        config.unlink()
        sync_dir(root)
    # Any already authenticated connection must finish its bounded pass or re-read
    # the missing grant. No arbitrary processes are signalled and no sshd restart.
    fd = os.open(root / "relay.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _change(root, KEYS, line, False)
    finally:
        os.close(fd)
