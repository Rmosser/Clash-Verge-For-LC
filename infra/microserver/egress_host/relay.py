"""One bounded Dev frame to a verified Space web network namespace. Never a shell or proxy."""
import fcntl
import hmac
import os
import signal
import subprocess
import sys
import time

from .common import (HEX, MAX, canonical, decode, directory, fields, integer, load,
                     require, text)
from .wire import OPS, envelope, sign

# The HTTP destination is a literal. Raw paths, headers, URLs and command strings never
# enter the namespace helper. Its own filesystem, credentials and interpreter are HOST's.
_WEB = """
import http.client, sys
conn=http.client.HTTPConnection("127.0.0.1",8000,timeout=6)
conn.request("POST","/internal/egress/v1/"+sys.argv[1],body=sys.stdin.buffer.read(1048577),
             headers={"Content-Type":"application/json","Connection":"close"})
r=conn.getresponse()
if r.status!=200: sys.exit(1)
sys.stdout.buffer.write(r.read(1048577))
"""


def web_exchange(op, encoded):
    require(op in OPS and 0 < len(encoded) <= MAX)
    env = {"PATH": "/usr/bin:/bin:/lzcsys/bin", "LANG": "C"}
    result = subprocess.run([
        "/lzcsys/bin/lzc-docker", "ps", "--no-trunc", "-q",
        "--filter", "label=lzcapp.app-id=cloud.lazycat.subhub",
        "--filter", "label=com.docker.compose.service=web",
        "--filter", "label=com.docker.compose.project=cloudlazycatsubhub"],
        capture_output=True, check=True, timeout=4, env=env)
    cid = text(result.stdout.decode().strip(), HEX)
    data = subprocess.run([
        "/lzcsys/bin/lzc-docker", "inspect", "--format",
        "{{.State.Pid}} {{.State.Running}} {{.HostConfig.NetworkMode}}", cid],
        capture_output=True, check=True, timeout=4, env=env)
    pid, running, net = data.stdout.decode().split()
    require(running == "true" and net == "cloudlazycatsubhub_default", "AUTH_SCOPE")
    pid = integer(int(pid), 2)
    fd = os.open(f"/proc/{pid}/ns/net", os.O_RDONLY)
    try:
        with open(f"/proc/{pid}/cgroup", "rb") as handle:
            require(cid.encode() in handle.read(4096), "AUTH_SCOPE")
        result = subprocess.run([
            "/usr/bin/nsenter", f"--net=/proc/self/fd/{fd}",
            "/usr/bin/python3", "-I", "-B", "-c", _WEB, op],
            input=encoded, env=env, capture_output=True, pass_fds=(fd,), timeout=8, check=True)
        return decode(result.stdout)
    finally:
        os.close(fd)


def forward(frame, config, send=web_exchange):
    """Reject unauthenticated or out-of-scope frames locally; SubHub also enforces nonce and scope."""
    fields(frame, "op body")
    op = frame["op"]
    require(op in OPS and len(canonical(frame["body"])) <= MAX)
    msg = envelope(frame["body"], time.time())
    grant = config["grants"].get(msg["keyRef"])
    require(grant is not None and OPS[op] == grant["scope"] and
            msg["hostRef"] == config["hostRef"] and
            msg["generation"] == integer(config["generation"]), "AUTH_SCOPE")
    registration = grant.get("registrationOnly", False)
    key = text(grant["keyHex"], HEX)
    unsigned = {k: v for k, v in msg.items() if k != "signature"}
    require(hmac.compare_digest(msg["signature"], sign(key, op, unsigned, "request", registration)),
            "AUTH_SCOPE")
    # Forward only to Hub, where the durable replay check is authoritative.
    reply = envelope(send(op, canonical(msg)), time.time())
    require(all(msg[k] == reply[k] for k in ("keyRef", "hostRef", "generation", "nonce"))
            and hmac.compare_digest(reply["signature"], sign(
                key, op, {k: v for k, v in reply.items() if k != "signature"}, "response", registration)),
            "AUTH_SCOPE")
    return reply


def serve(root):
    # Before reading any caller data: deny exec/subsystem, terminal, unexpected sources,
    # concurrent sessions and use after revocation. sshd enforces the outer restrictions.
    signal.alarm(18)
    require("SSH_ORIGINAL_COMMAND" not in os.environ and not sys.stdin.isatty()
            and not sys.stdout.isatty() and "SSH_TTY" not in os.environ, "AUTH_SCOPE")
    root = directory(root)
    fd = os.open(root / "relay.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        frame = decode(sys.stdin.buffer.read(MAX + 65), MAX + 64)
        config = load(root / "relay.json", 65536, private=True)
        peer = os.environ.get("SSH_CONNECTION", "").split()
        require(len(peer) == 4 and peer[0] == config["peer"] and peer[2] == config["address"]
                and peer[3] == "22", "AUTH_SCOPE")
        reply = forward(frame, config)
        sys.stdout.buffer.write(canonical(reply))
        sys.stdout.buffer.flush()
    finally:
        os.close(fd)
