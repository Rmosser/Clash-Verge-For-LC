#!/usr/bin/env python3
"""NET-003 host adapter. One bounded pass, no listening process."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from egress_host.common import Rejected, canonical, load, require
from egress_host.inventory import snapshot
from egress_host.journal import Journal, exclusive
from egress_host.registry import Registry

ROOT = Path("/root/.config/lzc-egress")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("action", choices=("discover", "run", "enroll", "relay", "owner", "status", "plan", "mount", "unmount", "probe",
                                           "export-grants", "export-dev-grants", "dev-key", "relay-enable", "relay-revoke"))
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--observe", action="store_true")
    parser.add_argument("--owner")
    parser.add_argument("--maintenance")
    parser.add_argument("--target")
    args = parser.parse_args()
    if args.action == "relay":
        from egress_host.relay import serve
        require(len(sys.argv) == 2 and args.root == ROOT)
        serve(ROOT)
        return
    if args.action == "relay-revoke":
        from egress_host.authority import authorization_lock, revoke
        require(sys.argv[1:] == ["relay-revoke", "--confirm"], "AUTH_SCOPE")
        with authorization_lock(ROOT):
            revoke(ROOT)
        print('{"revoked":true}')
        return
    reg = Registry(args.root)
    require(reg.fixture == bool(args.fixture))
    require(reg.fixture or (args.root == ROOT and os.geteuid() == 0), "AUTH_SCOPE")
    if args.action not in {"discover", "status", "plan"}:
        require(reg.fixture or args.confirm, "AUTH_SCOPE")
    with exclusive(reg.root):
        state = Journal(reg, create=args.action == "enroll")
        try:
            def read_facts():
                if args.fixture:
                    return load(args.fixture, 16 * 1024 * 1024)
                from egress_host.discovery import collect
                return collect(reg)
            if args.action == "discover":
                facts = read_facts()
                value = snapshot(reg, state, facts, int(time.time()), 1)
            elif args.action in ("plan", "mount", "unmount"):
                from egress_host.mounts import change
                require(not reg.fixture and args.target, "AUTH_SCOPE")
                value = change(reg, state, args.target, args.action)
            elif args.action == "probe":
                from egress_host.proof import probe
                require(not reg.fixture and args.target, "AUTH_SCOPE")
                value = probe(reg, args.target, read_facts())
            elif args.action == "enroll":
                if not reg.fixture:
                    from egress_host.provision import provision
                    provision(reg)
                value = {"enrolled": True}
            elif args.action in ("export-grants", "export-dev-grants", "dev-key", "relay-enable"):
                from egress_host.provision import administer
                value = administer(reg, args.action)
            else:
                from egress_host.agent import dispatch
                value = dispatch(reg, state, read_facts, args)
            sys.stdout.buffer.write(canonical(value) + b"\n")
        finally:
            state.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Rejected) else "RESULT_UNKNOWN"
        print(json.dumps({"reason": reason}), file=sys.stderr)
        raise SystemExit(1)
