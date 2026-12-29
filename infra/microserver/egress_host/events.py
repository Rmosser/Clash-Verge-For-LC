"""Untrusted application spools. Accept typed, linked app evidence only, never commands."""
from itertools import islice
import os
import stat

from .common import (VERSION, Rejected, directory, digest, epoch, fields, index, integer,
                     load, ref, require, utc)
from .registry import pick, target

SCOPES = {"loaded": "installation", "echo": "path", "business": "task"}
OUTCOMES = {"succeeded": "ok", "failed": "failed", "timeout": "failed",
            "unknown": "unknown", "cancelled": "unknown"}


def convert(reg, state, view, install, path, now, starts=None):
    data = load(path, 4096)
    fields(data, "apiVersion kind eventRef hostRef installationRef generation appRef serviceRef "
           "purposeRef bindingRevision endpointRef observedAt type outcome family protocol", "job attemptRef")
    require(data["apiVersion"] == VERSION and data["kind"] == "EgressReport")
    require(data["eventRef"] + ".json" == path.name and data["hostRef"] == reg.host)
    ident = ref(data["eventRef"])
    key = target(data)
    require(key[0] == install and key in reg.slots)
    app = reg.mappings[install]
    require(integer(data["generation"]) == app["generation"] and data["appRef"] == app["appRef"])
    purpose, slot = reg.slots[key]
    require(slot["file"] and app["mode"] == "managed")
    kind = data["type"]
    require(kind in SCOPES and kind in purpose["proofs"]
            and data["outcome"] in {"ok", "failed", "unknown", "missing"})
    observed = epoch(data["observedAt"])
    require(now - 6 * 86400 < observed <= now + 60)
    require(data["family"] in purpose["families"] and data["protocol"] in purpose["protocols"])
    entry = index(view["installations"], "installationRef").get(install)
    require(entry and entry["manifestDigest"] == reg.apps[install]["manifestDigest"])
    instances = [i for i in entry["instances"]
                 if i["serviceRef"] == key[1] and i["state"] == "running"]
    require(len(instances) == 1)
    if starts is not None:
        started = starts.get(instances[0]["instanceRef"])
        require(started and observed >= epoch(started[:19] + "Z"))
    active = [p for p in entry["purposes"] if (p["serviceRef"], p["purposeRef"]) == key[1:]]
    require(len(active) == 1 and active[0]["binding"])
    known = state.current(key)
    revision = integer(data["bindingRevision"])
    if known["binding"]["bindingRevision"] != revision:
        known = state.get("history", "/".join(key) + "/" + str(revision))
    require(known and data["endpointRef"] == known["binding"]["endpointRef"])
    event = dict(pick(data, ("apiVersion", "hostRef", "installationRef", "serviceRef",
                             "purposeRef", "bindingRevision", "endpointRef", "observedAt",
                             "type", "outcome", "family", "protocol", "attemptRef")),
                 kind="EgressEvidence", source="app", scope=SCOPES[kind],
                 confidence="observed", instanceRef=instances[0]["instanceRef"],
                 validUntil=utc(observed + 600), bootRef=view["bootRef"],
                 inventoryDigest=view["inventoryDigest"], eventRef=ident)
    job = None
    if kind == "business":
        ref(data["attemptRef"])
        if "job" in data:
            job = fields(data["job"], "jobRef state durationMs gap")
            ref(job["jobRef"])
            require(OUTCOMES[job["state"]] == data["outcome"] and type(job["gap"]) is bool)
            if job["durationMs"] is not None:
                integer(job["durationMs"], lo=0)
            job = dict(job, eventRef=ident)
    else:
        require("attemptRef" not in data and "job" not in data)
    return event, job, digest(data)


def gather(reg, state, view, now, starts=None):
    boot = view["bootRef"]
    ack = []
    events, jobs = [], []
    gap = False
    if state.pending("evidence") >= 64:
        with state.db:
            state.put("flag", "overflow", {"at": now})
        return
    with state.db:
        gap = bool(state.get("flag", "overflow"))
        for name, mapping in sorted(reg.mappings.items()):
            if not mapping["purposes"]:
                continue
            try:
                spool = directory(reg.root / "spools" / name)
                with os.scandir(spool) as entries:
                    names = list(islice((e.name for e in entries if not e.name.startswith(".")), 257))
            except (OSError, Rejected):
                gap = True
                continue
            if len(names) > 256:
                gap = True
            for filename in sorted(names):
                if len(events) == 128:
                    break
                path = spool / filename
                try:
                    info = path.lstat()
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                    if filename == "gap":
                        require(info.st_size <= 128)
                        gap = True
                    else:
                        if not filename.endswith(".json"):
                            continue
                        event, job, d = convert(reg, state, view, name, path, now, starts)
                        ident = event["eventRef"]
                        prior = state.get("event", ident)
                        if prior:
                            require(prior["digest"] == d)
                        else:
                            if job:
                                ref_id = digest([target(event), event["bindingRevision"], job["jobRef"]])
                                require(not state.get("job", ref_id))
                                state.put("job", ref_id, {"at": now})
                                jobs.append(job)
                            event["seq"] = state.count(boot, "event")
                            events.append(event)
                            state.put("event", ident, {"digest": d})
                except (KeyError, TypeError, ValueError, OSError, Rejected):
                    gap = True
                    # Unknown files, symlinks and other objects are never removed.
                    continue
                ack.append((path, info))
        if gap or events:
            state.enqueue("evidence", {"events": events, "jobs": jobs, "gap": gap,
                                       "bootRef": boot, "seq": state.count(boot, "evidence"),
                                       "observedAt": utc(now)})
            state.db.execute("DELETE FROM entries WHERE kind='flag' AND k='overflow'")
    # Files are only removed after a durable journal commit. Never traverse an app symlink.
    for path, info in ack:
        try:
            actual = path.lstat()
            if ((actual.st_dev, actual.st_ino, actual.st_ctime_ns) ==
                    (info.st_dev, info.st_ino, info.st_ctime_ns)):
                path.unlink()
        except OSError:
            pass
