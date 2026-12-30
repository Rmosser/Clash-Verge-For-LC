"""Bounded, read-only LazyCat observations. Nothing passed in from a remote command."""
import hashlib
import json
import os
from pathlib import Path
import stat
import re
import subprocess
import time

from . import observations as obs
from .common import write, HEX, SOURCES, Rejected, decode, digest, load, read, ref, require, text
from .registry import PROXY_NAMES, variables, url_parts

PKGM = Path("/lzcsys/data/system/pkgm")
OVERLAY = Path("/var/lib/mihomo/verge/system-overlay.json")
LPK = "/lzcsys/bin/lpk-manager"
LZC = "/lzcsys/bin/lzc-docker"
SYSTEMCTL = "/usr/bin/systemctl"
USER_ENV = {"PATH": "/usr/bin:/bin:/lzcsys/bin", "HOME": "/root", "LANG": "C.UTF-8",
            "XDG_RUNTIME_DIR": "/run/user/0", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/0/bus"}
BAD = (OSError, ValueError, KeyError, TypeError, Rejected, subprocess.SubprocessError, IndexError)
ID = r"[A-Za-z0-9][A-Za-z0-9._-]*"
VERSION = re.compile(r"""^version:\s*['"]?([A-Za-z0-9._+-]{1,64})['"]?\s*(?:#.*)?$""", re.M)
ATTRS = ("Id", "State.Pid", "State.Running", "State.StartedAt", "Config.Labels", "Config.Env",
         "Mounts", "HostConfig.NetworkMode", "Image", "State.Status", "State.FinishedAt")
FORMAT = "\t".join("{{json ." + k + "}}" for k in ATTRS)


def run(*argv, limit=4 * 1024 * 1024):
    # Pipe caps protect against unexpectedly large local sources. No shell.
    import selectors
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=USER_ENV) as proc:
        try:
            expires = time.monotonic() + 8
            data = bytearray()
            with selectors.DefaultSelector() as poll:
                poll.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    require(poll.select(max(0, expires - time.monotonic())))
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    require(len(data) <= limit and time.monotonic() < expires)
            require(proc.wait(timeout=2) == 0)
            return data.decode("utf8")
        finally:
            if proc.poll() is None:
                proc.kill()


def package_identity(folder):
    """Same digest for staged LPK metadata and installed metadata. Never read content/ or deploy_params."""
    fingerprints = {}
    versions = set()
    for name in ("manifest.yml", "package.yml", "images.lock", "compose.override.yml"):
        path = folder / name
        if not os.path.lexists(path):
            continue
        raw = read(path, 1048576)
        fingerprints[name] = hashlib.sha256(raw).hexdigest()
        if name in {"manifest.yml", "package.yml"}:
            versions.update(VERSION.findall(raw.decode()))
    require("manifest.yml" in fingerprints and len(versions) <= 1)
    return next(iter(versions), None), digest(fingerprints)


def deployments(base, status, prior=None):
    current = set(obs.status_rows(status))
    seen = set()
    result = {}
    dormant = 0
    for n, path in enumerate((base / "deploy.db").glob("??/*")):
        require(n < 4096 and not path.parent.is_symlink())
        raw = read(path, 65536)
        end = int.from_bytes(raw[:2], "big") + 2
        require(2 < end < len(raw))
        obj = decode(raw[end:])
        deploy = text(obj["deploy_id"], ID, 180)
        package = text(obj["pkg_id"], ID, 180)
        require(deploy not in seen)
        seen.add(deploy)
        if deploy in current:
            result[deploy] = package
        else:
            dormant += 1
            if prior is not None:
                prior[deploy] = package
    require(result.keys() == current)
    return result, dormant


def package_matches(reg, app, path):
    """Hash exact on-device LPK once per file identity; never hash bulk archives every tick."""
    cache = reg.root / ("verified-" + app["installationRef"] + ".json")
    def stamp(info):
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                info.st_uid == os.geteuid() and 0 < info.st_size <= 4 * 1024 ** 3)
        return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    current = stamp(path.lstat())
    if cache.exists():
        record = load(cache, 4096, private=True)
        if record["stamp"] == current and record["digest"] == app["packageDigest"]:
            return True
    checksum = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        require(stamp(os.fstat(stream.fileno())) == current)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    require(current == stamp(path.lstat()))
    if checksum.hexdigest() != app["packageDigest"]:
        return False
    write(cache, {"stamp": current, "digest": checksum.hexdigest()})
    return True


def packages(reg, facts, base, call):
    rows = [line.strip() for line in call(LPK, "list").splitlines() if line.strip()]
    require(rows and rows[0] == "Installed apps:")
    result = {}
    for line in rows[1:]:
        require(line.startswith("- "))
        package = text(line[2:], ID, 180)
        require(package not in result)
        version, checksum = package_identity(base / "apps" / package / "pkg")
        app = reg.packages.get(package)
        if app and app.get("packageDigest") and app["artifactDigest"] == checksum:
            if not package_matches(reg, app, base / "lpks" / (package + ".lpk")):
                checksum = None
        result[package] = dict(package=package, packagePresent=True, version=version, artifactDigest=checksum,
                               deployments=0, instances=[])
    status = call(LPK, "status")
    states = obs.status_rows(status)
    prior = {}
    mapping, stale = deployments(base, status, prior)
    require(set(mapping.values()) <= set(result))
    facts["local"]["staleDeployments"] = stale
    for deploy, package in sorted(mapping.items()):
        row = result[package]
        row["deployments"] += 1
        if reg.inventory_facts:
            require(row["deployments"] <= 256)
            row.setdefault("deploymentStatus", []).append(obs.deployment(reg.host, deploy, states[deploy]))
    if reg.inventory_facts:
        for deploy, package in sorted(prior.items()):
            # Never synthesize a live package or grant from dormant deployment metadata.
            if package in result or package in reg.catalog:
                old = result.setdefault(package, dict(package=package, version=None, artifactDigest=None,
                                                       deployments=0, instances=[], packagePresent=False))
                old["dormant"] = True
        facts["prior"] = prior
    facts["installations"] = list(result.values())
    facts["sources"]["packages"] = "ok"
    return mapping, result


def mounts(reg, install, env, rows):
    mapping = reg.mappings[install]
    if not all(env.get(k) == v for k, v in variables(mapping).items()):
        return False
    root = str(reg.root)
    expected = {"/run/net003": (f"{root}/exports/{install}", False),
                "/run/net003/spool": (f"{root}/spools/{install}", True)}
    for mount in rows:
        dest, source = mount["Destination"], mount["Source"]
        if dest in expected:
            if (mount["Type"] != "bind" or (source, mount["RW"]) != expected.pop(dest)
                    or mount.get("Propagation", "rprivate") not in ("", "rprivate")):
                return False
        elif (dest.startswith("/run/net003/") or dest == "/run"
              or source.startswith(root + "/") or root.startswith(source.rstrip("/") + "/")
              or source == root):
            return False
    return not expected


def validate_runtime(reg, package, service, cid, row, call):
    """Only trusted installation+image/service pairs can run a fixed local readback."""
    from .native import readback
    app = reg.packages[package]
    install = app["installationRef"]
    names = {key[2]: binding for key, binding in reg.slots.items() if key[:2] == (install, service)}
    env = {}
    for pair in row["Config.Env"] or ():
        key, _, value = pair.partition("=")
        if key in PROXY_NAMES or key.startswith("NET003_"):
            require(key not in env)
            env[key] = value
    allowed = {ep["url"]: name for name, ep in reg.endpoints.items()}
    current = {k: allowed.get(v) for k, v in env.items() if k in PROXY_NAMES}
    trusted = mounts(reg, install, env, row["Mounts"])
    if not names or reg.fixture:
        return trusted, current, {}
    if any(spec["file"] for _, spec in names.values()) and not trusted:
        return False, current, {}
    if package == "net.rainierlab.lcbackup":
        require(row["HostConfig.NetworkMode"] == "host")
    checks = readback(reg, app, service, cid, names, call)
    return trusted, current, checks


def engine(reg, facts, base, manifest, packages_by_id, binary, call):
    ids = call(binary, "ps", "-aq", "--no-trunc").split()
    require(len(ids) == len(set(ids)) <= 4096)
    for cid in ids:
        text(cid, HEX)
    unowned = 0
    source = "docker-lzc" if binary == LZC else "docker"
    stats = facts["local"]
    for start in range(0, len(ids), 16):
        batch = ids[start:start + 16]
        data = call(binary, "inspect", "--format", FORMAT, *batch)
        rows = data.splitlines()
        require(len(rows) == len(batch))
        for cid, line in zip(batch, rows):
            row = dict(zip(ATTRS, map(json.loads, line.split("\t")), strict=True))
            require(row["Id"] == cid)
            labels = row["Config.Labels"] or {}
            if row["State.Running"]:
                pid = row["State.Pid"]
                require(type(pid) is int and pid > 1)
                proc = Path("/proc") / str(pid)
                try:
                    ns = (proc / "ns/net").stat().st_ino
                    stats["netns"].add(ns)
                    argv = read(proc / "cmdline", 256 * 1024)
                    stats["proxyFlags"] += int(bool(re.search(rb"--(?:https?-)?proxy\b", argv)))
                except BAD:
                    facts["sources"]["namespaces"] = "failed"
            stats["proxyEnv"] += int(any(item.partition("=")[0] in PROXY_NAMES
                                        for item in row["Config.Env"] or ()))
            state = "running" if row["State.Running"] else "stopped"
            if reg.inventory_facts and row["State.Running"] and row["State.Status"] != "running":
                # In particular, paused and restarting are not serving instances.
                state = "unknown"
            deploy = labels.get("lzcapp.app-id")
            package = manifest.get(deploy)
            if (binary != LZC or not package or labels.get("com.docker.compose.project.working_dir")
                    != str(base / "run" / deploy)):
                unowned += 1
                facts["unowned"].append(dict(
                    instanceRef="ctr-" + digest([reg.host, binary, cid, row["State.StartedAt"]])[:24],
                    serviceRef=source, state=state, **obs.container(row, source)))
                continue
            entry = packages_by_id[package]
            service = labels.get("com.docker.compose.service") or "platform"
            app = reg.packages.get(package)
            # Unknown service labels are opaque: a service label may be user supplied.
            trusted_service = (app and service in {p["serviceRef"] for p in app["manifest"]["purposes"]})
            if service == "app":
                service = "platform-shell"
            elif not trusted_service:
                service = "svc-" + digest([package, service])[:16]
            ident = "ctr-" + digest([reg.host, binary, cid, row["State.StartedAt"]])[:24]
            instance = dict(instanceRef=ident, serviceRef=ref(service),
                            state=state, **obs.container(row, "platform-shell" if service == "platform-shell" else source))
            if state == "running" and trusted_service and entry["deployments"] == 1 and (
                    app["artifactDigest"] == entry["artifactDigest"] and entry["version"] == app["version"]):
                try:
                    if reg.deployment_facts:
                        instance["deploymentState"] = obs.deployment_state(reg, app, service, row["Config.Env"])
                    ok, env, checks = validate_runtime(reg, package, service, cid, row, call)
                    # Local only. A registration-only approval cannot span a restart,
                    # image replacement or change to the owner's native environment.
                    stable = [pair for pair in row["Config.Env"] or ()
                              if pair.partition("=")[0] in PROXY_NAMES or
                              pair.partition("=")[0] in {"NO_PROXY", "no_proxy"} or
                              pair.startswith("NET003_")]
                    runtime = digest([ident, row["State.Pid"], row["Image"], row["HostConfig.NetworkMode"],
                                      sorted(stable), sorted(row["Mounts"], key=lambda entry: entry["Destination"])])
                    instance.update(trustedMount=ok, environment=env, readback=checks,
                                    runtimeDigest=runtime)
                    facts["starts"][ident] = row["State.StartedAt"]
                    if ok and app["manifest"]["appRef"] == "assetizer" and service == "worker":
                        facts["guardWorkers"].append(cid)
                except BAD:
                    instance["trustedMount"] = False
                    facts["local"]["unverified"] += 1
            entry["instances"].append(instance)
    stats[source] = {"total": len(ids), "unowned": unowned}


def services(facts, call, reg):
    for item, command in (("systemd", "list-units"), ("timers", "list-timers")):
        try:
            for scope, extra in (("system", []), ("user", ["--user"])):
                response = call(SYSTEMCTL, *extra, command, "--all", "--plain", "--no-legend",
                                "--no-pager", *([] if item == "timers" else ["--type=service"]))
                lines = [r.split() for r in response.splitlines() if r.strip()]
                facts["local"][scope + "-" + item] = len(lines)
                if scope == "user" and item == "systemd":
                    names = obs.MONITOR_UNITS
                    catalog = reg.catalog.get(obs.MONITOR, {})
                    monitor = next((row for row in facts["installations"] if row["package"] == obs.MONITOR), None)
                    facts["local"]["unattributedMonitor"] = sum(1 for r in lines if r[0] in names)
                    for r in lines:
                        if r[0] in names:
                            ident = "unit-" + digest([facts["bootRef"], r[0]])[:24]
                            require(len(r) >= 4)
                            facts["unowned"].append(dict(instanceRef=ident, kind="host-unit",
                                                         serviceRef="host-unit",
                                                         state="running" if r[2:4] == ["active", "running"] else "unknown"))
                            if (reg.inventory_facts and monitor is not None and catalog.get("appRef") == "rainiermonitor"
                                    and catalog.get("boundary") == "measurement" and r[0] in catalog.get("units", [])):
                                # A catalog hint does not authorize this unit or turn it into a container.
                                monitor.setdefault("hostUnits", []).append(dict(
                                    unitRef=ident, active=r[2] if r[2] in obs.ACTIVE else "unknown",
                                    sub=r[3] if r[3] in obs.SUB else "unknown"))
            facts["sources"][item] = "ok"
        except BAD:
            facts["sources"][item] = "failed"


def bridge_checks(reg, facts, call, overlay=OVERLAY):
    lines = call("/usr/bin/ss", "-Hltpn").splitlines()
    sockets = {line.split()[3]: line for line in lines}
    facts["sources"]["listeners"] = "ok"
    pinned = load(overlay).get("lzc-pinned-listeners", [])
    for name, endpoint in reg.endpoints.items():
        host, port = url_parts(endpoint["url"])
        upstream = endpoint["upstreamPort"]
        unit = {7890: "mihomo-container-proxy", 7896: "mihomo-container-proxy-pinned",
                7897: "assetizer-fast"}[upstream]
        if upstream != 7890:
            matches = [row for row in pinned if row["port"] == upstream]
            if len(matches) != 1 or digest(matches[0]) != endpoint["pinDigest"]:
                continue
        kernel = f"127.0.0.1:{upstream}"
        if '"mihomo"' not in sockets.get(kernel, ""):
            continue
        scope = "loopback"
        if not host.is_loopback:
            bridge = sockets.get(f"{host}:{port}", "")
            if not any(tag in bridge for tag in ('"systemd-socket-', '"systemd"')):
                continue
            extra = ["--user"] if upstream == 7897 else []
            unit_exec = call(SYSTEMCTL, *extra, "show", unit + ".service", "-p", "ExecStart", "--value")
            listen = call(SYSTEMCTL, *extra, "show", unit + ".socket", "-p", "Listen", "--value")
            if (f"{host}:{port} (Stream)" not in listen or
                    not re.search(r"argv\[\]=/(usr/)?lib/systemd/systemd-socket-proxyd "
                                  r"--connections-max=\d+ " + re.escape(kernel) + r" ;", unit_exec)):
                continue
            scope = "user" if extra else "system"
        facts["endpointStatus"][name] = {"healthy": True}
        if reg.deployment_facts and (not host.is_loopback or (str(host), port) == ("127.0.0.1", upstream)):
            facts["endpointStatus"][name]["bridgeScope"] = scope
        if getattr(reg, "root", None) and os.path.lexists(reg.root / "proof.json"):
            from .proof import observed
            proof = observed(reg, name)
            if proof:
                facts["endpointStatus"][name]["exit"] = proof
    facts["sources"]["bridges"] = "ok"


def collect(reg, *, call=run, base=PKGM, overlay=OVERLAY):
    require(not reg.fixture)
    boot = read(Path("/proc/sys/kernel/random/boot_id"), 128).strip().decode()
    facts = {"bootRef": "boot-" + digest([reg.host, boot])[:24],
             "sources": dict.fromkeys(SOURCES, "failed"), "installations": [], "endpointStatus": {},
             "guardWorkers": [], "unowned": [], "starts": {}, "local": dict(unverified=0, proxyEnv=0, proxyFlags=0, netns=set(), historicalCompose=0)}
    manifest, installed = {}, {}
    try:
        manifest, installed = packages(reg, facts, base, call)
        for deploy, pkg in {**facts.get("prior", {}), **manifest}.items():
            path = base / "run" / deploy / "docker-compose.yml"
            if os.path.lexists(path):
                require(path.resolve(strict=True) == path)
                facts["local"]["historicalCompose"] += 1
                raw = read(path, 4 * 1024 * 1024)
                if reg.inventory_facts and pkg in installed and obs.proxy_hint(raw):
                    installed[pkg]["composeProxy"] = True
        facts["sources"]["compose"] = "ok"
    except BAD:
        pass
    services(facts, call, reg)
    facts["sources"]["namespaces"] = "ok"
    for source, command in (("docker", "/usr/bin/docker"), ("docker-lzc", LZC)):
        try:
            engine(reg, facts, base, manifest, installed, command, call)
            facts["sources"][source] = "ok" if source in facts["local"] else "failed"
        except BAD:
            facts["sources"][source] = facts["sources"]["namespaces"] = "failed"
    facts["local"]["netns"] = len(facts["local"]["netns"])
    try:
        bridge_checks(reg, facts, call, overlay)
    except BAD:
        facts["sources"]["bridges"] = "failed"
    return facts
