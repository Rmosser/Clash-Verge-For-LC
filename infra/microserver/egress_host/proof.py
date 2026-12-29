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


def observed(reg, endpoint):
    path = reg.root / ("proof-" + ref(endpoint) + ".json")
    if os.path.lexists(path):
        data = load(path, 4096, private=True)
        if data["source"] == digest(reg.endpoints[endpoint]):
            return data["exit"]
    return None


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
    previous = observed(reg, name) or {}
    path = reg.root / ("proof-" + name + ".json")
    # If measurement fails, do not retain a still-valid earlier match.
    write(path, {"source": None})
    ip = measure(endpoint)
    result = exit_proof(key, ip, int(time.time()), previous=previous.get("exitRef"))
    if endpoint["identity"] == "fixed":
        result["identityStatus"] = "match" if fixed_match(facts, endpoint, ip) else "mismatch"
    require(result["family"] in endpoint["families"])
    write(path, {"source": digest(endpoint), "exit": result})
    return {"endpointRef": name, "identityStatus": result["identityStatus"], "family": result["family"]}
