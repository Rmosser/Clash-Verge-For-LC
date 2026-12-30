"""Offline, operator-owned registration. Only opaque references can leave this host."""
import ipaddress
import os
from urllib.parse import urlsplit

from .common import (HEX, VERSION, array, canonical, digest, directory, fields, index, integer,
                     load, ref, require, text)

BOUNDARIES = {"runtime", "build", "management", "provider", "protected",
              "measurement", "lan", "ingress"}
PUBLIC_ENDPOINT = ("endpointRef", "profileRef", "identity", "protected", "complete",
                   "dependencies", "families", "protocols")
APP_IDENTITY = ("hostRef", "installationRef", "appRef", "generation", "manifestRevision")
TRANSPORT = ("dns", "families", "protocols", "onUnavailable", "activate", "affinity", "guardRef")
TARGET = ("installationRef", "serviceRef", "purposeRef")
PROXY_NAMES = {"SUBHUB_CHATGPT_HTTPS_PROXY", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
               "all_proxy", "ASSETIZER_SHARED_PROXY", "ASSETIZER_MEDIA_PROXY", "STACKMEMO_GOOGLE_PROXY_URL",
               "DISCORDMEMO_GOOGLE_PROXY_URL", "DISCORDMEMO_DISCORD_PROXY_URL"}
RESERVED = {"direct", "direct-approved", "protected", "preserve", "lan-only", "unmanaged"}


def private_address(ip):
    address = ipaddress.ip_address(ip)
    require(isinstance(address, ipaddress.IPv4Address) and any(
        address in ipaddress.ip_network(cidr)
        for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
    ))
    return address


def url_parts(url):
    parts = urlsplit(url)
    require(parts.scheme in {"http", "https"} and parts.hostname and parts.port
            and f"{parts.scheme}://{parts.hostname}:{parts.port}" == url)
    return private_address(parts.hostname), parts.port


def target(item):
    return tuple(ref(item[key]) for key in TARGET)


def pick(obj, keys):
    return {key: obj[key] for key in keys if key in obj}


def variables(installation):
    return {"NET003_DIR": "/run/net003", "NET003_REQUIRED": "1", "NET003_INSTALLATION_SHA256": digest(installation),
            "NET003_HOST_REF": installation["hostRef"],
            "NET003_INSTALLATION_REF": installation["installationRef"],
            "NET003_GENERATION": str(installation["generation"])}


def enum(items, allowed):
    values = array(items, len(allowed), 1)
    require(len(values) == len(set(values)) and set(values) <= allowed)


def protocols(value):
    enum(value["families"], {"ipv4", "ipv6"})
    enum(value["protocols"], {"http", "https", "tcp", "udp", "quic"})


def manifest(value):
    require(len(canonical(value)) <= 65536)
    # The operator bundle contains the N05-checked JSON and digest; no YAML here.
    fields(value, "apiVersion kind appRef manifestRevision purposes")
    require(value["apiVersion"] == VERSION and value["kind"] == "EgressManifest")
    ref(value["appRef"])
    integer(value["manifestRevision"])
    purposes = {}
    for item in array(value["purposes"], 128, 1):
        fields(item, "serviceRef purposeRef level boundary adapter owner profiles families protocols "
               "dns onUnavailable activate affinity proofs restore", "guardRef")
        key = ref(item["serviceRef"]), ref(item["purposeRef"])
        require(key not in purposes and item["boundary"] in BOUNDARIES)
        profiles = [ref(x) for x in array(item["profiles"], 8, 1)]
        require(len(set(profiles)) == len(profiles))
        protocols(item)
        enum(item["proofs"], {"configured", "loaded", "connected", "rule", "echo",
                              "business", "effect", "dns"})
        require(item["dns"] == "preserve" and item["affinity"] in {"job", "session", "service"})
        if "guardRef" in item:
            ref(item["guardRef"])
        level = item["level"]
        if level == "L1":
            require(item["owner"] == "none" and item["adapter"] == "observe"
                    and item["activate"] == "never" and item["restore"] == "none"
                    and item["onUnavailable"] == "preserve")
        elif level == "L2":
            require((item["owner"], item["adapter"]) in {
                ("deployment", "deploy-env"), ("native", "native-setting")}
                and item["activate"] in {"maintenance", "drain"}
                and ((item["owner"] == "deployment" and item["activate"] == "maintenance"
                      and item["restore"] == "previous-package")
                     or (item["owner"] == "native" and item["restore"] == "original-setting")))
        else:
            require(level == "L3" and item["owner"] == "application"
                    and item["adapter"] in {"job-client", "child-process", "guarded-client"}
                    and item["activate"] in {"next-job", "drain"}
                    and item["restore"] == "previous-revision")
            if item["adapter"] == "guarded-client":
                require("guardRef" in item and item["onUnavailable"] == "block")
        if level != "L1":
            require(item["boundary"] == "runtime")
            require(item["onUnavailable"] in {"pause", "block", "keep-verified"})
        purposes[key] = item
    return purposes


class Registry:
    """Files must come from the private administrative directory, never the app volume."""

    def __init__(self, path):
        self.root = directory(path)
        cfg = load(self.root / "registry.json", 8 * 1024 * 1024, private=True)
        fields(cfg, "apiVersion hostRef generation profileRevision fixture endpoints installations "
               "channel catalog", "buildManifest inventoryFacts deploymentFacts")
        self.inventory_facts = cfg.get("inventoryFacts", False)
        require(type(self.inventory_facts) is bool)
        self.deployment_facts = cfg.get("deploymentFacts", False)
        require(type(self.deployment_facts) is bool and (not self.deployment_facts or self.inventory_facts))
        self.host = ref(cfg["hostRef"])
        self.generation = integer(cfg["generation"])
        self.revision = integer(cfg["profileRevision"])
        self.channel = cfg["channel"]
        self.fixture = cfg["fixture"]
        require(type(self.fixture) is bool and cfg["apiVersion"] == VERSION)
        self.endpoints = index(array(cfg["endpoints"], 128), "endpointRef")
        self.profiles = index(cfg["endpoints"], "profileRef")
        for entry in cfg["endpoints"]:
            fields(entry, " ".join(PUBLIC_ENDPOINT) + " url upstreamPort", "pinDigest")
            require(entry["identity"] in {"shared", "fixed", "dynamic", "unknown"})
            protocols(entry)
            require(type(entry["protected"]) is bool and type(entry["complete"]) is bool)
            ip, port = url_parts(entry["url"])
            upstream = integer(entry["upstreamPort"], hi=65535)
            if not self.fixture:
                require((str(ip), port, upstream) in {
                    ("127.0.0.1", 7890, 7890), ("172.18.0.1", 17890, 7890),
                    ("172.18.0.1", 17896, 7896), ("172.18.0.1", 17897, 7897)})
                if upstream != 7890:
                    text(entry["pinDigest"], HEX)
            if entry["profileRef"] == "ai-fixed":
                require(entry["identity"] == "fixed")
            for name in array(entry["dependencies"], 128):
                require(ref(name) in self.endpoints)
        self.catalog = cfg["catalog"]
        require(type(self.catalog) is dict)
        for pkg, alias in self.catalog.items():
            text(pkg, r"[A-Za-z0-9][A-Za-z0-9_.-]*", 180)
            fields(alias, "appRef boundary", "units")
            require(ref(alias["appRef"]) and alias["boundary"] in BOUNDARIES)
            for unit in array(alias.get("units", []), 64):
                text(unit, r"[a-zA-Z0-9_-]+\.(?:service|timer|socket)")
        self.ci = cfg.get("buildManifest")
        if self.ci is not None:
            require(self.host == "host-dev" and self.ci["appRef"] == "ci")
            checked = manifest(self.ci)
            require(all(item["level"] == "L1" and item["boundary"] == "build"
                        for item in checked.values()))
        self.apps = index(array(cfg["installations"], 1024), "installationRef")
        self.packages = {}
        self.slots = {}
        self.mappings = {}
        for app in self.apps.values():
            fields(app, "installationRef package generation version artifactDigest manifest "
                   "manifestDigest boundary mode registrations", "packageDigest")
            pkg = text(app["package"], r"[A-Za-z0-9][A-Za-z0-9_.-]*", 180)
            require(pkg not in self.packages and app["boundary"] in BOUNDARIES)
            self.packages[pkg] = app
            require(app["mode"] in {"managed", "shadow"})
            integer(app["generation"])
            text(app["version"], r"[A-Za-z0-9._+-]+", 64)
            text(app["artifactDigest"], HEX)
            if not self.fixture and app["registrations"]:
                text(app["packageDigest"], HEX)
                from .native import PACKAGES
                require(PACKAGES.get(app["manifest"]["appRef"]) == pkg)
            spec = app["manifest"]
            require(app["manifestDigest"] == digest(spec))
            allowed = manifest(spec)
            if pkg in self.catalog:
                require(self.catalog[pkg]["appRef"] == spec["appRef"])
            self._register(app, spec, allowed)
        self.fingerprint = digest(cfg)

    def _register(self, app, spec, allowed):
        install = app["installationRef"]
        mapping = {"apiVersion": VERSION, "kind": "EgressInstallation",
                   "hostRef": self.host, "appRef": spec["appRef"],
                   "manifestRevision": spec["manifestRevision"],
                   "installationRef": install, "generation": app["generation"],
                   "mode": app["mode"], "purposes": [], "endpoints": {}}
        for registration in array(app["registrations"], 128):
            fields(registration, "serviceRef purposeRef profiles profileRef managed file "
                   "lease variables", "guardDigest")
            service, purpose = ref(registration["serviceRef"]), ref(registration["purposeRef"])
            key = (install, service, purpose)
            require((service, purpose) in allowed and key not in self.slots)
            item = allowed[(service, purpose)]
            require(item["level"] in {"L2", "L3"} and item["boundary"] == "runtime")
            for flag in ("file", "managed", "lease"):
                require(type(registration[flag]) is bool)
            if registration["managed"]:
                require(app["mode"] == "managed")
            if item["level"] == "L3":
                require(registration["file"])
            if registration["lease"]:
                require(self.fixture and item["level"] == "L3")
            for variable in array(registration["variables"], 8):
                require(variable in PROXY_NAMES)
            profiles = {}
            for name in array(registration["profiles"], 8, 1):
                require(ref(name) in item["profiles"] and name in self.profiles
                        and name not in profiles and name not in RESERVED)
                ep = self.profiles[name]
                endpoint = ep["endpointRef"]
                require(not ep["protected"] and ep["identity"] != "unknown")
                require(set(item["families"]) <= set(ep["families"])
                        and set(item["protocols"]) <= set(ep["protocols"]))
                profiles[name] = endpoint
                if registration["file"]:
                    url = ep["url"]
                    if not self.fixture and app["package"] == "net.rainierlab.lcbackup":
                        require(name == "shared-rules" and ep["upstreamPort"] == 7890)
                        url = "http://127.0.0.1:7890"
                    mapping["endpoints"][endpoint] = url
            require(registration["profileRef"] in profiles)
            if registration["file"]:
                mapping["purposes"].append({"serviceRef": service, "purposeRef": purpose,
                                            "profiles": profiles})
            self.slots[key] = (item, registration)
        self.mappings[install] = mapping

    def binding(self, key, profile, revision, until=None):
        item, slot = self.slots[key]
        require(profile in slot["profiles"], "CAPABILITY_MISSING")
        install, service, purpose = key
        return dict(apiVersion=VERSION, kind="EgressBinding", serviceRef=service,
                    purposeRef=purpose, **pick(self.mappings[install], APP_IDENTITY),
                    **pick(item, TRANSPORT), bindingRevision=integer(revision),
                    profileRef=profile, endpointRef=self.profiles[profile]["endpointRef"],
                    validUntil=until)

    def location(self, key):
        installation, service, purpose = key
        return self.root / "exports" / installation / "bindings" / service / (purpose + ".json")

    def validate_file(self, key, expected):
        if not self.slots[key][1]["file"]:
            return
        path = self.location(key)
        directory(path.parent, private=False)
        install = self.root / "exports" / key[0] / "installation.json"
        for file, desired in ((install, self.mappings[key[0]]), (path, expected)):
            mode = file.lstat()
            require(mode.st_uid == os.geteuid() and not mode.st_mode & 0o222
                    and canonical(load(file, 65536)) == canonical(desired), "EXTERNAL_DRIFT")


def stamp(reg, key):
    if not reg.slots[key][1]["file"]:
        return None
    info = reg.location(key).lstat()
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
