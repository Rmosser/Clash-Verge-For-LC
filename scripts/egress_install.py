"""Pinned administrator bootstrap. Payloads contain code and approved registration, never keys."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile

ROOT = Path("/root/.config/lzc-egress")
LIMIT = 2 * 1024 * 1024
CODE = r"egress(?:-host\.py|_host/[a-z_]+\.py)"
UNITS = {
    "lzc-egress.service": b"""[Unit]
Description=Local application egress inventory and authorized actions
[Service]
Type=oneshot
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 -I -B /root/.config/lzc-egress/bin/egress-host.py run --confirm
TimeoutStartSec=100
NoNewPrivileges=yes
""",
    "lzc-egress.timer": b"""[Unit]
Description=One local application egress pass each minute
[Timer]
OnActiveSec=30
OnUnitInactiveSec=60
AccuracySec=5
[Install]
WantedBy=timers.target
"""
}


def check(value):
    if not value:
        raise ValueError()


def stamped(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    sync(path.parent)


def sync(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def checked(path, is_dir=True):
    info = path.lstat()
    check(info.st_uid == os.geteuid() and not info.st_mode & 0o022
          and path.resolve(strict=True) == path)
    if is_dir:
        check(stat.S_ISDIR(info.st_mode))
    else:
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build(config):
    base = Path(__file__).resolve().parent.parent / "infra" / "microserver"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as out:
        for path in [base / "egress-host.py", *sorted((base / "egress_host").glob("*.py"))]:
            check(path.is_file() and not path.is_symlink())
            out.writestr(str(path.relative_to(base)), path.read_bytes())
        out.writestr("registry.json", checked(config.absolute(), False).read_bytes())
    data = stream.getvalue()
    check(len(data) <= LIMIT)
    sys.stdout.buffer.write(data)


def unpack(raw, folder, host):
    config = None
    table = {}
    folder.mkdir(mode=0o700)
    (folder / "egress_host").mkdir(mode=0o700)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for info in archive.infolist():
            name = info.filename
            check(info.compress_type == zipfile.ZIP_STORED and info.file_size <= LIMIT
                  and name not in table)
            if name == "registry.json":
                check(config is None)
                config = archive.read(info)
                continue
            check(re.fullmatch(CODE, name))
            content = archive.read(info)
            compile(content, name, "exec")
            table[name] = sha(content)
            stamped(folder / name, content)
    check(config and "egress-host.py" in table)
    reg = json.loads(config)
    check(reg["hostRef"] == "host-" + host and reg["fixture"] is False)
    stamped(folder / "digests.json", json.dumps(table, sort_keys=True).encode())
    return config


def verify(folder):
    table = json.loads(checked(folder / "digests.json", False).read_bytes())
    check({p.name for p in checked(folder).iterdir()} == {"digests.json", "egress-host.py", "egress_host"})
    check(set(table) == {"egress-host.py"} | {
        "egress_host/" + p.name for p in checked(folder / "egress_host").iterdir()})
    for name, expected in table.items():
        check(re.fullmatch(CODE, name) and sha(checked(folder / name, False).read_bytes()) == expected)
    return sha((folder / "digests.json").read_bytes())


def install(host, raw, root=ROOT):
    checked(root.parent)
    # Never shadow or adopt an existing installation or an unmanaged path.
    root.mkdir(mode=0o700)
    sync(root.parent)
    config = unpack(raw, root / "bin", host)
    stamped(root / "registry.json", config)
    return verify(root / "bin")


def swap(root, source, backup):
    # Paused timer, exclusive journal lock and a durable phase marker are required.
    check(not os.path.lexists(backup))
    current = verify(root / "bin")
    desired = verify(source)
    marker = root / "code-transition"
    stamped(marker, json.dumps({"from": current, "to": desired,
                                "source": source.name, "backup": backup.name}).encode())
    os.rename(root / "bin", backup)
    try:
        os.rename(source, root / "bin")
    except OSError:
        os.rename(backup, root / "bin")
        raise
    sync(root)
    check(verify(root / "bin") == desired)
    marker.unlink()
    sync(root)
    return desired


def unit_view(command, name):
    keys = ["LoadState", "FragmentPath", "DropInPaths", "ActiveState", "UnitFileState"]
    reply = subprocess.check_output(command + ["show", name, "--all", "-p", ",".join(keys)],
                                    timeout=8, text=True)
    out = dict(line.split("=", 1) for line in reply.splitlines())
    check(set(out) == set(keys))
    return out


def validate_units(command, system, stored=None, linked=False):
    """No shadowed definitions or activation from another unit path or user."""
    paths = subprocess.check_output(command + ["show", "--property=UnitPath", "--value"],
                                    timeout=8, text=True).split()
    check(0 < len(paths) <= 128 and str(system) in paths)
    link = system / "timers.target.wants" / "lzc-egress.timer"
    if linked:
        check(link.is_symlink() and link.resolve(strict=True) == system / link.name
              and link.lstat().st_ino == stored["link"])
    for raw in paths:
        base = Path(raw)
        check(base.is_absolute())
        if not os.path.lexists(base):
            continue
        for name in UNITS:
            if base != system or not stored:
                check(not os.path.lexists(base / name))
            check(not os.path.lexists(base / (name + ".d")))
        for path in base.iterdir():
            if path.name.endswith((".wants", ".requires", ".upholds")):
                for name in UNITS:
                    dependency = path / name
                    if not linked or dependency != link:
                        check(not os.path.lexists(dependency))
            elif path.is_symlink():
                check(Path(os.readlink(path)).name not in UNITS)
    for name, raw in UNITS.items():
        info = unit_view(command, name)
        check(not info["DropInPaths"])
        if stored is None:
            check(info["LoadState"] == "not-found" and not info["FragmentPath"]
                  and info["ActiveState"] == "inactive" and not info["UnitFileState"])
        else:
            path = checked(system / name, False)
            check(path.read_bytes() == raw and path.lstat().st_ino == stored[name])
            check(info["LoadState"] == "loaded" and info["FragmentPath"] == str(path))
            if name == link.name:
                check(info["UnitFileState"] == ("enabled" if linked else "disabled"))
            else:
                check(info["UnitFileState"] == "static")
            if not linked:
                check(info["ActiveState"] in ("inactive", "failed"))


def schedule(on, root, system):
    command = ["/usr/bin/systemctl", "--user"]
    checked(system)
    marker = root / "schedule.json"
    timer = "lzc-egress.timer"
    link = system / "timers.target.wants" / timer
    if on:
        check(not os.path.lexists(marker))
        validate_units(command, system)
        for name, raw in UNITS.items():
            stamped(system / name, raw)
        stored = {n: (system / n).lstat().st_ino for n in UNITS}
        # Before this check there is no enable link and no start request.
        subprocess.run(command + ["daemon-reload"], check=True)
        validate_units(command, system, stored)
        if not os.path.lexists(link.parent):
            link.parent.mkdir(mode=0o755)
            sync(system)
        checked(link.parent)
        link.symlink_to(system / timer)
        sync(link.parent)
        stored["link"] = link.lstat().st_ino
        stamped(marker, json.dumps(stored).encode())
        subprocess.run(command + ["daemon-reload"], check=True)
        validate_units(command, system, stored, True)
        subprocess.run(command + ["start", timer], check=True)
    else:
        stored = json.loads(checked(marker, False).read_bytes())
        checked(link.parent)
        validate_units(command, system, stored, True)
        subprocess.run(command + ["stop", timer], check=True)
        validate_units(command, system, stored, True)
        for name in UNITS:
            check(unit_view(command, name)["ActiveState"] in ("inactive", "failed"))
        # Avoid systemctl disable: it would also remove unrelated aliases.
        link.unlink()
        sync(link.parent)
        for name in UNITS:
            (system / name).unlink()
        sync(system)
        subprocess.run(command + ["daemon-reload"], check=True)
        marker.unlink()
        sync(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "install", "upgrade", "undo-upgrade", "retire",
                                          "schedule-on", "schedule-off", "verify"))
    parser.add_argument("argument")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "build":
        return build(Path(args.argument))
    check(args.confirm and os.geteuid() == 0 and args.argument in ("dev", "space"))
    if args.action == "install":
        raw = sys.stdin.buffer.read(LIMIT + 1)
        check(0 < len(raw) <= LIMIT)
        print(install(args.argument, raw))
        return
    root = checked(ROOT)
    prior = verify(root / "bin")
    sys.path.insert(0, str(root / "bin"))
    from egress_host.journal import Journal, exclusive
    from egress_host.registry import Registry
    reg = Registry(root)
    check(not reg.fixture and reg.host == "host-" + args.argument)
    if args.action == "schedule-off":
        return schedule(False, root, root.parent / "systemd/user")
    with exclusive(root):
        state = Journal(reg)
        try:
            if args.action == "verify":
                print(prior)
                return
            check(not next(state.rows("prepared"), None) and not next(state.rows("intent"), None)
                  and not next(state.rows("fence"), None) and not next(state.rows("blocked"), None))
            if args.action == "schedule-on":
                return schedule(True, root, root.parent / "systemd/user")
            check(not os.path.lexists(root / "schedule.json"))
            state.require_quiescent()
            if args.action == "retire":
                check(not next(state.rows("mount"), None) and not os.path.lexists(root / "relay.json")
                      and not state.db.execute("SELECT 1 FROM queue LIMIT 1").fetchone())
        finally:
            state.close()
        if args.action == "retire":
            recovery = root.with_name("lzc-egress.retired-" + prior[:16])
            check(not os.path.lexists(recovery))
            os.rename(root, recovery)
            sync(root.parent)
            print(prior)
            return
        if args.action == "upgrade":
            raw = sys.stdin.buffer.read(LIMIT + 1)
            check(0 < len(raw) <= LIMIT)
            code = root / "candidate"
            cfg = unpack(raw, code, args.argument)
            check(cfg == (root / "registry.json").read_bytes())
            print(swap(root, code, root / ("rollback-" + prior)))
            return
        backups = list(root.glob("rollback-*"))
        check(len(backups) == 1 and backups[0].name == "rollback-" + verify(backups[0]))
        print(swap(root, backups[0], root / ("retained-" + prior)))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Local host maintenance stopped. Verify the staged files and recovery point.", file=sys.stderr)
        sys.exit(1)
