"""Project bounded local facts into N01. No raw command output crosses this boundary."""
import hashlib
import os
import hmac
import ipaddress

from .common import (HEX, MAX, SOURCES, Rejected, canonical, digest, epoch, fields,
                     integer, ref, require, text, utc)
from .observations import deployment_facts, details, eligible, instance as project_instance
from .registry import PUBLIC_ENDPOINT, index, pick, stamp


def exit_proof(key, address, verified_at, *, expected=None, previous=None):
    addr = ipaddress.ip_address(address)
    require(addr.is_global and not addr.is_multicast)
    identity = "observed"
    fingerprint = hmac.new(bytes.fromhex(text(key, HEX)), addr.packed, hashlib.sha256).hexdigest()
    token = "ip-" + fingerprint[:32]
    if expected:
        identity = "match" if hmac.compare_digest(token, expected) else "mismatch"
    elif previous and token != previous:
        identity = "drift"
    return {"exitRef": token, "verifiedAt": utc(verified_at), "validUntil": utc(verified_at + 600),
            "protocol": "https", "family": "ipv4" if addr.version == 4 else "ipv6",
            "identityStatus": identity}


def endpoint_list(reg, facts, now):
    rows = []
    for name, entry in sorted(reg.endpoints.items()):
        obs = facts["endpointStatus"].get(name, {})
        row = pick(entry, PUBLIC_ENDPOINT)
        row["healthy"] = obs.get("healthy") is True
        proof = obs.get("exit")
        if proof:
            fields(proof, "exitRef verifiedAt validUntil protocol family identityStatus")
            text(proof["exitRef"], r"ip-[0-9a-f]{32}")
            start, end = epoch(proof["verifiedAt"]), epoch(proof["validUntil"])
            require(end - start <= 900 and proof["protocol"] in entry["protocols"]
                    and proof["family"] in entry["families"]
                    and proof["identityStatus"] in {"match", "mismatch", "drift", "observed"})
            if start <= now < end:
                row["exit"] = proof
        if entry["identity"] == "fixed" and row.get("exit", {}).get("identityStatus") != "match":
            row["healthy"] = False
        if entry["identity"] == "unknown":
            row["healthy"] = False
        if (reg.deployment_facts and row["healthy"] and "bridgeScope" in obs
                and all(v == "ok" for v in facts["sources"].values())):
            require(obs["bridgeScope"] in {"system", "user", "loopback"})
            row["bridgeScope"] = obs["bridgeScope"]
        rows.append(row)
    return rows


def digests(snapshot):
    stable = []
    for row in snapshot["endpoints"]:
        item = dict(row)
        if "exit" in item:
            item["exit"] = {k: v for k, v in item["exit"].items() if k not in {"verifiedAt", "validUntil"}}
        stable.append(item)
    snapshot["inventoryDigest"] = digest(dict(
        pick(snapshot, ("sources", "complete", "installations")), endpoints=stable))
    snapshot["capabilityDigest"] = digest({"profileRevision": snapshot["profileRevision"],
                                           "endpoints": stable})
    return snapshot


def projections(reg, state, app, seen, now):
    install = app["installationRef"]
    rows = []
    for purpose in app["manifest"]["purposes"]:
        row = dict(purpose, binding=None)
        rows.append(row)
        key = install, row["serviceRef"], row["purposeRef"]
        if key not in reg.slots:
            continue
        slot = reg.slots[key][1]
        saved = state.current(key)
        binding = saved["binding"]
        matches = [i for i in seen["instances"]
                   if i["serviceRef"] == key[1] and i["state"] == "running"]
        if len(matches) != 1 or seen.get("deployments") != 1:
            continue
        instance = matches[0]
        if reg.inventory_facts and not eligible(seen, instance):
            continue
        try:
            if row["level"] == "L3":
                require(not os.path.lexists(reg.location(key).with_suffix(".pending")))
            reg.validate_file(key, binding)
            require(stamp(reg, key) == saved["stamp"], "EXTERNAL_DRIFT")
        except (OSError, Rejected):
            continue
        if slot["file"] and instance.get("trustedMount") is not True:
            continue
        env = instance.get("environment", {})
        if slot["variables"] == ["ASSETIZER_MEDIA_PROXY"]:
            names = {"media-fast": "ASSETIZER_MEDIA_PROXY", "shared-rules": "ASSETIZER_SHARED_PROXY"}
            if not all(env.get(names[role]) == reg.profiles[role]["endpointRef"] for role in slot["profiles"]):
                continue
        elif not all(env.get(variable) == binding["endpointRef"] for variable in slot["variables"]):
            continue
        if row["level"] == "L2" and instance.get("readback", {}).get(key[2]) is not True:
            continue
        until = binding["validUntil"]
        granted = saved["managed"] and not state.get("blocked", "/".join(key))
        if until is not None and epoch(until) <= now:
            granted = False
        row["binding"] = dict(pick(binding, ("bindingRevision", "endpointRef", "profileRef",
                                             "validUntil")), managed=bool(granted))
    return rows


def snapshot(reg, state, facts, now, seq):
    sources = dict(facts["sources"])
    require(set(sources) == set(SOURCES) and set(sources.values()) <=
            {"ok", "failed", "missing", "unsupported"})
    installations = []
    extended = reg.inventory_facts
    for seen in facts["installations"]:
        pkg = seen["package"]
        registered = reg.packages.get(pkg)
        unknown = "unmapped-" + digest([reg.host, pkg])[:20]
        alias = reg.catalog.get(pkg, {"appRef": unknown, "boundary": "protected"})
        entry = {"installationRef": unknown, "generation": 1,
                 "appRef": ref(alias["appRef"]), "version": seen.get("version"),
                 "boundary": alias["boundary"], "instances": [], "manifestRevision": 0,
                 "manifestDigest": None, "purposes": []}
        if entry["version"] is not None:
            text(entry["version"], r"[A-Za-z0-9._+-]+", 64)
        for instance in sorted(seen["instances"], key=lambda i: i["instanceRef"]):
            require(ref(instance["instanceRef"]) and ref(instance["serviceRef"])
                    and instance["state"] in {"running", "stopped", "unknown"})
            entry["instances"].append(project_instance(instance, extended, now))
        index(entry["instances"], "instanceRef")
        if extended:
            entry["inventory"] = details(sources, entry["instances"], seen)
        if registered and seen.get("packagePresent", True):
            entry.update(pick(registered, ("generation", "boundary", "installationRef")))
            entry["appRef"] = registered["manifest"]["appRef"]
            if (seen["version"] == registered["version"]
                    and seen["artifactDigest"] == registered["artifactDigest"]):
                entry["manifestRevision"] = registered["manifest"]["manifestRevision"]
                entry["manifestDigest"] = registered["manifestDigest"]
                entry["purposes"] = projections(reg, state, registered, seen, now)
                if reg.deployment_facts and all(v == "ok" for v in sources.values()):
                    facts_for_service = deployment_facts(registered, seen)
                    if facts_for_service:
                        entry["inventory"]["deploymentFacts"] = facts_for_service
                if extended and not (entry["inventory"]["containerCount"] and entry["inventory"]["packagePresent"]):
                    for purpose in entry["purposes"]:
                        purpose["binding"] = None
        installations.append(entry)
    if reg.ci:
        installations.append(dict(installationRef="dev-ci", appRef="ci", generation=reg.generation,
                                  version=None, boundary="build", instances=[],
                                  manifestRevision=reg.ci["manifestRevision"], manifestDigest=digest(reg.ci),
                                  purposes=[dict(row, binding=None) for row in reg.ci["purposes"]]))
    unowned = sorted(facts.get("unowned", []), key=lambda r: r["instanceRef"])
    for offset in range(0, len(unowned), 128):
        rows = [project_instance(r, extended, now) for r in unowned[offset:offset + 128]]
        installations.append(dict(installationRef="scope-" + digest(reg.host)[:12] + "-unattributed-" + str(offset // 128),
                                  generation=1, appRef="host-unattributed", version=None,
                                  boundary="protected", instances=rows,
                                  manifestRevision=0, manifestDigest=None, purposes=[]))
        if extended:
            installations[-1]["inventory"] = details(sources, rows)
    installations.sort(key=lambda i: i["installationRef"])
    index(installations, "installationRef")
    data = {"bootRef": ref(facts["bootRef"]), "seq": integer(seq), "observedAt": utc(now),
            "validUntil": utc(now + 600), "profileRevision": reg.revision,
            "sources": sources, "complete": all(v == "ok" for v in sources.values()),
            "endpoints": endpoint_list(reg, facts, now), "installations": installations}
    if (len(installations) > 1024 or any(len(i["instances"]) > 256 for i in installations)
            or len(canonical(data)) > MAX - 2048):
        sources["packages"] = "failed"
        data.update(complete=False, installations=[])
        for endpoint in data["endpoints"]:
            endpoint.pop("bridgeScope", None)
    return digests(data)
