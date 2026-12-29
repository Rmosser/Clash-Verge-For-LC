"""Offline-only pinned-listener preview. No action in the wire protocol reaches this module."""
import copy
from pathlib import Path
import subprocess

from .common import digest, fields, integer, load, ref, require, write


def preview(api, overlay, verge, declaration, available, reserved, profile):
    """Use a revision-bound operator catalog rather than accepting a port, proxy or URL by RPC."""
    fields(declaration, "expected catalog listenerRef remove")
    require(digest(overlay) == declaration["expected"], "STALE_REVISION")
    name = ref(declaration["listenerRef"])
    require(type(declaration["remove"]) is bool and name in declaration["catalog"])
    candidate = declaration["catalog"][name]
    fields(candidate, "port proxy")
    require(candidate["proxy"] in available)
    port = integer(candidate["port"], 1024, 65535)
    require(port not in reserved, "SHARED_IMPACT")
    key = api.PINNED_LISTENERS_KEY
    old = overlay.get(key, [])
    blocked = api.pinned_listener_reserved_ports(overlay, verge)
    api.normalize_pinned_listeners(old, blocked)
    entry = dict(candidate, name=name)
    updated = copy.deepcopy(overlay)
    if declaration["remove"]:
        require(old.count(entry) == 1, "EXTERNAL_DRIFT")
        rows = [i for i in old if i != entry]
    else:
        require(all(item["name"] != name and item["port"] != port for item in old), "SHARED_IMPACT")
        rows = old + [entry]
    if rows:
        updated[key] = rows
    else:
        updated.pop(key, None)
    projected = api.normalize_pinned_listeners(rows, blocked)
    require(all(item["proxy"] in available for item in projected), "CAPABILITY_MISSING")
    rendered = api.merge_pinned_listeners(profile, projected)
    return updated, rendered


def kernel_check(tool, workspace, text):
    """Validate only inside a new, empty private scratch directory. Never start the kernel."""
    from .common import directory
    folder = directory(workspace)
    require(not any(folder.iterdir()))
    # Caller supplies a reviewed synthetic profile. No provider downloads, DNS or geo rules.
    require(all(prop not in text.lower() for prop in (
        "geo", "provider", "url:", "external-", "script:", "file:", "path:", "tun:", "dns:")))
    config = folder / "config.yaml"
    write(config, text.encode(), create=True)
    subprocess.run([str(Path(tool).resolve(strict=True)), "-d", str(folder), "-t", "-f", str(config)],
                   cwd=folder, env={"HOME": str(folder), "TMPDIR": str(folder)}, timeout=12,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def rehearse(folder, before, after, kernel_ok, simulated_start, simulated_restore):
    """Fault drill on a new file only. The overlay, unit, selection and bridge recover as a group."""
    from .common import directory
    folder = directory(folder)
    require(not any(folder.iterdir()))
    fields(before, "overlay bridge socket service selection")
    fields(after, "overlay bridge socket service selection")
    require(before["selection"] == after["selection"])
    backup, state = folder / "previous.json", folder / "simulation.json"
    write(backup, before, create=True)
    write(state, before, create=True)
    if not kernel_ok or load(state) != before or load(backup) != before:
        return "blocked"
    try:
        write(state, after)
        require(simulated_start and load(state) == after)
    except Exception:
        try:
            require(load(state) in (before, after) and load(backup) == before)
            write(state, load(backup))
            require(simulated_restore and load(state) == before)
        except Exception:
            return "recovery-required"
        return "rolled-back"
    return "verified-in-isolation"
