"""One operator-requested endpoint probe. No arbitrary destination, port or direct fallback."""
import http.client
import os
import ssl
import subprocess
import time

from .common import HEX, digest, load, ref, require, text, write
from .inventory import exit_proof
from .registry import url_parts


def echo(endpoint):
    require(endpoint["url"].startswith("http://") and "https" in endpoint["protocols"])
    addr, port = url_parts(endpoint["url"])
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(str(addr), port, context=context, timeout=6)
    try:
        connection.set_tunnel("1.1.1.1", 443)
        connection.request("GET", "/cdn-cgi/trace", headers={"Host": "1.1.1.1", "Connection": "close"})
        response = connection.getresponse()
        require(response.status == 200)
        body = response.read(4097)
        require(len(body) <= 4096)
        values = [l[3:] for l in body.decode("ascii").splitlines() if l.startswith("ip=")]
        require(len(values) == 1)
        return values[0]
    finally:
        connection.close()


def _scope(reg, endpoint, key):
    return digest([reg.host, reg.fingerprint, endpoint, key])


def _stored(reg, name, key=None):
    """Read a current proof and a comparison token. Only the former can be reported."""
    path = reg.root / ("proof-" + ref(name) + ".json")
    endpoint = reg.endpoints[name]
    if not os.path.lexists(path):
        return None, None
    data = load(path, 4096, private=True)
    if endpoint["identity"] == "dynamic":
        if key is None:
            key = text(load(reg.root / "proof.json", 4096, private=True)["keyHex"], HEX)
        if data.get("scope") != _scope(reg, endpoint, key):
            return None, None
        if data["source"] is None:
            return None, text(data["lastRef"], r"ip-[0-9a-f]{32}")
    if data["source"] == digest(endpoint):
        return data["exit"], text(data["exit"]["exitRef"], r"ip-[0-9a-f]{32}")
    return None, None


def observed(reg, endpoint):
    return _stored(reg, endpoint)[0]


def fixed_match(facts, endpoint, observed_ip):
    """Compare to the existing application guard in place; only a boolean crosses back."""
    from .discovery import LZC, USER_ENV
    require(len(facts["guardWorkers"]) == 1)
    worker = text(facts["guardWorkers"][0], HEX)
    code = ("from assetizer.providers import codex_cli as cli; import sys,hmac; "
            "ip,proxy=sys.stdin.buffer.read(512).splitlines();"
            "print(int(hmac.compare_digest(ip,cli.IP.encode()) and hmac.compare_digest(proxy,cli.PROXY.encode())))")
    raw = (observed_ip + "\n" + endpoint["url"] + "\n").encode()
    result = subprocess.run([LZC, "exec", "-i", worker, "python", "-B", "-c", code],
                            input=raw, capture_output=True, check=True, timeout=8, env=USER_ENV)
    require(result.stdout in (b"0\n", b"1\n"))
    return result.stdout == b"1\n"


def probe(reg, name, facts, *, measure=echo):
    endpoint = reg.endpoints[ref(name)]
    require(not reg.fixture and facts["endpointStatus"].get(name, {}).get("healthy")
            and not endpoint["protected"] and endpoint["identity"] != "unknown")
    secret = load(reg.root / "proof.json", 4096, private=True)
    key = text(secret["keyHex"], HEX)
    expected = secret["expected"].get(name)
    if endpoint["identity"] == "fixed":
        require(reg.host == "host-space" and endpoint["profileRef"] == "ai-fixed")
    else:
        require(expected is None)
    _, previous = _stored(reg, name, key)
    path = reg.root / ("proof-" + name + ".json")
    # Invalidate before I/O, including for older readers. A failed dynamic probe
    # retains only the scoped comparison token, never the prior success or TTL.
    saved = {"source": digest(endpoint)}
    pending = {"source": None}
    if endpoint["identity"] == "dynamic":
        saved["scope"] = _scope(reg, endpoint, key)
        if previous:
            pending.update(scope=saved["scope"], lastRef=previous)
    write(path, pending)
    ip = measure(endpoint)
    result = exit_proof(key, ip, int(time.time()), previous=previous)
    if endpoint["identity"] == "fixed":
        result["identityStatus"] = "match" if fixed_match(facts, endpoint, ip) else "mismatch"
    require(result["family"] in endpoint["families"])
    write(path, dict(saved, exit=result))
    return {"endpointRef": name, "identityStatus": result["identityStatus"], "family": result["family"]}
