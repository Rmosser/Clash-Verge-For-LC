"""Offline owner compiler. Input is reviewed release metadata, not a command or dashboard request."""
import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import sys
import tarfile
import stat
import struct
import zipfile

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


META = {"manifest.yml", "package.yml", "images.lock", "compose.override.yml"}
MAX_META = 1024 * 1024
MAX_LPK = 4 * 1024**3


def member(name, folder, seen):
    name = name.removeprefix("./")
    if folder:
        name = name.removesuffix("/")
    require(0 < len(name) <= 1024 and not re.search(r"[\\:\x00-\x1f]", name)
            and all(part not in {"", ".", ".."} for part in name.split("/")))
    key = name.casefold()
    require(key not in seen and (key not in META or (name == key and not folder)))
    seen.add(key)
    return name


def zip_metadata(stream, length):
    # Bound the central directory before ZipFile allocates entries. Official
    # LPKs have one disk, no comment or ZIP64 directory, and may use bit 3.
    require(length >= 22)
    stream.seek(-22, os.SEEK_END)
    sig, disk, start, count, total, size, offset, comment = struct.unpack("<4s4H2LH", stream.read(22))
    require(sig == b"PK\x05\x06" and disk == start == comment == 0 and 1 <= count == total <= 4096
            and size <= 4 * MAX_META and offset + size + 22 == length)
    seen, blobs = set(), {}
    expanded = 0
    with zipfile.ZipFile(stream, "r") as archive:
        require(len(archive.infolist()) == count and archive.start_dir == offset)
        for item in archive.infolist():
            require(item.orig_filename == item.filename and item.flag_bits & ~0x80e == 0
                    and item.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
            folder = item.is_dir()
            kind = stat.S_IFMT(item.external_attr >> 16)
            require(kind in (0, stat.S_IFDIR if folder else stat.S_IFREG))
            name = member(item.filename, folder, seen)
            expanded += item.file_size
            require(expanded <= MAX_LPK and 0 <= item.header_offset < offset)
            # Opening every member also checks central/local header names. Never
            # inflate payload archives, encrypted records or deployment settings.
            with archive.open(item) as part:
                if name in META:
                    require(item.file_size <= MAX_META and item.compress_size <= MAX_META + 4096)
                    blobs[name] = part.read(MAX_META + 1)
                    require(len(blobs[name]) == item.file_size)
    return blobs


def tar_metadata(stream):
    seen, blobs = set(), {}
    expanded = 0
    with tarfile.open(fileobj=stream, mode="r:*") as archive:
        for n, item in enumerate(archive):
            require(n < 65536 and (item.isdir() or item.isreg()))
            name = member(item.name, item.isdir(), seen)
            expanded += item.size
            require(0 <= item.size and expanded <= MAX_LPK)
            if name in META:
                require(item.size <= MAX_META)
                with archive.extractfile(item) as part:
                    blobs[name] = part.read(MAX_META + 1)
                    require(len(blobs[name]) == item.size)
    return blobs


def metadata(path, expected, alias):
    """Validate one approved package without extracting its contents."""
    checksum = hashlib.sha256()
    initial = path.lstat()
    require(stat.S_ISREG(initial.st_mode) and 0 < initial.st_size <= MAX_LPK)
    with path.open("rb") as stream:
        require(os.path.samestat(initial, os.fstat(stream.fileno())))
        for block in iter(lambda: stream.read(MAX_META), b""):
            checksum.update(block)
        require(checksum.hexdigest() == text(expected, HEX))
        stream.seek(0)
        prefix = stream.read(4)
        stream.seek(0)
        if prefix.startswith(b"PK"):
            require(prefix == b"PK\x03\x04")
            blobs = zip_metadata(stream, initial.st_size)
        else:
            blobs = tar_metadata(stream)
        current = path.lstat()
        require(os.path.samestat(initial, current) and initial.st_ctime_ns == current.st_ctime_ns
                and initial.st_size == current.st_size)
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
    fields(plan, "host generation profileRevision catalog pins apps", "address buildManifest inventoryFacts deploymentFacts")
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
    if "inventoryFacts" in plan:
        require(type(plan["inventoryFacts"]) is bool)
        optional["inventoryFacts"] = plan["inventoryFacts"]
    if "deploymentFacts" in plan:
        require(type(plan["deploymentFacts"]) is bool and (not plan["deploymentFacts"] or plan.get("inventoryFacts")))
        optional["deploymentFacts"] = plan["deploymentFacts"]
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
