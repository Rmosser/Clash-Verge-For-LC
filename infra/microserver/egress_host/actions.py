"""Crash-consistent, single-installation binding transaction; never calls Docker or a shell."""
import time
import os
import secrets

from .common import HEX, Rejected, canonical, digest, epoch, fields, require, text, utc, write, read, sync_dir
from .registry import index, target, stamp

RELEASE = r"rel-[0-9a-f]{32}"


def receipt(release, checksum, phase, now, reason=None, binding=None, elapsed=0):
    return {"releaseRef": release, "commandDigest": checksum, "phase": phase, "reason": reason,
            "bindingRevision": binding["bindingRevision"] if binding else 0,
            "bindingDigest": digest(binding) if binding else None,
            "elapsedMs": min(2147483647, max(0, elapsed)), "observedAt": utc(now)}


def safe_endpoint(snapshot, endpoint, fixed=False, seen=()):
    available = index(snapshot["endpoints"], "endpointRef")
    require(endpoint in available, "CAPABILITY_MISSING")
    require(endpoint not in seen, "POLICY_CONFLICT")
    entry = available[endpoint]
    require(not entry["protected"], "PROTECTED_PATH")
    if fixed or entry["identity"] == "fixed":
        require(entry["identity"] == "fixed" and
                entry.get("exit", {}).get("identityStatus") == "match", "IDENTITY_MISMATCH")
    require(entry["healthy"], "CAPABILITY_MISSING")
    for linked in entry["dependencies"]:
        safe_endpoint(snapshot, linked, False, seen + (endpoint,))


def require_fresh(snapshot, now):
    require(snapshot["complete"] and epoch(snapshot["observedAt"]) <= now <
            epoch(snapshot["validUntil"]), "EVIDENCE_STALE")


class Executor:
    def __init__(self, reg, state, inventory, *, owner_grant=None, approved=None,
                 clock=time.time, replace=write, owner_verify=None):
        self.reg, self.state = reg, state
        self.owner_verify = owner_verify
        self.inventory, self.clock, self.replace = inventory, clock, replace
        self.grant, self.approved = owner_grant, approved
        self.stream = "receipt" if not owner_grant else "attest/" + owner_grant["keyRef"]

    def _fence(self, tx):
        key = target(tx["after"])
        if self.reg.slots[key][0]["level"] != "L3":
            return
        path = self.reg.location(key).with_suffix(".pending")
        require(not os.path.lexists(path), "EXTERNAL_DRIFT")
        tx["fence"] = secrets.token_hex(16)
        # An intent carries no authority to replace. Reserve the transaction before
        # creating a fence; failed storage here leaves the previous binding intact.
        with self.state.db:
            self.state.put("intent", tx["releaseRef"], tx)
        write(path, tx["fence"].encode(), 0o400, create=True)

    def _unfence(self, record):
        tx, current = record["transaction"], record["current"]
        key = target(current)
        path = self.reg.location(key).with_suffix(".pending")
        self.reg.validate_file(key, current)
        require(stamp(self.reg, key) == tx["stamp"], "EXTERNAL_DRIFT")
        try:
            token = read(path, 32, private=True)
        except FileNotFoundError:
            pass  # after unlink, before fsync/SQLite cleanup
        else:
            require(token == tx["fence"].encode(), "EXTERNAL_DRIFT")
            path.unlink()
        sync_dir(path.parent)
        with self.state.db:
            self.state.db.execute("DELETE FROM entries WHERE kind='fence' AND k=?", (tx["releaseRef"],))

    def _end(self, result, tx=None):
        rid = result["releaseRef"]
        fence = None
        with self.state.db:
            self.state.put("terminal", rid, {"stream": self.stream, "receipt": result})
            self.state.enqueue(self.stream, result)
            if tx:
                self.state.db.execute("DELETE FROM entries WHERE kind IN ('intent','prepared') AND k=?", (rid,))
                if tx.get("fence") and result["phase"] != "recovery-required":
                    current = tx["before"] if result["phase"] == "blocked" else tx["after"]
                    fence = {"transaction": tx, "current": current}
                    self.state.put("fence", rid, fence)
                key = target(tx["after"])
                name = "/".join(key)
                if result["phase"] == "recovery-required":
                    self.state.put("blocked", name, tx)
                elif result["phase"] in {"verified", "rolled-back"}:
                    self.state.record(key, tx["after"], tx["managed"])
                    self.state.put("active", name, tx)
        if fence:
            self._unfence(fence)
        return result

    def _validate(self, command, now):
        extra = "owner restoreRef previousManaged targetManaged" if self.grant else ""
        fields(command, "releaseRef action bootRef inventoryDigest planDigest previousDigest "
               "expiresAt binding " + extra)
        text(command["planDigest"], HEX)
        require(0 < epoch(command["expiresAt"]) - now <= (900 if self.grant else 300),
                "STALE_REVISION")
        binding = command["binding"]
        key = target(binding)
        require(key in self.reg.slots, "AUTH_SCOPE")
        purpose, permission = self.reg.slots[key]
        require(not self.state.get("blocked", "/".join(key)), "EXTERNAL_DRIFT")
        saved = self.state.current(key)
        before = saved["binding"]
        managed = saved["managed"]
        require(saved["stamp"] == stamp(self.reg, key), "EXTERNAL_DRIFT")
        require(command["previousDigest"] == digest(before) and before["validUntil"] is None,
                "STALE_REVISION")
        if self.grant:
            from .provision import REGISTRATION
            require(self.grant.get("registrationOnly", False) is (key in REGISTRATION), "AUTH_SCOPE")
            require(command["action"] == "maintain" and purpose["level"] == "L2" and
                    target(self.grant) == key and self.grant["installationGeneration"] == before["generation"]
                    and self.grant["owner"] == command["owner"] == purpose["owner"]
                    and command["releaseRef"] == self.approved, "AUTH_SCOPE")
            require(command["previousManaged"] is managed and
                    type(command["targetManaged"]) is bool, "STALE_REVISION")
            # A native owner must confirm settings and drain locally. No automatic env edits.
            require(command["targetManaged"] or command["restoreRef"], "AUTH_SCOPE")
            require(binding["endpointRef"] == before["endpointRef"], "PREFLIGHT_FAILED")
            managed = command["targetManaged"]
        else:
            require(command["action"] in {"bind", "restore"} and managed
                    and purpose["level"] == "L3" and purpose["activate"] == "next-job",
                    "AUTH_SCOPE")
        until = binding["validUntil"]
        if until is not None:
            require(permission["lease"] and not self.grant and command["action"] == "bind" and
                    0 < epoch(until) - now <= 3600, "GUARD_REJECTED")
        expected = self.reg.binding(key, binding["profileRef"], before["bindingRevision"] + 1, until)
        require(canonical(expected) == canonical(binding), "POLICY_CONFLICT")
        if command["action"] == "restore" or command.get("restoreRef") is not None:
            last = self.state.get("active", "/".join(key))
            require(last and last["after"] == before and last["stamp"] == stamp(self.reg, key)
                    and (not self.grant or command["restoreRef"] == last["releaseRef"])
                    and last["previousManaged"] is managed
                    and dict(last["before"], bindingRevision=binding["bindingRevision"]) == binding,
                    "EXTERNAL_DRIFT")
        self.reg.validate_file(key, before)
        live = self.inventory()
        require_fresh(live, int(self.clock()))
        require(live["bootRef"] == command["bootRef"] and
                live["inventoryDigest"] == command["inventoryDigest"], "EVIDENCE_STALE")
        install = index(live["installations"], "installationRef").get(key[0])
        require(install and install["generation"] == before["generation"], "EXTERNAL_DRIFT")
        matching = [p for p in install["purposes"] if (p["serviceRef"], p["purposeRef"]) == key[1:]]
        require(len(matching) == 1 and matching[0]["binding"] and
                matching[0]["binding"]["managed"] is saved["managed"] and
                matching[0]["binding"]["bindingRevision"] == before["bindingRevision"],
                "EXTERNAL_DRIFT")
        if command["action"] == "restore":
            retiring = index(live["endpoints"], "endpointRef").get(before["endpointRef"])
            require(retiring and not retiring["protected"], "PROTECTED_PATH")
            for linked in retiring["dependencies"]:
                safe_endpoint(live, linked, seen=(before["endpointRef"],))
        else:
            safe_endpoint(live, before["endpointRef"], "guardRef" in purpose)
        safe_endpoint(live, binding["endpointRef"], "guardRef" in purpose)
        runtime = None
        if self.grant and self.grant.get("registrationOnly"):
            require(managed != saved["managed"] and
                    dict(before, bindingRevision=binding["bindingRevision"]) == binding
                    and not self.reg.fixture and self.owner_verify is not None, "AUTH_SCOPE")
            require(not any(next(self.state.rows(kind), None)
                            for kind in ("intent", "prepared", "fence")), "RECOVERY_REQUIRED")
            runtime = text(self.owner_verify(key, before), HEX)
        return {"releaseRef": command["releaseRef"], "commandDigest": digest(command),
                "registrationRuntime": runtime,
                "before": before, "after": binding, "previousManaged": saved["managed"],
                "managed": managed, "stream": self.stream, "expiresAt": command["expiresAt"],
                "stamp": stamp(self.reg, key), "restoring": False}

    def _owner_confirmation(self, tx):
        """The package owner, never a timer, resumes after the maintenance restart/drain."""
        key = target(tx["after"])
        require(self.approved == tx["releaseRef"] and target(self.grant) == key and
                self.grant["installationGeneration"] == tx["after"]["generation"], "AUTH_SCOPE")
        # A polling attempt must not unlock the target if only a file has changed.
        runtime = tx.get("registrationRuntime")
        if bool(runtime) != self.grant.get("registrationOnly", False):
            return False
        verified = self.owner_verify(key, tx["after"])
        if not verified:
            require(epoch(tx["expiresAt"]) <= self.clock(), "OWNER_READBACK_REQUIRED")
            return False
        return not runtime or verified == runtime

    def _finish(self, tx, started):
        before, after = tx["before"], tx["after"]
        key = target(after)
        rid = tx["releaseRef"]
        checksum = tx["commandDigest"]
        if self.grant and not self.reg.fixture:
            if not self._owner_confirmation(tx):
                return self._end(receipt(rid, checksum, "recovery-required", int(self.clock()),
                                         "RECOVERY_REQUIRED"), tx)
        try:
            self.reg.validate_file(key, after)
            require(tx["stamp"] == stamp(self.reg, key), "EXTERNAL_DRIFT")
            require(tx["restoring"] or epoch(tx["expiresAt"]) > self.clock(), "STALE_REVISION")
            phase = "rolled-back" if tx["restoring"] else "verified"
            result = receipt(rid, checksum, phase, int(self.clock()), binding=after,
                             elapsed=int(1000 * (time.monotonic() - started)))
        except (OSError, Rejected):
            result = receipt(rid, checksum, "recovery-required", int(self.clock()), "RECOVERY_REQUIRED")
        return self._end(result, tx)

    def _apply(self, tx):
        started = time.monotonic()
        rid = tx["releaseRef"]
        key = target(tx["after"])
        self._fence(tx)
        with self.state.db:
            self.state.put("prepared", rid, tx)
            self.state.db.execute("DELETE FROM entries WHERE kind='intent' AND k=?", (rid,))
        try:
            # State comes solely from the journal and the approved local mapping.
            self.reg.validate_file(key, tx["before"])
            require(tx["stamp"] == stamp(self.reg, key), "EXTERNAL_DRIFT")
            require(tx["restoring"] or epoch(tx["expiresAt"]) > self.clock(), "STALE_REVISION")
            if self.reg.slots[key][1]["file"]:
                self.replace(self.reg.location(key), tx["after"], 0o444)
            tx["stamp"] = stamp(self.reg, key)
            tx["applied"] = True
            with self.state.db:
                self.state.put("prepared", rid, tx)
        except (OSError, Rejected):
            # A failed rename may already have reached disk; never assume the previous file won.
            return self.reconcile(tx)
        return self._finish(tx, started)

    def reconcile(self, tx):
        key = target(tx["after"])
        if tx.get("applied"):
            return self._finish(tx, time.monotonic())
        try:
            self.reg.validate_file(key, tx["before"])
            require(not tx["restoring"] and stamp(self.reg, key) == tx["stamp"])
            phase, reason = "blocked", "PREFLIGHT_FAILED"
        except (OSError, Rejected):
            # Without the durable after-stamp, even matching bytes could be a manual generation.
            phase, reason = "recovery-required", "RECOVERY_REQUIRED"
        return self._end(receipt(tx["releaseRef"], tx["commandDigest"], phase,
                                 int(self.clock()), reason), tx)

    def recover(self):
        """Local first. A TTL is never granted on hosts lacking client-side expiry."""
        if not self.grant:
            for _, record in list(self.state.rows("fence")):
                self._unfence(record)
            for _, tx in list(self.state.rows("intent")):
                self.reconcile(tx)
        for _, tx in list(self.state.rows("prepared")):
            if tx["stream"] == self.stream:
                recovered = self.reconcile(tx)
                if self.grant:
                    return recovered
        if self.grant:
            return None
        for name, tx in list(self.state.rows("active")):
            until = tx["after"]["validUntil"]
            if not until or epoch(until) > self.clock() or self.state.get("blocked", name):
                continue
            key = target(tx["after"])
            try:
                self.reg.validate_file(key, tx["after"])
                require(tx["stamp"] == stamp(self.reg, key), "EXTERNAL_DRIFT")
                prior = tx["before"]
                require(self.state.current(key)["binding"] == tx["after"] and
                        prior["validUntil"] is None and tx["previousManaged"])
                live = self.inventory()
                require_fresh(live, int(self.clock()))
                observed = index(live["installations"], "installationRef").get(key[0])
                require(observed and observed["generation"] == prior["generation"]
                        and any((row["serviceRef"], row["purposeRef"]) == key[1:]
                                and row["binding"] for row in observed["purposes"]))
                safe_endpoint(live, prior["endpointRef"], "guardRef" in prior)
                new = self.reg.binding(key, prior["profileRef"], tx["after"]["bindingRevision"] + 1)
                require(dict(prior, bindingRevision=new["bindingRevision"]) == new)
            except (OSError, Rejected):
                self._end(receipt(tx["releaseRef"], tx["commandDigest"], "recovery-required",
                                  int(self.clock()), "RECOVERY_REQUIRED"), tx)
                continue
            self._apply(dict(tx, before=tx["after"], after=new, applied=False, restoring=True))

    def execute(self, command):
        now = int(self.clock())
        release = text(command.get("releaseRef"), RELEASE)
        query = command.get("action") == "reconcile"
        checksum = digest(command)
        if query:
            fields(command, "releaseRef action commandDigest expiresAt")
            checksum = text(command["commandDigest"], HEX)
            epoch(command["expiresAt"])
        prior = self.state.get("terminal", release)
        if prior:
            require(prior["stream"] == self.stream and
                    prior["receipt"]["commandDigest"] == checksum, "IDEMPOTENCY_CONFLICT")
            with self.state.db:
                if not self.state.pending(self.stream):
                    self.state.enqueue(self.stream, prior["receipt"])
            return prior["receipt"]
        require(not self.state.pending(self.stream), "RESULT_UNKNOWN")
        require(not any(self.state.get(k, release) for k in ("intent", "prepared", "fence")),
                "RESULT_UNKNOWN")
        if query:
            # Missing journal is not proof of non-execution.
            result = receipt(release, checksum, "unknown", now, "RESULT_UNKNOWN")
            with self.state.db:
                self.state.enqueue(self.stream, result)
                self.state.put("unresolved", release, {"digest": checksum})
            return result
        require(not self.state.get("unresolved", release), "RESULT_UNKNOWN")
        try:
            if epoch(command["expiresAt"]) <= now:
                return self._end(receipt(release, checksum, "expired", now, "STALE_REVISION"))
            tx = self._validate(command, now)
        except (Rejected, KeyError, TypeError, ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, Rejected) else "INVALID_SPEC"
            if reason not in {"AUTH_SCOPE", "GUARD_REJECTED", "POLICY_CONFLICT", "EXTERNAL_DRIFT",
                              "EVIDENCE_STALE", "CAPABILITY_MISSING", "PROTECTED_PATH",
                              "IDENTITY_MISMATCH", "STALE_REVISION", "PREFLIGHT_FAILED"}:
                reason = "INVALID_SPEC"
            return self._end(receipt(release, checksum, "blocked", now, reason))
        return self._apply(tx)
