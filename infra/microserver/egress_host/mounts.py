"""Maintenance-time administrator overlays. Not callable from a host task."""
import hashlib
import os

from .common import canonical, digest, directory, read, ref, require, sync_dir, write
from .discovery import PKGM
from .native import PACKAGES
from .registry import variables

# v1.3.8 admin overrides *replace* package overrides. Preserve exactly these
# reviewed existing service settings; never accept unreviewed privileges.
BASES = {
    "stackmemo": (b"services:\n  server:\n    restart: unless-stopped\n",
                  {"server": {"restart": "unless-stopped"}}),
    "lcbackup": (b"services:\n  agent:\n    cap_add:\n      - SYS_ADMIN\n"
                 b"    volumes:\n      - /lzcsys/data:/lzcsys/data\n",
                 {"agent": {"cap_add": ["SYS_ADMIN"], "volumes": ["/lzcsys/data:/lzcsys/data"]}}),
}
SERVICES = {"stackmemo": {"server"}, "lcbackup": {"agent"}, "assetizer": {"worker", "web"},
            "subhub": {"web"}, "substack2notion": {"web"}}


def render(reg, install, anchor):
    """Build from a fixed service allowlist. Existing admin overrides are never merged."""
    import copy
    app = reg.apps[ref(install)]
    mapping = reg.mappings[install]
    alias = mapping["appRef"]
    require(alias in SERVICES and PACKAGES[alias] == app["package"] and mapping["mode"] == "managed")
    services = {item["serviceRef"] for item in mapping["purposes"]}
    require(services == SERVICES[alias])
    known, existing = BASES.get(alias, (b"", {}))
    require(anchor == known, "EXTERNAL_DRIFT")
    result = copy.deepcopy(existing)
    exported = reg.root / "exports" / install
    spool = reg.root / "spools" / install
    directory(exported, private=False)
    directory(spool)
    require(not any((exported / "spool").iterdir()))
    for service in sorted(services):
        row = result.setdefault(service, {})
        env = variables(mapping)
        if alias == "assetizer":
            env["ASSETIZER_MEDIA_PROXY"] = reg.profiles["media-fast"]["url"]
            if any(p["serviceRef"] == service and "shared-rules" in p["profiles"] for p in mapping["purposes"]):
                env["ASSETIZER_SHARED_PROXY"] = reg.profiles["shared-rules"]["url"]
        row["environment"] = env
        row.setdefault("volumes", []).extend([f"{exported}:/run/net003:ro", f"{spool}:/run/net003/spool:rw"])
    return canonical({"services": result}) + b"\n"


def file_identity(path):
    mode = path.lstat()
    return [mode.st_dev, mode.st_ino, mode.st_ctime_ns]


def change(reg, state, install, action, base=PKGM):
    app = reg.apps[ref(install)]
    require(action in {"plan", "mount", "unmount"} and not state.pending("receipt"))
    require(not list(state.rows("prepared")) and not list(state.rows("intent")))
    package = app["package"]
    previous = state.get("mount", install)
    folder = base / "override"
    if not os.path.lexists(folder) and action == "mount":
        directory(base, private=False)
        folder.mkdir(mode=0o700)
        sync_dir(base)
    if os.path.lexists(folder):
        directory(folder, private=False)
    path = folder / (package + ".override.yml")
    path_key = digest(str(path))
    if action == "unmount":
        require(previous and previous["path"] == path_key and previous["stamp"] == file_identity(path)
                and previous["sha256"] == hashlib.sha256(read(path, 65536, private=True)).hexdigest(),
                "EXTERNAL_DRIFT")
        path.unlink()
        sync_dir(folder)
        with state.db:
            state.put("retired", install, previous)
            state.db.execute("DELETE FROM entries WHERE kind='mount' AND k=?", (install,))
        return {"removed": True}
    require(not os.path.lexists(path) and not previous, "EXTERNAL_DRIFT")
    anchor = base / "apps" / package / "pkg" / "compose.override.yml"
    original = read(anchor, 65536) if os.path.lexists(anchor) else b""
    raw = render(reg, install, original)
    for key in reg.slots:
        if key[0] == install:
            reg.validate_file(key, state.current(key)["binding"])
    plan = {"sha256": hashlib.sha256(raw).hexdigest(), "path": path_key,
            "previous": "absent", "packageOverride": hashlib.sha256(original).hexdigest()}
    if action == "mount":
        # Snapshot the original bytes locally (never output); no replace mode.
        with state.db:
            state.put("mount-backup", install, dict(plan, packageBytes=original.hex()))
        write(path, raw, create=True)
        require(read(path, 65536, private=True) == raw)
        with state.db:
            state.put("mount", install, dict(plan, stamp=file_identity(path)))
    return {"installationRef": install, "installed": action == "mount", "digest": plan["sha256"]}
