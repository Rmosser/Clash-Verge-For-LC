"""Offline-only paired host vector. Keys and registry stay in the operator's private scratch."""
import argparse
import os
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra" / "microserver"))
from egress_host.common import SOURCES, VERSION, digest, integer, ref, write
from egress_host.journal import Journal
from egress_host.observations import deployment
from egress_host.registry import Registry


def create(root, label="a", count=2, revision=1, port=18443, inventory_facts=False):
    os.umask(0o077)
    ref(label)
    integer(count, 1, 1500)
    integer(revision)
    root.mkdir(mode=0o700, exist_ok=False)
    host = "host-" + label
    settings = {"apiVersion": VERSION, "fixture": True, "profileRevision": 3,
                "hostRef": host, "generation": 1, "catalog": {},
                "channel": {"type": "test-tls", "port": port},
                "endpoints": [], "installations": []}
    facts = {"bootRef": "boot-" + label, "sources": dict.fromkeys(SOURCES, "ok"),
             "installations": [], "endpointStatus": {}}
    for name, role, local_port in [
            ("endpoint-default", "shared-rules", 18080), ("endpoint-fast", "media-fast", 18081),
            ("endpoint-other", "ai-fixed" if label == "a" else "build-safe", 18082)]:
        settings["endpoints"].append({
            "endpointRef": name, "profileRef": role, "healthy": True,
            "identity": "fixed" if role == "ai-fixed" else "shared",
            "protected": name == "endpoint-other", "complete": True,
            "dependencies": [], "families": ["ipv4"], "protocols": ["https"],
            "url": f"http://127.0.0.1:{local_port}", "upstreamPort": local_port,
        })
        settings["endpoints"][-1].pop("healthy")
        facts["endpointStatus"][name] = {"healthy": True}
    for i in range(count):
        n = i + (105 if label == "b" and i >= 210 else 0)
        if i < 2:
            name, app, service, purpose = [
                ("app-learning", "assetizer", "worker", "video.download"),
                ("app-memo", "stackmemo", "server", "google.drive")][i]
            spec = {"apiVersion": VERSION, "kind": "EgressManifest", "appRef": app,
                    "manifestRevision": 1, "purposes": [{
                        "serviceRef": service, "purposeRef": purpose, "level": "L2" if i else "L3",
                        "boundary": "runtime", "adapter": "deploy-env" if i else "child-process",
                        "owner": "deployment" if i else "application",
                        "profiles": ["shared-rules", "media-fast"],
                        "families": ["ipv4"], "protocols": ["https"], "dns": "preserve",
                        "onUnavailable": "block" if i else "pause",
                        "activate": "maintenance" if i else "next-job",
                        "affinity": "service" if i else "job",
                        "proofs": ["configured", "loaded", "business"],
                        "restore": "previous-package" if i else "previous-revision"}]}
            record = {"package": app, "installationRef": name, "generation": 1,
                      "version": "1.0.0", "artifactDigest": digest(app), "manifest": spec,
                      "manifestDigest": digest(spec), "boundary": "runtime", "mode": "managed",
                      "registrations": [{
                          "serviceRef": service, "purposeRef": purpose,
                          "profiles": ["shared-rules", "media-fast"],
                          "profileRef": "shared-rules", "managed": not i, "lease": not i,
                          "file": True, "variables": []}]}
            settings["installations"].append(record)
        else:
            app, service, purpose = f"synthetic-{n}", "web", "observe"
        settings["catalog"][app] = {"appRef": app, "boundary": "runtime"}
        facts["installations"].append({
            "package": app, "deployments": 1, "version": "1.0.0", "artifactDigest": digest(app),
            "instances": [{"instanceRef": f"{service}-{label}-{n}", "serviceRef": service,
                           "state": "running", "trustedMount": True, "readback": {purpose: True}}]})
        if inventory_facts:
            settings["inventoryFacts"] = True
            row = facts["installations"][-1]
            row.update(packagePresent=True, deploymentStatus=[deployment(host, app, "RUNNING")])
            row["instances"][0].update(kind="docker-lzc", rawState="running", startedAt="2025-01-01T00:00:00Z")
    write(root / "registry.json", settings)
    write(root / "facts.json", facts)
    for scope, prefix in (("observer", "key"), ("executor", "exec"), ("owner", "owner")):
        key = {"hostRef": host, "keyRef": f"{prefix}-{label}", "generation": 1,
               "keyHex": secrets.token_hex(32), "scope": scope}
        if scope == "owner":
            key.update(owner="deployment", installationRef="app-memo", installationGeneration=1,
                       serviceRef="server", purposeRef="google.drive")
        write(root / ("owner-memo.json" if scope == "owner" else scope + ".json"), key)
    reg = Registry(root)
    journal = Journal(reg, create=True)
    if revision > 1:
        with journal.db:
            for key, (_, slot) in reg.slots.items():
                binding = reg.binding(key, slot["profileRef"], revision)
                write(reg.location(key), binding, 0o444)
                journal.record(key, binding, slot["managed"])
    journal.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--host", default="a", choices=("a", "b"))
    parser.add_argument("--count", type=int, default=2)
    parser.add_argument("--revision", type=int, default=1)
    parser.add_argument("--port", type=int, default=18443)
    parser.add_argument("--inventory-facts", action="store_true")
    args = parser.parse_args()
    create(args.root, args.host, args.count, args.revision, args.port, args.inventory_facts)
