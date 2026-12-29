"""Inventory v1 extension. Descriptive only: no inferred ownership or routing."""
import datetime
import re

from .common import digest, epoch, ref, require
from .registry import PROXY_NAMES, pick


DEPLOYMENTS = {"RUNNING", "PAUSED", "STOPPED", "STOPPING", "STARTING", "ERROR",
               "FAILED", "INSTALLING", "UPDATING", "UNINSTALLING", "UNKNOWN"}
CONTAINER = {"running", "paused", "restarting", "removing", "exited", "dead", "created", "unknown"}
KINDS = {"docker", "docker-lzc", "platform-shell", "host-unit"}
ACTIVE = {"active", "reloading", "inactive", "failed", "activating", "deactivating", "unknown"}
SUB = {"running", "exited", "dead", "failed", "start", "stop", "auto-restart", "unknown"}
MONITOR = "cloud.lazycat.app.rainiermonitor"
MONITOR_UNITS = {"rainier-monitor-" + k + ".service" for k in ("api", "collector", "observer", "proxy")}
# Only a declaration hint. Never parse a value, expand variables or export source text.
_PROXY = re.compile(
    rb"""^[ \t]*(?:-[ \t]+)?['"]?(?:""" + b"|".join(k.encode() for k in sorted(PROXY_NAMES))
    + rb""")['"]?[ \t]*(?:=|:)[ \t]*[^ \t#\r\n]""", re.M)


def proxy_hint(raw):
    return bool(_PROXY.search(raw))


def status_rows(output):
    lines = [line.split() for line in re.sub(r"\033\[[0-9;]*m", "", output).splitlines() if line.strip()]
    require(lines and lines[0][0] == "ID")
    result = {}
    for fields in lines[1:]:
        require(fields[0] not in result)
        result[fields[0]] = fields[1] if len(fields) > 1 and fields[1] in DEPLOYMENTS else None
    return result


def deployment(host, deploy, status):
    return {"deployRef": "dep-" + digest([host, deploy])[:24], "rawStatus": status}


def timestamp(value):
    """UTC only. Docker uses year one as a sentinel, not an observed transition."""
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)", value):
        return None
    try:
        when = datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
    except (OverflowError, ValueError):
        return None
    return when.strftime("%Y-%m-%dT%H:%M:%SZ") if when.year >= 1970 else None


def container(row, kind):
    state = row["State.Status"]
    item = {"kind": kind, "rawState": state if state in CONTAINER else "unknown"}
    for source, name in (("StartedAt", "startedAt"), ("FinishedAt", "finishedAt")):
        value = timestamp(row["State." + source])
        if value:
            item[name] = value
    return item


def eligible(seen, row):
    return (seen.get("packagePresent") is True
            and [d["rawStatus"] for d in seen.get("deploymentStatus", [])] == ["RUNNING"]
            and row.get("kind") in {"docker", "docker-lzc"} and row.get("rawState") == "running")


def instance(row, extended, now):
    result = pick(row, ("instanceRef", "serviceRef", "state"))
    if extended:
        require(row.get("kind") in KINDS)
        if row["serviceRef"] in ("platform-shell", "host-unit"):
            require(row["kind"] == row["serviceRef"])
        result["kind"] = row["kind"]
        if "rawState" in row:
            require(row["rawState"] in CONTAINER)
            if row["kind"] in {"docker", "docker-lzc"} and row["state"] == "running":
                require(row["rawState"] in {"running", "unknown"})
            result["rawState"] = row["rawState"]
        for key in ("startedAt", "finishedAt"):
            if key in row:
                require(row[key] and timestamp(row[key]) == row[key])
                if epoch(row[key]) <= now + 60:
                    result[key] = row[key]
    return result


def details(sources, instances, seen=None):
    known = all(sources[k] == "ok" for k in ("docker", "docker-lzc", "namespaces"))
    known = known and all("kind" in row for row in instances)
    count = sum(row.get("kind") in {"docker", "docker-lzc"} and row["state"] == "running"
                for row in instances) if known else None
    info = {"deployments": [], "history": "none", "hostUnits": [],
            "packagePresent": None, "containerCount": count}
    if seen is None:
        return info
    if sources["packages"] == "ok":
        info["packagePresent"] = seen.get("packagePresent")
        require(info["packagePresent"] is None or type(info["packagePresent"]) is bool)
        for row in sorted(seen.get("deploymentStatus", []), key=lambda x: x["deployRef"]):
            require(row["rawStatus"] is None or row["rawStatus"] in DEPLOYMENTS)
            info["deployments"].append({"deployRef": ref(row["deployRef"]), "rawStatus": row["rawStatus"]})
    for row in sorted(seen.get("hostUnits", []), key=lambda x: x["unitRef"]):
        require(row["active"] in ACTIVE and row["sub"] in SUB)
        info["hostUnits"].append(dict(unitRef=ref(row["unitRef"]), active=row["active"], sub=row["sub"]))
    for key, ident in (("deployments", "deployRef"), ("hostUnits", "unitRef")):
        require(len(info[key]) == len({r[ident] for r in info[key]}) <= 256)
    if not known or sources["compose"] != "ok" or sources["packages"] != "ok":
        info["history"] = "unknown"
    elif count == 0 and not any(
            u["active"] == "active" and u["sub"] == "running" for u in info["hostUnits"]):
        if seen.get("composeProxy"):
            info["history"] = "compose"
        elif seen.get("dormant"):
            info["history"] = "deployed"
    return info
