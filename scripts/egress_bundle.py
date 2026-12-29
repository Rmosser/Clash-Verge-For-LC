"""Offline owner compiler. Input is reviewed release metadata, not a command or dashboard request."""
import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra" / "microserver"))
from egress_host.common import HEX, VERSION, digest, directory, fields, integer, load, read, require, text, write
from egress_host.discovery import VERSION as VERSION_LINE
from egress_host.mounts import BASES
from egress_host.native import PACKAGES
from egress_host.registry import Registry, private_address

CONTRACT_DIGEST = "91a54b1ac6f8b3e54b82982409eedffc89e7fd2b9db4c1921f522f108cca221f"
ROLES = {"space": {"shared-rules": 7890, "ai-fixed": 7896, "media-fast": 7897},
         "dev": {"shared-rules": 7890, "media-fast": 7896}}
ACTIVE = {"space": {"assetizer", "subhub", "discordmemo", "stackmemo", "substack2notion"},
          "dev": {"assetizer", "lcbackup", "discordmemo"}}
WEB = ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]


def metadata(path, expected, alias):
    """Read only bounded metadata out of the approved archive, never extract links or executable files."""
    checksum = hashlib.sha256()
    blobs = {}
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""):
            checksum.update(block)
        require(checksum.hexdigest() == text(expected, HEX))
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:*") as archive:
            for n, item in enumerate(archive):
                require(n < 65536)
                name = item.name.removeprefix("./")
                if name not in {"manifest.yml", "package.yml", "images.lock", "compose.override.yml"}:
                    continue
                require(item.isfile() and item.size <= 1048576 and name not in blobs)
                blobs[name] = archive.extractfile(item).read()
    require(blobs.get("compose.override.yml", b"") == BASES.get(alias, (b"", {}))[0])
    require("manifest.yml" in blobs)
    versions, packages = set(), set()
    for f in ("manifest.yml", "package.yml"):
        value = blobs.get(f, b"").decode()
        versions.update(VERSION_LINE.findall(value))
        packages.update(re.findall(r"""^package:\s*['"]?([a-zA-Z0-9_.-]+)['"]?\s*$""", value, re.M))
    require(len(versions) == 1 and packages == {PACKAGES[alias]})
    return versions.pop(), digest({name: hashlib.sha256(data).hexdigest() for name, data in blobs.items()})


def slot(host, alias, purpose):
    name = purpose["purposeRef"]
    service = purpose["serviceRef"]
    role, file, env = "shared-rules", True, []
    if alias == "stackmemo":
        env = ["STACKMEMO_GOOGLE_PROXY_URL"]
    elif alias == "substack2notion":
        env = WEB
    elif alias == "assetizer":
        if name in ("video.download", "live.capture"):
            role, env = "media-fast", ["ASSETIZER_MEDIA_PROXY"]
        else:
            role, env = ("ai-fixed" if host == "space" else "media-fast"), WEB
            require(name in {"channel.read", "backup.drive", "cookie.read", "ai.codex", "ai.update"})
    elif alias == "discordmemo":
        file = False
        env = [{"google.drive": "DISCORDMEMO_GOOGLE_PROXY_URL", "media.read": "DISCORDMEMO_DISCORD_PROXY_URL"}[name]]
    elif alias == "subhub":
        file = name != "subscription.pull"
        env = ["SUBHUB_CHATGPT_HTTPS_PROXY" if name == "ai.chatgpt" else "HTTPS_PROXY"]
    else:
        require(alias == "lcbackup")
    require(role in purpose["profiles"] and role in ROLES[host])
    profiles = [role]
    if alias == "assetizer" and name in ("video.download", "live.capture") and "shared-rules" in purpose["profiles"]:
        profiles.append("shared-rules")
    return dict(serviceRef=service, purposeRef=name, profiles=profiles, profileRef=role,
                managed=purpose["level"] == "L3", file=file, lease=False, variables=env)


def compile_config(plan, checker):
    fields(plan, "host generation profileRevision catalog pins apps", "address buildManifest")
    host = plan["host"]
    generation = integer(plan["generation"])
    require(host in ROLES and set(plan["apps"]) == ACTIVE[host])
    channel = dict(type="web")
    if host == "dev":
        ip = private_address(plan["address"])
        require(not ip.is_loopback)
        channel = dict(type="relay", address=str(ip))
    endpoints = []
    for role, upstream in ROLES[host].items():
        item = dict(endpointRef=host + "-" + role, profileRef=role, protected=False, complete=False,
                    identity={"shared-rules": "shared", "ai-fixed": "fixed", "media-fast": "dynamic"}[role],
                    dependencies=[], families=["ipv4"], protocols=["http", "https"],
                    upstreamPort=upstream, url=f"http://172.18.0.1:{upstream + 10000}")
        if upstream != 7890:
            item["pinDigest"] = text(plan["pins"][role], HEX)
        endpoints.append(item)
    installations = []
    for alias, application in sorted(plan["apps"].items()):
        fields(application, "manifest manifestDigest lpk packageDigest generation")
        spec_path = Path(application["manifest"])
        code, report = checker.check(spec_path, CONTRACT_DIGEST)
        require(code == 0 and report["manifestDigest"] == application["manifestDigest"])
        manifest = checker.parse_manifest(read(spec_path, 65536))
        require(manifest["appRef"] == alias and digest(manifest) == report["manifestDigest"])
        version, checksum = metadata(Path(application["lpk"]), application["packageDigest"], alias)
        observe = alias == "discordmemo" and host == "dev"
        regs = [slot(host, alias, row) for row in manifest["purposes"] if row["level"] != "L1" and not observe]
        installations.append(dict(installationRef=host + "-" + alias, package=PACKAGES[alias],
                                  generation=integer(application["generation"]), version=version,
                                  artifactDigest=checksum, packageDigest=application["packageDigest"],
                                  manifest=manifest, manifestDigest=digest(manifest), boundary="runtime",
                                  mode="shadow" if observe else "managed", registrations=regs))
    optional = {}
    if "buildManifest" in plan:
        require(host == "dev")
        path = Path(plan["buildManifest"])
        require(checker.check(path, CONTRACT_DIGEST)[0] == 0)
        optional["buildManifest"] = checker.parse_manifest(read(path, 65536))
    return dict(apiVersion=VERSION, fixture=False, hostRef="host-" + host, generation=generation,
                profileRevision=integer(plan["profileRevision"]), channel=channel,
                catalog=plan["catalog"], endpoints=endpoints, installations=installations, **optional)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--contracts", required=True, type=Path, help="Reviewed SubHub contracts/egress/v1")
    args = parser.parse_args()
    os.umask(0o077)
    plan = load(args.plan, private=True)
    spec = importlib.util.spec_from_file_location("manifest_check", args.contracts / "manifest_check.py")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    config = compile_config(plan, checker)
    directory(args.out.parent)
    args.out.mkdir()
    write(args.out / "registry.json", config, create=True)
    reg = Registry(args.out)
    print(reg.host, "installations", len(reg.apps), "active purposes", len(reg.slots))


if __name__ == "__main__":
    main()
