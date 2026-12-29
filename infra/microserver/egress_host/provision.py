"""Host-local maintenance operations, never available through signed calls."""
import os
import secrets
import sys

from .authority import FIXED, dedicated_key, enable, public_key, authorization_lock
from .common import (HEX, VERSION, decode, fields, index, integer, load,
                     ref, require, text, write)
from .registry import pick
from .wire import Client


REGISTRATION = {
    ("space-stackmemo", "server", "google.drive"),
    ("space-substack2notion", "web", "sync.default"),
    ("space-discordmemo", "server", "media.read"),
    ("space-discordmemo", "server", "google.drive"),
    ("space-subhub", "web", "subscription.pull"),
    ("dev-lcbackup", "agent", "cloud.google"),
}


def owner_names(reg):
    for (install, service, purpose), (item, _) in sorted(reg.slots.items()):
        if item["level"] == "L2":
            name = ref(install + "." + service + "." + purpose)
            grant = {"installationRef": install,
                     "installationGeneration": reg.apps[install]["generation"],
                     "serviceRef": service, "purposeRef": purpose, "owner": item["owner"]}
            if (install, service, purpose) in REGISTRATION:
                grant["registrationOnly"] = True
            yield name, grant


def provision(reg):
    common = {"hostRef": reg.host, "generation": reg.generation}
    keys = [("observer", "observer", {}), ("executor", "executor", {})]
    keys.extend(("owner-" + name, "owner", target) for name, target in owner_names(reg))
    for name, scope, target in keys:
        key = dict(common, keyRef="k-" + secrets.token_hex(16), keyHex=secrets.token_hex(32),
                   scope=scope, **target)
        write(reg.root / (name + ".json"), key, create=True)
    write(reg.root / "proof.json", {"keyHex": secrets.token_hex(32), "expected": {}}, create=True)


def grants(reg):
    result = []
    for scope in ("observer", "executor"):
        grant = dict(Client(reg, scope).grant)
        if scope == "observer":
            grant["sources"] = ["app"]
        result.append(grant)
    for name, target in owner_names(reg):
        grant = Client(reg, "owner", owner=name).grant
        required = set(target) - {"registrationOnly"}
        require(pick(grant, required) == pick(target, required))
        require(grant.get("registrationOnly", False) is target.get("registrationOnly", False))
        result.append(grant)
    require(len(set(r["keyHex"] for r in result)) == len(result))
    index(result, "keyRef")
    return {"apiVersion": VERSION, "grants": result}


def dev_registry(data, peer, address):
    fields(data, "apiVersion grants")
    require(data["apiVersion"] == VERSION and type(data["grants"]) is list and 2 <= len(data["grants"]) <= 128)
    by_key = index(data["grants"], "keyRef")
    scopes = [item["scope"] for item in by_key.values()]
    require(scopes.count("observer") == scopes.count("executor") == 1)
    require(len(set(row["keyHex"] for row in by_key.values())) == len(scopes))
    require(len(set(row["generation"] for row in by_key.values())) == 1)
    grants_only = {}
    for name, grant in by_key.items():
        scope = grant["scope"]
        required = {"observer": "sources", "executor": "",
                    "owner": "installationRef installationGeneration serviceRef purposeRef owner"}
        fields(grant, "hostRef generation keyRef keyHex scope " + required[scope],
               "registrationOnly" if scope == "owner" else "")
        require(type(grant.get("registrationOnly", False)) is bool)
        if scope == "owner":
            slot = (grant["installationRef"], grant["serviceRef"], grant["purposeRef"])
            require(grant.get("registrationOnly", False) is (slot in REGISTRATION))
        require(grant["hostRef"] == "host-dev")
        generation = integer(grant["generation"])
        if scope == "observer":
            require(grant["sources"] == ["app"])
        if scope == "owner":
            require(ref(grant["installationRef"]).startswith("dev-")
                    and ref(grant["serviceRef"]) and ref(grant["purposeRef"])
                    and integer(grant["installationGeneration"])
                    and grant["owner"] in ("native", "deployment"))
        grants_only[name] = {"scope": scope, "keyHex": text(grant["keyHex"], HEX)}
        if grant.get("registrationOnly"):
            grants_only[name]["registrationOnly"] = True
    return dict(grants=grants_only, peer=peer, address=address,
                hostRef="host-dev", generation=generation)


def dev_public(data):
    return {"items": [{k: v for k, v in item.items() if k != "keyHex"} for item in data["grants"]]}


def export_dev(root):
    # Only the active relay holds keys. Revocation also disables fresh exports.
    config = load(root / "relay.json", 65536, private=True)
    items = load(root / "dev-scopes.json", 65536, private=True)["items"]
    data = {"apiVersion": VERSION, "grants": [
        dict(item, keyHex=config["grants"][item["keyRef"]]["keyHex"]) for item in items]}
    require(dev_registry(data, config["peer"], config["address"]) == config)
    return data


def administer(reg, action):
    require(os.geteuid() == 0 and reg.root == FIXED and not reg.fixture)
    if action in ("export-grants", "export-dev-grants"):
        # This stream must go directly into the provisioner's private stdin.
        require(not sys.stdout.isatty(), "AUTH_SCOPE")
        if action == "export-dev-grants":
            require(reg.host == "host-space")
            return export_dev(reg.root)
        return grants(reg)
    data = decode(sys.stdin.buffer.read(65537), 65536)
    if action == "dev-key":
        fields(data, "publicKey fingerprint")
        require(reg.host == "host-dev" and reg.channel["type"] == "relay")
        public = dedicated_key(reg.root, reg.channel["address"], data["publicKey"], data["fingerprint"])
        return {"publicKey": public}
    require(action == "relay-enable" and reg.host == "host-space" and reg.channel["type"] == "web")
    fields(data, "peer address devKey registry")
    config = dev_registry(data["registry"], data["peer"], data["address"])
    require(set(config["grants"]).isdisjoint(index(grants(reg)["grants"], "keyRef")))
    require({g["keyHex"] for g in config["grants"].values()}.isdisjoint(
        g["keyHex"] for g in grants(reg)["grants"]))
    key = public_key(data["devKey"])
    with authorization_lock(reg.root):
        write(reg.root / "dev-scopes.json", dev_public(data["registry"]), create=True)
        enable(reg.root, key, config)
    return {"enabled": True}
