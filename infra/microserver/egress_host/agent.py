"""One timer pass. No server, no credentials in output, no dependence on an always-online hub."""
import time

from .actions import Executor, RELEASE
from .observations import eligible
from .common import HEX, digest, epoch, require, text, utc
from .events import gather
from .inventory import snapshot
from .wire import Client


def flush(state, client, stream, maximum=4):
    sent = 0
    while sent < maximum:
        row = state.first(stream)
        if not row:
            break
        client.exchange(stream.split("/")[0], row[1])
        state.ack(row[0])
        sent += 1
    return sent


def observe(reg, state, facts, client):
    now = int(time.time())
    boot = facts["bootRef"]
    # Never skip a pending update on transient failure. An old-boot, expired full
    # inventory can't be replayed into the current boot. Archive its digest and
    # count the gap explicitly before replacing it with the new full view.
    with state.db:
        for op in ("snapshot", "heartbeat"):
            row = state.first(op)
            if row and (row[1]["bootRef"] != boot or epoch(row[1]["observedAt"]) < now - 150):
                state.put("flag", "overflow", {"at": now})
                state.put("superseded", op, row[1])
                state.db.execute("DELETE FROM queue WHERE id=?", (row[0],))
    flush(state, client, "snapshot")
    flush(state, client, "heartbeat")
    with state.db:
        view = snapshot(reg, state, facts, now, state.count(boot, "snapshot"))
        state.enqueue("snapshot", view)
        state.enqueue("heartbeat", {"bootRef": boot, "seq": state.count(boot, "heartbeat"),
                                    "observedAt": utc(now), "healthy": view["complete"]})
    flush(state, client, "snapshot")
    flush(state, client, "heartbeat")
    state.discard_stale_evidence(int(time.time()))
    if view["complete"]:
        gather(reg, state, view, now, starts=facts.get("starts"))
    flush(state, client, "evidence")
    return view


def dispatch(reg, state, read_facts, args, client_factory=Client):
    def fresh():
        facts = read_facts()
        return snapshot(reg, state, facts, int(time.time()), 1)

    result = {"hostRef": reg.host, "generation": reg.generation,
              "pending": state.db.execute("SELECT count(*) FROM queue").fetchone()[0],
              "blocked": len(list(state.rows("blocked")))}
    if args.action == "status":
        return result
    owner = args.action == "owner"
    if owner:
        require(args.owner and args.maintenance and args.confirm, "AUTH_SCOPE")
        text(args.maintenance, RELEASE)
    else:
        require(not args.owner and not args.maintenance, "AUTH_SCOPE")
    state.prune(int(time.time()))
    scope = "owner" if owner else "executor"
    execution = owner or not args.observe
    client = client_factory(reg, scope, args.owner) if execution else None

    def native_check(key, binding):
        install, service, purpose = key
        app = reg.apps[install]
        after = read_facts()
        if not all(value == "ok" for value in after["sources"].values()):
            return False
        matching = [inst for inst in after["installations"]
                    if inst["package"] == app["package"] and inst["version"] == app["version"]
                    and inst["artifactDigest"] == app["artifactDigest"] and inst["deployments"] == 1]
        if len(matching) != 1:
            return False
        running = [row for row in matching[0]["instances"]
                   if row["serviceRef"] == service and row["state"] == "running"]
        if len(running) != 1:
            return False
        instance = running[0]
        if reg.inventory_facts and not eligible(matching[0], instance):
            return False
        slot = reg.slots[key][1]
        verified = (instance.get("readback", {}).get(purpose) is True and
                (not slot["file"] or instance.get("trustedMount") is True) and
                all(instance.get("environment", {}).get(var) == binding["endpointRef"]
                    for var in slot["variables"]))

        if not verified or not client.grant.get("registrationOnly"):
            return verified
        # Include boot and every service instance in the package. None of
        # these inputs may change between owner's preflight and readback.
        if not instance.get("runtimeDigest"):
            return False
        local = text(instance["runtimeDigest"], HEX)
        peers = sorted((row["instanceRef"], row["state"]) for row in matching[0]["instances"])
        return digest([after["bootRef"], peers, local, app["artifactDigest"]])

    machine = Executor(reg, state, fresh, owner_grant=client.grant if owner else None,
                       approved=args.maintenance, owner_verify=native_check)
    if execution:
        recovered = machine.recover()
        if owner and recovered is not None:
            result["receipt"] = recovered
        pending = state.pending(machine.stream)
        flush(state, client, machine.stream)
        if owner and pending:
            result["pending"] = state.pending(machine.stream)
            return result
        if not owner:
            require(not next(state.rows("prepared"), None), "OWNER_READBACK_REQUIRED")
    facts = read_facts()
    if not owner:
        observer = client_factory(reg, "observer")
        view = observe(reg, state, facts, observer)
        result.update(inventoryDigest=view["inventoryDigest"], complete=view["complete"],
                      installations=len(view["installations"]), sources=view["sources"])
        if not execution or not view["complete"] or state.pending("evidence"):
            result["pending"] = state.db.execute("SELECT count(*) FROM queue").fetchone()[0]
            return result
    command = client.exchange("maintenance" if owner else "poll", {"bootRef": facts["bootRef"]})
    if command is not None:
        result["receipt"] = machine.execute(command)
        flush(state, client, machine.stream)
        if not owner and result["receipt"]["phase"] in {"verified", "rolled-back"}:
            view = observe(reg, state, read_facts(), observer)
            result.update(inventoryDigest=view["inventoryDigest"], complete=view["complete"])
    result["pending"] = state.db.execute("SELECT count(*) FROM queue").fetchone()[0]
    return result
