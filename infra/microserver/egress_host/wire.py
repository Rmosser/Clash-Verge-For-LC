"""No configurable remote procedure calls. One operation and one signed reply per exchange."""
import hashlib
import hmac
import http.client
import secrets
import ssl
import subprocess
import time

from .common import (HEX, MAX, VERSION, canonical, decode, epoch, fields, integer, load,
                     ref, require, text, utc)
from .registry import private_address

OPS = {"snapshot": "observer", "heartbeat": "observer", "evidence": "observer",
       "poll": "executor", "receipt": "executor", "maintenance": "owner", "attest": "owner"}


def sign(key, op, body, direction, registration_only=False):
    require(type(registration_only) is bool and (not registration_only or OPS[op] == "owner"),
            "AUTH_SCOPE")
    domain = "owner-registration" if registration_only else OPS[op]
    prefix = f"{VERSION}\n{direction}\n{domain}\n{op}\n".encode()
    return hmac.new(bytes.fromhex(key), prefix + canonical(body), hashlib.sha256).hexdigest()


def envelope(data, now):
    fields(data, "apiVersion keyRef hostRef generation nonce issuedAt payload signature")
    require(data["apiVersion"] == VERSION and type(data["payload"]) is dict)
    ref(data["keyRef"])
    ref(data["hostRef"])
    integer(data["generation"])
    text(data["nonce"], r"[0-9a-f]{32}")
    text(data["signature"], HEX)
    require(abs(epoch(data["issuedAt"]) - now) <= 60, "AUTH_SCOPE")
    return data


def http_exchange(op, payload, port=8000, context=None):
    # Inside the web container's network namespace. No redirects, proxy env or cookie jar.
    conn = (http.client.HTTPSConnection("127.0.0.1", port, timeout=8, context=context)
            if context else http.client.HTTPConnection("127.0.0.1", port, timeout=8))
    try:
        conn.request("POST", "/internal/egress/v1/" + op, body=payload,
                     headers={"Content-Type": "application/json", "Connection": "close"})
        response = conn.getresponse()
        require(response.status == 200, "RESULT_UNKNOWN")
        return decode(response.read(MAX + 1))
    finally:
        conn.close()


def ssh_args(root, ip):
    address = private_address(ip)
    require(not address.is_loopback)
    # No ambient SSH configuration, credentials, agent, command, or forwardings.
    return [
        "/usr/bin/ssh", "-F", "/dev/null", "-T", "-a", "-x", "-i", str(root / "dev_key"),
        "-oBatchMode=yes", "-oIdentitiesOnly=yes", "-oIdentityAgent=none",
        "-oControlMaster=no", "-oControlPath=none", "-oClearAllForwardings=yes",
        "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=/dev/null",
        "-oUserKnownHostsFile=" + str(root / "space_pin"),
        "-oHostKeyAlgorithms=ssh-ed25519", "-oUpdateHostKeys=no", "-oConnectTimeout=5",
        "-oPreferredAuthentications=publickey", "root@" + str(address),
    ]


def transport(reg, op, data):
    channel = reg.channel
    encoded = canonical(data)
    require(len(encoded) <= MAX)
    if reg.fixture:
        fields(channel, "type port")
        require(channel["type"] == "test-tls")
        context = ssl.create_default_context(cafile=str(reg.root / "test-ca.pem"))
        return http_exchange(op, encoded, integer(channel["port"], 1024, 65535), context)
    if channel["type"] == "web":
        fields(channel, "type")
        from .relay import web_exchange
        return web_exchange(op, encoded)
    fields(channel, "type address")
    require(channel["type"] == "relay")
    process = subprocess.run(ssh_args(reg.root, channel["address"]),
                             input=canonical({"op": op, "body": data}), check=True,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20,
                             env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
    return decode(process.stdout)


class Client:
    def __init__(self, reg, scope, owner=None, send=transport):
        self.reg = reg
        self.send = send
        self.scope = scope
        require(scope in set(OPS.values()))
        filename = "owner-" + ref(owner) if scope == "owner" else scope
        key = load(reg.root / (filename + ".json"), 4096, private=True)
        extra = "installationRef installationGeneration serviceRef purposeRef owner"
        fields(key, "scope keyRef keyHex hostRef generation" +
               (" " + extra if scope == "owner" else ""), "registrationOnly" if scope == "owner" else "")
        require(type(key.get("registrationOnly", False)) is bool)
        require(key["scope"] == scope and key["hostRef"] == reg.host
                and integer(key["generation"]) == reg.generation, "AUTH_SCOPE")
        self.registration_only = key.get("registrationOnly", False)
        if scope == "owner":
            from .provision import REGISTRATION
            slot = (key["installationRef"], key["serviceRef"], key["purposeRef"])
            require(self.registration_only == (slot in REGISTRATION), "AUTH_SCOPE")
        self.grant = key
        self.key = text(key["keyHex"], HEX)
        self.identity = {"apiVersion": VERSION, "keyRef": ref(key["keyRef"]),
                         "hostRef": reg.host, "generation": reg.generation}

    def exchange(self, op, payload):
        require(OPS.get(op) == self.scope, "AUTH_SCOPE")
        identity = dict(self.identity, nonce=secrets.token_hex(16))
        request = dict(identity, issuedAt=utc(), payload=payload)
        request["signature"] = sign(self.key, op, request, "request", self.registration_only)
        response = envelope(self.send(self.reg, op, request), time.time())
        signature = response.pop("signature")
        require(all(response[k] == value for k, value in identity.items()) and
                hmac.compare_digest(signature, sign(self.key, op, response, "response", self.registration_only)),
                "AUTH_SCOPE")
        value = response["payload"]
        if op in {"poll", "maintenance"}:
            cmd = fields(value, "command")["command"]
            require(cmd is None or type(cmd) is dict)
            return cmd
        require(fields(value, "accepted")["accepted"] is True, "RESULT_UNKNOWN")
        return value
