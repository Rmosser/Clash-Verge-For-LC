"""Optional operator drill. Isolated single-use loopback sshd and synthetic signature material."""
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra" / "microserver"))
from egress_host import authority
from egress_host.common import canonical, directory, require, text, write
from egress_host.wire import sign, utc

# The test volume can have a group-writable mount root. An inherited one-connection
# socket pair lets sshd validate a temporary private keys file without exposing
# a network listener or changing permissions on that volume. No production sshd
# settings are read or changed. The client and server run as this user.
PROXY = """
import os, socket, sys, threading, subprocess
with socket.socket() as listener:
    listener.bind(('127.0.0.1',0))
    listener.listen(1)
    client=socket.create_connection(listener.getsockname(),timeout=3)
    server,peer=listener.accept()
    if peer!=client.getsockname():
        sys.exit(1)
client.settimeout(None)
with open(ERROR_FILE, 'ab') as error:
    child=subprocess.Popen([SSHD,'-e','-i','-f',CONFIG],stdin=server,stdout=server,stderr=error)
server.close()
def pump():
    try:
        while data:=os.read(0,65536):
            client.sendall(data)
        client.shutdown(socket.SHUT_WR)
    except OSError:
        pass
threading.Thread(target=pump,daemon=True).start()
try:
    while data:=client.recv(65536):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
finally:
    client.close()
    child.wait(timeout=9)
"""

HELPER = """
import sys,os,signal,time,fcntl
from pathlib import Path
sys.path.insert(0, SYS_PATH)
from egress_host.common import canonical,decode,load,require,MAX,write
from egress_host.relay import forward
from egress_host.wire import sign
root = Path(ROOT_PATH)
signal.alarm(6)
fd=(root/'lock').open('a')
fcntl.flock(fd,fcntl.LOCK_NB | fcntl.LOCK_EX)
assert os.environ['SSH_CONNECTION'].split()[0]=='127.0.0.1' and not sys.stdin.isatty()
assert not {'SSH_AUTH_SOCK','LC_DUMMY','COLORTERM','SSH_TTY','DISPLAY','SSH_ORIGINAL_COMMAND'} & os.environ.keys()
def exchange(op,data):
    payload=decode(data)
    payload.pop('signature')
    write(root / payload['nonce'], b'1', create=True)
    payload.update(payload={'accepted':True})
    return dict(payload, signature=sign(cfg['grants']['observer']['keyHex'],op,payload,'response'))
try:
    body=decode(sys.stdin.buffer.read(MAX+65),MAX+64)
    cfg=load(root/'relay.json',private=True)
    reply=forward(body,cfg,exchange)
    sys.stdout.buffer.write(canonical(reply))
except Exception:
    sys.exit(9)
"""


def drill(root, dual):
    user = text(getpass.getuser(), r"[A-Za-z_][A-Za-z0-9_-]*")
    sshd = shutil.which("sshd")
    require(sshd and os.geteuid() != 0)
    text(str(root), r"[a-zA-Z0-9_./-]+", 2048)
    for key in ("server", "client", "other"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(root / key)],
                       check=True, timeout=10)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    public = (root / "client.pub").read_text().split()[1]
    helper = root / "helper.py"
    write(helper, HELPER.replace("SYS_PATH", repr(sys.path[0])).replace("ROOT_PATH", repr(str(root))).encode())
    ssh = root / ".ssh"
    ssh.mkdir(mode=0o700)
    keys = ssh / "authorized_keys"
    paths = f"{keys} {ssh}/authorized_keys2" if dual else str(keys)
    write(keys, b"# prior operator line\n")
    local = authority.COMMAND.replace(
        "/usr/bin/python3 -I -B /root/.config/lzc-egress/bin/egress-host.py relay",
        str(Path(sys.executable).resolve()) + " -I -B " + str(helper))
    with patch.object(authority, "COMMAND", local), patch.object(authority, "host_address", str):
        line = authority.restricted("127.0.0.1", public)
    authority._change(root, keys, line, True)
    known = root / "known"
    write(known, (f"[127.0.0.1]:{port} " + (root / "server.pub").read_text()).encode())
    key = secrets.token_hex(32)
    write(root / "relay.json", dict(hostRef="host-dev", generation=1,
          grants={"observer": dict(scope="observer", keyHex=key)}))
    conf = root / "sshd_config"
    write(conf, f"""Port {port}
ListenAddress 127.0.0.1
AddressFamily inet
HostKey {root}/server
PidFile {root}/pid
AuthorizedKeysFile {paths}
AuthenticationMethods publickey
AllowUsers {user}
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PermitUserEnvironment no
PermitUserRC no
AcceptEnv LC_* COLORTERM
StrictModes no
LogLevel ERROR
LoginGraceTime 8
""".encode())
    if dual:
        # Query defaults without serving them. The actual drill must never look
        # up keys in the operator's home. Both paths below point to the fixture.
        default = root / "defaults"
        write(default, conf.read_text().replace(f"AuthorizedKeysFile {paths}\n", "").encode())
        out = subprocess.check_output([sshd, "-T", "-f", str(default)], text=True, timeout=5)
        with patch.object(authority, "KEYS", keys):
            policy = authority.effective(out)
            require(policy == authority.DEFAULT)
            authority.key_layout(policy)
    effective = subprocess.check_output([sshd, "-T", "-f", str(conf)], text=True, timeout=5)
    require(f"authorizedkeysfile {paths}" in effective.splitlines())
    require(f"listenaddress 127.0.0.1:{port}" in effective and "permitrootlogin no" in effective
            and "authenticationmethods publickey" in effective)
    proxy = root / "pair.py"
    write(proxy, PROXY.replace("SSHD",repr(sshd)).replace("CONFIG",repr(str(conf)))
          .replace("ERROR_FILE",repr(str(root/"error.log"))).encode())
    args = ["ssh", "-oProxyCommand=" + sys.executable + " -I -B " + str(proxy), "-F", "/dev/null", "-p", str(port), "-oStrictHostKeyChecking=yes",
            "-oGlobalKnownHostsFile=/dev/null", "-oUserKnownHostsFile=" + str(known),
            "-oConnectTimeout=3", "-oControlPath=none", "-oIdentitiesOnly=yes",
            "-oIdentityAgent=none", "-oBatchMode=yes", "-i", str(root / "client")]

    def frame():
        body = dict(apiVersion="net003/v1", hostRef="host-dev", generation=1, keyRef="observer",
                    nonce=secrets.token_hex(16), payload={}, issuedAt=utc())
        body["signature"] = sign(key, "heartbeat", body, "request")
        return canonical(dict(op="heartbeat", body=body))

    def request(data, *flags, remote=()):
        return subprocess.run([*args, *flags, user + "@127.0.0.1", *remote],
                              input=data, capture_output=True, timeout=10)

    payload = frame()
    ok = request(payload, "-T", "-oSetEnv=LC_DUMMY=test COLORTERM=test")
    if ok.returncode:
        print("Signed identity denied:", ok.stderr.decode()[:900])
    require(ok.returncode == 0 and json.loads(ok.stdout)["payload"] == {"accepted": True})
    require(request(payload).returncode != 0)  # replay
    require(request(b"{}").returncode != 0)
    require(request(frame(), remote=("true",)).returncode != 0)
    require(request(frame(), "-tt").returncode != 0)
    denied = request(b"", "-W", f"127.0.0.1:{port}")
    require(denied.returncode != 0 and b"administratively prohibited" in denied.stderr)
    require(request(frame(), "-oExitOnForwardFailure=yes", "-R",
                    f"127.0.0.1:0:127.0.0.1:{port}").returncode != 0)
    write(known, (f"[127.0.0.1]:{port} " + (root / "other.pub").read_text()).encode())
    require(request(frame()).returncode != 0)
    write(known, (f"[127.0.0.1]:{port} " + (root / "server.pub").read_text()).encode())
    with subprocess.Popen([*args, "-T", user + "@127.0.0.1"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as pending:
        time.sleep(.5)
        require(pending.poll() is None and request(frame()).returncode != 0)
        (root / "relay.json").unlink()
        pending.communicate(frame(), timeout=8)
        require(pending.returncode != 0)
    with keys.open("ab") as stream:
        stream.write(b"# concurrent operator line\n")
    authority._change(root, keys, line, False)
    require(keys.read_bytes() == b"# prior operator line\n# concurrent operator line\n")
    require(request(frame()).returncode == 255)
    mode = "default pair" if dual else "primary"
    print(f"PASS loopback {mode}, effective config, pin, signed-only, replay, env, no command, no PTY, "
          "no forwarding, concurrency, pending-session revocation, retained concurrent line")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    options = parser.parse_args()
    os.umask(0o077)
    for dual in (False, True):
        with tempfile.TemporaryDirectory(dir=directory(options.scratch)) as folder:
            drill(Path(folder), dual)
