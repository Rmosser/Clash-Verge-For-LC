"""Host-only NET-003 regression. No live operator identities, Docker daemon, SSH or Internet."""
import json
from pathlib import Path
import secrets
import subprocess
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import egress_bundle
import egress_fixture
import egress_install
from egress_host import authority, listeners, mounts, native, observations, proof, provision
from egress_host.actions import Executor
from egress_host.agent import observe
from egress_host.common import (MAX, Rejected, canonical, decode, digest, load, read, utc, write)
from egress_host.discovery import bridge_checks, deployments, package_matches, services, mounts as trusted
from egress_host.events import gather
from egress_host.inventory import snapshot, exit_proof
from egress_host.journal import Journal, exclusive
from egress_host.registry import Registry
from egress_host.relay import forward
from egress_host.wire import Client, sign, ssh_args
from test_mihomo_verge_api import MODULE as api

KEY = ("app-learning", "worker", "video.download")
MEMO = ("app-memo", "server", "google.drive")


class RelayDefaults(unittest.TestCase):
    single = ("permituserenvironment no\nforcecommand none\nauthorizedkeyscommand none\n"
              "authorizedkeysfile .ssh/authorized_keys\nacceptenv LANG LC_*\n")
    default = single.replace(".ssh/authorized_keys", ".ssh/authorized_keys .ssh/authorized_keys2")

    def setUp(self):
        import base64
        from types import SimpleNamespace
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "controller"
        self.ssh = self.home / ".ssh"
        self.root.mkdir(mode=0o700)
        self.ssh.mkdir(mode=0o700)
        self.key = self.ssh / "authorized_keys"
        self.second = self.ssh / "authorized_keys2"
        write(self.key, b"# operator\n")
        self.public = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"x" * 32).decode()
        self.config = dict(peer="10.10.1.2", address="10.10.1.3", hostRef="host-dev",
                           generation=1, grants={"mock": dict(scope="observer", keyHex="a" * 64)})

        # Model UID 0 only inside authority. All reads, writes, locks, identity
        # comparisons and parent checks run against the real private test tree.
        def root_stat(fd):
            row = list(os.fstat(fd))
            row[4] = 0
            return os.stat_result(row)

        guest = SimpleNamespace(**{**vars(os), "geteuid": lambda: 0, "fstat": root_stat})
        scope = patch.multiple(authority, FIXED=self.root, KEYS=self.key, os=guest)
        scope.start()
        self.addCleanup(scope.stop)

    def enable(self):
        authority.enable(self.root, self.public, self.config, {"items": []})

    def test_default_policy_exact(self):
        for option in ("", ".ssh/authorized_keys2 .ssh/authorized_keys", ".ssh/authorized_keys2",
                       authority.DEFAULT + " another", "none", authority.PRIMARY + " " + authority.PRIMARY):
            with self.subTest(option=option), self.assertRaises(Rejected):
                authority.effective(self.default.replace(authority.DEFAULT, option))
        for extra in ("acceptenv SSH_ORIGINAL_COMMAND", "authorizedkeysfile .ssh/authorized_keys",
                      "forcecommand none", "authorizedkeyscommand none"):
            with self.subTest(extra=extra), self.assertRaises(Rejected):
                authority.effective(self.default + extra + "\n")

    def test_administer_default_preserves_scope_and_export(self):
        import io
        from types import SimpleNamespace
        reg = SimpleNamespace(root=self.root, fixture=False, host="host-space", channel={"type": "web"})
        base = dict(hostRef="host-dev", generation=1)
        grants = dict(apiVersion=provision.VERSION, grants=[
            dict(base, keyRef="k-one", scope="observer", sources=["app"], keyHex="1" * 64),
            dict(base, keyRef="k-two", scope="executor", keyHex="2" * 64),
            dict(base, keyRef="k-three", scope="owner", keyHex="3" * 64, owner="native",
                 installationRef="dev-lcbackup", installationGeneration=1, serviceRef="agent",
                 purposeRef="cloud.google", registrationOnly=True)])
        payload = canonical(dict(peer=self.config["peer"], address=self.config["address"],
                                 devKey=self.public, registry=grants))
        with patch.multiple(provision, os=authority.os, FIXED=self.root), \
                patch.object(subprocess, "check_output", return_value=self.default), \
                patch.object(provision, "grants", return_value={"grants": []}), \
                patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(payload))):
            self.assertEqual(provision.administer(reg, "relay-enable"), {"enabled": True})
            self.assertEqual(provision.export_dev(self.root), grants)
            self.assertNotIn(b"keyHex", (self.root / "dev-scopes.json").read_bytes())
        with authority.authorization_lock(self.root):
            authority.revoke(self.root)
        self.assertEqual(self.key.read_bytes(), b"# operator\n")

    def test_single_and_default_revoke_exact_line(self):
        for policy in (self.single, self.default):
            with self.subTest(policy=policy), patch.object(subprocess, "check_output", return_value=policy):
                self.enable()
                self.assertEqual(load(self.root / "relay.json"), self.config)
                line = authority.restricted(self.config["peer"], self.public)
                self.assertEqual(self.key.read_bytes(), b"# operator\n" + line)
                with self.key.open("ab") as f:
                    f.write(b"# later\n")
                # Drift cannot block the emergency revocation path.
                self.second.touch()
                with authority.authorization_lock(self.root):
                    authority.revoke(self.root)
                self.assertEqual(self.key.read_bytes(), b"# operator\n# later\n")
                self.assertFalse((self.root / "relay.json").exists())
                self.second.unlink()
                for item in self.root.iterdir():
                    item.unlink()
                write(self.key, b"# operator\n")

    def must_stop_early(self):
        with patch.object(subprocess, "check_output", return_value=self.default), self.assertRaises(Rejected):
            self.enable()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.key.read_bytes(), b"# operator\n")

    def test_default_rejects_every_second_source(self):
        self.second.touch()
        self.must_stop_early()
        self.second.unlink()
        self.second.symlink_to("absent")
        self.must_stop_early()
        self.second.unlink()
        self.second.symlink_to(self.key)
        self.must_stop_early()
        self.second.unlink()
        self.second.mkdir()
        self.must_stop_early()

    def test_secondary_lookup_accepts_only_enoent(self):
        original = Path.lstat

        def deny(path):
            if path == self.second:
                raise PermissionError(13, "denied")
            return original(path)

        with patch.object(Path, "lstat", deny):
            self.must_stop_early()

    def test_untrusted_parent(self):
        for folder in (self.home, self.ssh):
            folder.chmod(0o750)
            self.must_stop_early()
            folder.chmod(0o700)
        saved = self.home / "saved"
        self.ssh.rename(saved)
        self.ssh.symlink_to(saved, target_is_directory=True)
        self.must_stop_early()

    def test_directory_replaced_between_policy_reads(self):
        def answers():
            yield self.default
            self.ssh.rename(self.home / "prior")
            self.ssh.mkdir(mode=0o700)
            write(self.key, b"# operator\n")
            yield self.default

        with patch.object(subprocess, "check_output", side_effect=answers()), self.assertRaises(Rejected):
            self.enable()
        self.assertFalse((self.root / "dev-scopes.json").exists())
        self.assertEqual(self.key.read_bytes(), b"# operator\n")

    def test_secondary_appears_before_or_after_write(self):
        for after in (False, True):
            def answers():
                for _ in range(3 if after else 2):
                    yield self.default
                self.second.touch()
                yield self.default

            with self.subTest(after=after), patch.object(subprocess, "check_output", side_effect=answers()), \
                    self.assertRaises(Rejected):
                self.enable()
            self.assertFalse((self.root / "relay.json").exists())
            self.assertEqual(b"net003-dev-relay" in self.key.read_bytes(), after)
            if after:
                with authority.authorization_lock(self.root):
                    authority.revoke(self.root)
            self.assertEqual(self.key.read_bytes(), b"# operator\n")
            self.second.unlink()
            for item in self.root.iterdir():
                item.unlink()

    def test_policy_changed_before_grant(self):
        with patch.object(subprocess, "check_output", side_effect=[self.default, self.single]), \
                self.assertRaises(Rejected):
            self.enable()
        self.assertFalse((self.root / "dev-scopes.json").exists())
        self.assertEqual(self.key.read_bytes(), b"# operator\n")


class Host(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.root = self.folder / "system"
        egress_fixture.create(self.root, revision=7)
        self.reg = Registry(self.root)
        self.facts = load(self.root / "facts.json")
        self.state = Journal(self.reg)
        self.addCleanup(self.state.close)
        self.now = int(time.time())
        self.engine = self.executor()

    def executor(self, **kwargs):
        return Executor(self.reg, self.state, self.view, clock=lambda: self.now, **kwargs)

    def view(self):
        return snapshot(self.reg, self.state, self.facts, self.now, 1)

    def command(self, route="media-fast", action="bind", key=KEY, lease=None):
        current = self.state.current(key)["binding"]
        return dict(releaseRef="rel-" + secrets.token_hex(16), action=action,
                    bootRef=self.facts["bootRef"], inventoryDigest=self.view()["inventoryDigest"],
                    expiresAt=utc(self.now + 90), planDigest="a" * 64, previousDigest=digest(current),
                    binding=self.reg.binding(key, route, current["bindingRevision"] + 1, lease))

    def clear(self, stream="receipt"):
        self.state.ack(self.state.first(stream)[0])

    def extended(self):
        self.reg.inventory_facts = True
        for row in self.facts["installations"]:
            row.update(packagePresent=True, deploymentStatus=[
                observations.deployment(self.reg.host, row["package"], "RUNNING")])
            row["instances"][0].update(kind="docker-lzc", rawState="running", startedAt=utc(self.now))

    def test_inventory_extension_legacy_omit(self):
        old = self.view()
        self.extended()
        new = self.view()
        self.assertNotEqual(old["inventoryDigest"], new["inventoryDigest"])
        self.assertEqual(old["capabilityDigest"], new["capabilityDigest"])
        for row in new["installations"]:
            self.assertEqual(row["inventory"]["containerCount"], 1)
            self.assertEqual(row["purposes"][0]["binding"]["bindingRevision"], 7)
        self.reg.inventory_facts = False
        self.assertEqual(old, self.view())
        config = load(self.root / "registry.json")
        write(self.root / "registry.json", dict(config, inventoryFacts=1))
        with self.assertRaises(Rejected):
            Registry(self.root)

    def test_inventory_source_loss_and_paused_are_not_business(self):
        self.extended()
        app = self.facts["installations"][0]
        row = app["instances"][0]
        for kind in ("platform-shell", "host-unit"):
            row["kind"] = kind
            view = self.view()["installations"][0]
            self.assertEqual(view["inventory"]["containerCount"], 0)
            self.assertIsNone(view["purposes"][0]["binding"])
        row["kind"] = "docker-lzc"
        for status in (None, "STOPPED", "PAUSED", "UNKNOWN", "STARTING"):
            app["deploymentStatus"][0]["rawStatus"] = status
            self.assertIsNone(self.view()["installations"][0]["purposes"][0]["binding"])
        app["deploymentStatus"][0]["rawStatus"] = "RUNNING"
        self.facts["sources"]["docker"] = "failed"
        self.assertIsNone(self.view()["installations"][0]["inventory"]["containerCount"])
        self.assertIsNone(self.view()["installations"][0]["purposes"][0]["binding"])
        self.facts["sources"]["docker"] = "ok"
        self.facts["sources"]["packages"] = "failed"
        view = self.view()["installations"][0]
        self.assertIsNone(view["inventory"]["packagePresent"])
        self.assertIsNone(view["purposes"][0]["binding"])

    def test_inventory_multiple_deployments_and_status_whitelist(self):
        statuses = observations.status_rows("ID STATE\na \033[32mRUNNING\033[0m\nb PAUSED\nc private")
        self.assertEqual(statuses, {"a": "RUNNING", "b": "PAUSED", "c": None})
        self.extended()
        app = self.facts["installations"][0]
        app.update(deployments=3, deploymentStatus=[
            observations.deployment("host-a", k, v) for k, v in statuses.items()])
        view = self.view()["installations"][0]
        self.assertEqual(len(view["inventory"]["deployments"]), 3)
        self.assertIsNone(view["purposes"][0]["binding"])
        self.assertNotIn("private", str(view))
        app["deploymentStatus"].append(app["deploymentStatus"][0])
        with self.assertRaises(Rejected):
            self.view()
        with self.assertRaises(Rejected):
            observations.status_rows("ID STATE\na RUNNING\na STOPPED")

    def test_inventory_timestamp_and_minimal_fields(self):
        raw = {"State.StartedAt": "2026-12-01T08:20:30.123456789+08:00",
               "State.FinishedAt": "0001-01-01T00:00:00Z", "State.Status": "private"}
        self.assertEqual(observations.container(raw, "docker"), dict(
            startedAt="2026-12-01T00:20:30Z", rawState="unknown", kind="docker"))
        self.extended()
        row = self.facts["installations"][0]["instances"][0]
        row.update(startedAt=utc(self.now + 61), secret="private")
        view = self.view()["installations"][0]["instances"][0]
        self.assertNotIn("startedAt", view)
        self.assertNotIn("secret", view)
        del row["kind"]
        with self.assertRaises(Rejected):
            self.view()

    def test_inventory_dormant_compose_and_host_unit_hints(self):
        self.assertTrue(observations.proxy_hint(b'  - "http_proxy=http://private"'))
        self.assertTrue(observations.proxy_hint(b"  HTTPS_PROXY: http://private"))
        self.assertFalse(observations.proxy_hint(b"# HTTPS_PROXY=foo\nOTHER_HTTP_PROXY: x\nHTTP_PROXY: # y"))
        self.extended()
        monitor = observations.MONITOR
        self.reg.catalog[monitor] = dict(appRef="rainiermonitor", boundary="measurement",
                                         units=sorted(observations.MONITOR_UNITS))
        stale = dict(package=monitor, packagePresent=False, instances=[], dormant=True, composeProxy=True)
        self.facts["installations"].append(stale)
        self.facts.update(local={}, unowned=[])
        monitored = lambda: next(r for r in self.view()["installations"] if r["appRef"] == "rainiermonitor")
        self.assertEqual(monitored()["inventory"]["history"], "compose")
        stale["composeProxy"] = False
        self.assertEqual(monitored()["inventory"]["history"], "deployed")
        stale.update(composeProxy=True, packagePresent=True)
        services(self.facts, lambda *args: "rainier-monitor-api.service loaded active running opaque", self.reg)
        view = monitored()
        self.assertEqual(view["inventory"]["history"], "none")
        self.assertEqual(view["inventory"]["containerCount"], 0)
        self.assertEqual(len(view["inventory"]["hostUnits"]), 1)
        self.assertEqual(view["instances"], [])
        self.assertEqual(self.facts["unowned"][0]["kind"], "host-unit")
        self.assertNotIn("opaque", str(view))

    def test_c31_deploy_state_strict_opt_in(self):
        config = load(self.root / "registry.json")
        for changes in ({"deploymentFacts": True}, {"inventoryFacts": True, "deploymentFacts": 1}):
            write(self.root / "registry.json", dict(config, **changes))
            with self.assertRaises(Rejected):
                Registry(self.root)
        self.assertFalse(self.reg.deployment_facts)

    def test_c31_deploy_state_never_exports_env(self):
        self.extended()
        self.reg.deployment_facts = True
        seen = self.facts["installations"][1]
        app = self.reg.packages.pop(seen["package"])
        app["package"] = seen["package"] = native.PACKAGES["stackmemo"]
        app["packageDigest"] = "1" * 64
        self.reg.packages[app["package"]] = app
        k = "STACKMEMO_GOOGLE_PROXY_URL"
        self.reg.slots[MEMO][1]["variables"] = [k]
        expected = self.reg.profiles["shared-rules"]["url"]
        instance = seen["instances"][0]
        instance["environment"] = {k: "endpoint-default"}
        for env, want in ((None, "unknown"), ([], "missing"), ([k], "unknown"),
                          ([k + "="], "empty"), ([k + "=private-value"], "unrecognized"),
                          ([k + "=", k + "="], "unknown"), ([k + "=" + expected], "configured")):
            instance["deploymentState"] = observations.deployment_state(self.reg, app, "server", env)
            before = self.view()
            memo = before["installations"][1]
            self.assertNotIn(k, str(before))
            self.assertNotIn("private-value", str(before))
            self.assertNotIn(expected, str(before))
            self.assertEqual(memo["inventory"].pop("deploymentFacts"), [dict(
                serviceRef="server", purposeRef="google.drive", instanceRef=instance["instanceRef"], state=want)])
            self.reg.deployment_facts = False
            old = self.view()
            self.assertNotEqual(before.pop("inventoryDigest"), old.pop("inventoryDigest"))
            self.assertEqual(before, old)
            self.reg.deployment_facts = True

        def omitted():
            self.assertNotIn("deploymentFacts", self.view()["installations"][1]["inventory"])
        self.facts["sources"]["bridges"] = "failed"
        omitted()
        self.facts["sources"]["bridges"] = "ok"
        seen["instances"].append(dict(instance, instanceRef="second"))
        omitted()
        seen["instances"].pop()
        instance["state"] = "stopped"
        omitted()
        instance["state"] = "running"
        seen["deploymentStatus"][0]["rawStatus"] = "PAUSED"
        omitted()
        seen["deploymentStatus"][0]["rawStatus"] = "RUNNING"
        app.pop("packageDigest")
        omitted()
        app["packageDigest"] = "1" * 64
        seen["artifactDigest"] = "2" * 64
        omitted()

    def test_c31_shadow_discord_missing_is_not_a_binding(self):
        self.extended()
        self.reg.deployment_facts = True
        seen = self.facts["installations"][1]
        app = self.reg.packages.pop(seen["package"])
        app["package"] = seen["package"] = native.PACKAGES["discordmemo"]
        app.update(packageDigest="1" * 64, mode="shadow", registrations=[])
        app["manifest"]["appRef"] = "discordmemo"
        app["manifestDigest"] = digest(app["manifest"])
        del self.reg.slots[MEMO]
        self.reg.packages[app["package"]] = app
        for env, state in (([], "missing"), (["DISCORDMEMO_GOOGLE_PROXY_URL="], "empty"),
                           (["DISCORDMEMO_GOOGLE_PROXY_URL=private-value"], "unrecognized")):
            row = seen["instances"][0]
            row["deploymentState"] = observations.deployment_state(self.reg, app, "server", env)
            view = self.view()["installations"][1]
            self.assertEqual(view["inventory"]["deploymentFacts"][0]["state"], state)
            self.assertIsNone(view["purposes"][0]["binding"])
            self.assertNotIn("private-value", str(view))

    def test_c31_scope_verified_source_and_opt_in(self):
        self.extended()
        overlay = self.folder / "overlay.json"
        pin = {"port": 7897}
        write(overlay, {"lzc-pinned-listeners": [pin]})
        self.reg.deployment_facts = True
        self.reg.endpoints["endpoint-default"].update(url="http://172.18.0.1:17890", upstreamPort=7890)
        self.reg.endpoints["endpoint-fast"].update(url="http://172.18.0.1:17897", upstreamPort=7897,
                                                   pinDigest=digest(pin))
        self.reg.endpoints["endpoint-other"].update(url="http://127.0.0.1:7890", upstreamPort=7890,
                                                    identity="shared")
        self.facts["endpointStatus"].clear()

        def system(*argv):
            if argv[0].endswith("/ss"):
                return "\n".join(f'LISTEN 0 5 {ip} *:* ("{name}")' for ip, name in (
                    ("127.0.0.1:7890", "mihomo"), ("127.0.0.1:7897", "mihomo"),
                    ("172.18.0.1:17897", "systemd"), ("172.18.0.1:17890", "systemd")))
            port = 7897 if "--user" in argv else 7890
            if "Listen" in argv:
                return f"172.18.0.1:{port + 10000} (Stream)"
            return f"argv[]=/lib/systemd/systemd-socket-proxyd --connections-max=22 127.0.0.1:{port} ;"

        bridge_checks(self.reg, self.facts, system, overlay)
        ready = self.view()
        self.assertEqual([r["bridgeScope"] for r in ready["endpoints"]], ["system", "user", "loopback"])
        self.reg.deployment_facts = False
        before = self.view()
        self.assertTrue(all("bridgeScope" not in r for r in before["endpoints"]))
        for key in ("inventoryDigest", "capabilityDigest"):
            self.assertNotEqual(before[key], ready[key])
        self.reg.deployment_facts = True
        self.facts["endpointStatus"]["endpoint-default"]["healthy"] = False
        self.assertNotIn("bridgeScope", self.view()["endpoints"][0])
        self.facts["sources"]["timers"] = "missing"
        self.assertTrue(all("bridgeScope" not in r for r in self.view()["endpoints"]))
        self.facts["sources"]["timers"] = "ok"
        with patch("egress_host.inventory.MAX", 2048):
            degraded = self.view()
        self.assertFalse(degraded["complete"])
        self.assertTrue(all("bridgeScope" not in r for r in degraded["endpoints"]))

    def test_c01_deploy_db_not_package_suffix(self):
        base = self.folder / "deploy.db" / "00"
        base.mkdir(parents=True)
        for i in ("first", "second", "paused"):
            (base / i).write_bytes(b"\x00\x03key" + canonical({"deploy_id": i, "pkg_id": "one"}))
        rows, stale = deployments(self.folder, "ID Status\nfirst 0\nsecond 0\n\n")
        self.assertEqual(rows, dict(first="one", second="one"))
        self.assertEqual(stale, 1)
        (base / "first").write_bytes(b"\x00\x03key{}")
        with self.assertRaises((KeyError, Rejected)):
            deployments(self.folder, "ID Status\nfirst\n")

    def test_c01_old_composition_no_attribution(self):
        app = self.facts["installations"][0]
        app["deployments"] = 2
        self.assertIsNone(self.view()["installations"][0]["purposes"][0]["binding"])
        app["deployments"] = 1
        app["artifactDigest"] = "f" * 64
        self.assertEqual(self.view()["installations"][0]["purposes"], [])
        self.facts["unowned"] = [dict(serviceRef="docker", state="running",
                                      instanceRef="ctr-" + str(i)) for i in range(130)]
        groups = [r for r in self.view()["installations"] if r["appRef"] == "host-unattributed"]
        self.assertEqual([len(r["instances"]) for r in groups], [128, 2])

    def test_c01_exact_archive_not_version_only(self):
        name = self.folder / "app.lpk"
        write(name, b"one")
        import hashlib
        app = {"installationRef": "app", "packageDigest": hashlib.sha256(b"one").hexdigest()}
        self.assertTrue(package_matches(self.reg, app, name))
        self.assertTrue(package_matches(self.reg, app, name))
        write(name, b"two")
        self.assertFalse(package_matches(self.reg, app, name))

    def test_c02_incomplete_source_cannot_execute(self):
        self.facts["sources"]["docker"] = "failed"
        self.assertFalse(self.view()["complete"])
        self.assertEqual(self.engine.execute(self.command())["phase"], "blocked")

    def test_c02_changed_deployment_fence(self):
        proposal = self.command()
        self.facts["bootRef"] = "changed"
        self.assertEqual(self.engine.execute(proposal)["reason"], "EVIDENCE_STALE")

    def test_c03_same_port_different_role(self):
        egress_fixture.create(self.folder / "other", label="b")
        b = Registry(self.folder / "other")
        self.assertEqual(b.profiles["build-safe"]["url"], self.reg.profiles["ai-fixed"]["url"])
        self.assertNotIn("ai-fixed", b.profiles)
        with self.assertRaises(Rejected):
            b.binding(KEY, "ai-fixed", 1)

    def test_c04_identity_and_expiry(self):
        obs = exit_proof("0" * 64, "1.1.1.1", self.now)
        address = obs["exitRef"]
        self.assertNotIn("1.1.1.1", str(obs))
        name = self.facts["endpointStatus"]["endpoint-other"]
        name["exit"] = exit_proof("0" * 64, "1.1.1.1", self.now, expected=address)
        before = self.view()["inventoryDigest"]
        self.assertTrue(self.view()["endpoints"][-1]["healthy"])
        self.now += 1
        name["exit"] = exit_proof("0" * 64, "1.1.1.1", self.now, expected=address)
        self.assertEqual(before, self.view()["inventoryDigest"])
        name["exit"] = exit_proof("0" * 64, "1.0.0.1", self.now, expected=address)
        self.assertFalse(self.view()["endpoints"][-1]["healthy"])
        self.now += 601
        self.assertNotIn("exit", self.view()["endpoints"][-1])
        with self.assertRaises(Rejected):
            exit_proof("0" * 64, "127.0.0.1", self.now)

    def probe_registry(self):
        reg = Registry(self.root)
        reg.fixture = False
        reg.endpoints["endpoint-fast"]["identity"] = "dynamic"
        return reg

    def test_c04_drift_survives_failed_probes_and_restart(self):
        name = "endpoint-fast"
        path = self.root / "proof-endpoint-fast.json"
        write(self.root / "proof.json", dict(keyHex="a" * 64, expected={}))
        reg = self.probe_registry()

        def sample(addr):
            return proof.probe(reg, name, self.facts, measure=lambda _: addr)["identityStatus"]

        def timeout(_):
            self.assertIsNone(proof.observed(reg, name))
            raise TimeoutError

        with patch.object(proof.time, "time", return_value=self.now - 640):
            self.assertEqual(sample("1.1.1.1"), "observed")
        first = proof.observed(reg, name)
        self.assertEqual(first["identityStatus"], "observed")
        self.assertNotIn("scope", first)
        self.assertNotIn("lastRef", first)
        for _ in range(2):
            with self.assertRaises(TimeoutError):
                proof.probe(reg, name, self.facts, measure=timeout)
            reg = self.probe_registry()
            self.assertIsNone(proof.observed(reg, name))
            invalid = load(path, private=True)
            self.assertIsNone(invalid["source"])  # old readers also see no current exit
            self.assertNotIn("exit", invalid)
            self.assertNotIn("1.1.1.1", str(invalid))
            self.assertNotIn("a" * 64, str(invalid))
        self.assertEqual(sample("1.0.0.1"), "drift")
        self.assertEqual(proof.observed(reg, name)["identityStatus"], "drift")
        self.assertEqual(sample("1.0.0.1"), "observed")
        self.assertEqual(sample("1.1.1.1"), "drift")
        with self.assertRaises(Rejected):
            sample("127.0.0.1")
        self.assertIsNone(proof.observed(reg, name))
        self.assertEqual(sample("1.1.1.1"), "observed")

    def test_c04_dynamic_history_is_private_to_one_scope(self):
        name = "endpoint-fast"
        secret = self.root / "proof.json"
        path = self.root / "proof-endpoint-fast.json"
        for failed in (False, True):
            for change in ("key", "host", "registration", "endpoint", "legacy"):
                with self.subTest(failed=failed, change=change):
                    reg = self.probe_registry()
                    write(secret, dict(keyHex="a" * 64, expected={}))
                    write(path, {"source": None})
                    proof.probe(reg, name, self.facts, measure=lambda _: "1.1.1.1")
                    previous = proof.observed(reg, name)
                    if failed:
                        with self.assertRaises(Rejected):
                            proof.probe(reg, name, self.facts, measure=lambda _: "127.0.0.1")
                    if change == "key":
                        write(secret, dict(keyHex="b" * 64, expected={}))
                    elif change == "host":
                        reg.host = "host-b"
                    elif change == "registration":
                        reg.fingerprint = "f" * 64
                    elif change == "endpoint":
                        reg.endpoints[name]["pinDigest"] = "b" * 64
                    else:
                        old = {"source": digest(reg.endpoints[name]), "exit": previous}
                        write(path, {"source": None} if failed else old)
                    self.assertIsNone(proof.observed(reg, name))
                    result = proof.probe(reg, name, self.facts, measure=lambda _: "1.0.0.1")
                    self.assertEqual(result["identityStatus"], "observed")

    def test_c04_fixed_failure_cannot_reuse_match(self):
        reg = self.probe_registry()
        reg.host = "host-space"
        name = "endpoint-other"
        reg.endpoints[name]["protected"] = False
        write(self.root / "proof.json", dict(keyHex="a" * 64, expected={}))
        with patch.object(proof, "fixed_match", side_effect=[True, TimeoutError, False]):
            def probe():
                return proof.probe(reg, name, self.facts, measure=lambda _: "1.1.1.1")

            self.assertEqual(probe()["identityStatus"], "match")
            with self.assertRaises(TimeoutError):
                probe()
            self.assertIsNone(proof.observed(reg, name))
            self.assertEqual(load(self.root / "proof-endpoint-other.json"), {"source": None})
            self.assertEqual(probe()["identityStatus"], "mismatch")

    def test_c05_c07_no_shared_mutation_cycle(self):
        self.reg.endpoints["endpoint-fast"]["dependencies"] = ["endpoint-default"]
        self.reg.endpoints["endpoint-default"]["dependencies"] = ["endpoint-fast"]
        self.assertEqual(self.engine.execute(self.command())["reason"], "POLICY_CONFLICT")
        self.assertEqual(self.state.current(KEY)["binding"]["bindingRevision"], 7)

    def test_c17_cross_signature_domain(self):
        grant = load(self.root / "observer.json")
        key = grant["keyHex"]
        cfg = dict(hostRef=self.reg.host, generation=1, grants={grant["keyRef"]: grant})
        m = dict(apiVersion="net003/v1", keyRef=grant["keyRef"], hostRef=self.reg.host,
                 generation=1, nonce="a" * 32, issuedAt=utc(), payload={})
        req = dict(m, signature=sign(key, "heartbeat", m, "request"))
        response = dict(m, signature=sign(key, "heartbeat", m, "response"))
        frame = {"op": "heartbeat", "body": req}
        self.assertEqual(forward(frame, cfg, lambda op, data: response), response)
        for bad in (dict(frame, op="poll"), dict(frame, op="evidence"),
                    dict(frame, body=dict(req, hostRef="other")),
                    dict(frame, body=dict(req, issuedAt=utc(self.now - 200)))):
            with self.assertRaises(Rejected):
                forward(bad, cfg, lambda op, data: response)
        for reject in (req, {"accepted": True}, dict(response, nonce="f" * 32)):
            with self.assertRaises(Rejected):
                forward(frame, cfg, lambda op, data: reject)
        with self.assertRaises(Rejected):
            Client(self.reg, "observer").exchange("poll", {})

    def test_c17_noncanonical_input(self):
        for raw in (b'{"k":1,"k":1}', b'{"k":NaN}', b'{"k":0.5}', b"[]" , b" " * (MAX + 1)):
            with self.assertRaises(Rejected):
                decode(raw)
        with self.assertRaises(Rejected):
            ssh_args(self.root, "127.0.0.1")
        argv = ssh_args(self.root, "10.2.0.1")
        for item in ("-T", "-oClearAllForwardings=yes", "-oControlPath=none", "-oIdentityAgent=none"):
            self.assertIn(item, argv)

    def test_admin_export_only_to_pipe_and_dev_from_space(self):
        # The isolated copy has neither real SSH nor a real host checker.
        scripts = self.folder / "scripts"
        scripts.mkdir()
        wrapper = scripts / "egress_remote.sh"
        wrapper.write_bytes(Path(__file__).with_name(wrapper.name).read_bytes())
        (scripts / "_lib_deploy_settings.sh").write_text(
            'mihomo_require_apply_confirmation() { echo checking; MIHOMO_KNOWN_HOSTS_FILE=mock; }\n'
            'ssh() { printf "%s" "$SAMPLE"; }\n')
        good = canonical(dict(apiVersion="net003/v1", grants=[{"hostRef": "host-dev"}] * 2))
        argv = ["bash", str(wrapper), "--confirm"]
        def attempt(host, sample=good, op="export-dev-grants", target=subprocess.PIPE):
            return subprocess.run(argv + [host, op], stdout=target, stderr=subprocess.PIPE,
                                  env=dict(PATH=str(Path(sys.executable).parent) + ":/usr/bin:/bin", SAMPLE=sample.decode()))
        self.assertEqual(attempt("space").stdout, good)
        self.assertEqual(attempt("dev", op="export-grants").stdout, good)
        for result in (attempt("dev"), attempt("space", b"notice" + good),
                       attempt("space", op="export-grants")):
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
        with (self.folder / "not-a-pipe").open("wb") as out:
            self.assertNotEqual(attempt("space", target=out).returncode, 0)
            self.assertEqual(out.tell(), 0)

    def test_registration_only_relay_uses_distinct_domain_both_directions(self):
        key = "c" * 64
        data = dict(apiVersion=provision.VERSION, grants=[
            dict(keyRef="k-a", scope="observer", sources=["app"], keyHex="b" * 64),
            dict(keyRef="k-b", scope="executor", keyHex="a" * 64),
            dict(keyRef="k-c", scope="owner", keyHex=key, owner="native",
                 installationRef="dev-lcbackup", installationGeneration=1, serviceRef="agent",
                 purposeRef="cloud.google")])
        for grant in data["grants"]:
            grant.update(hostRef="host-dev", generation=1)
        with self.assertRaises(Rejected):
            provision.dev_registry(data, "10.10.3.5", "10.10.3.4")
        data["grants"][2]["registrationOnly"] = True
        cfg = provision.dev_registry(data, "10.10.3.5", "10.10.3.4")
        with self.assertRaises(Rejected):
            sign(key, "poll", {}, "request", True)
        m = dict(apiVersion=provision.VERSION, keyRef="k-c", hostRef="host-dev",
                 generation=1, nonce="a" * 32, issuedAt=utc(), payload={})
        for op in ("attest", "maintenance"):
            for send, receive in ((True, True), (False, True), (True, False), (False, False)):
                msg = dict(m, signature=sign(key, op, m, "request", send))
                reply = dict(m, signature=sign(key, op, m, "response", receive))
                frame = dict(op=op, body=msg)
                if send and receive:
                    self.assertEqual(forward(frame, cfg, lambda *_: reply), reply)
                else:
                    with self.assertRaises(Rejected):
                        forward(frame, cfg, lambda *_: reply)

    def test_registration_only_missing_local_permission_is_not_maintenance(self):
        with patch.object(provision, "REGISTRATION", {MEMO}):
            with self.assertRaises(Rejected):
                Client(self.reg, "owner", "memo")
            req, engine = self.registration_only(lambda k, b: digest("same"))
            engine.grant.pop("registrationOnly")
            self.assertEqual(engine.execute(req)["phase"], "blocked")
        self.assertFalse(self.state.current(MEMO)["managed"])

    def test_dev_grants_only_for_active_relay(self):
        common = dict(hostRef="host-dev", generation=1)
        data = dict(apiVersion=provision.VERSION, grants=[
            dict(common, keyRef="k-a", scope="observer", sources=["app"], keyHex="b" * 64),
            dict(common, keyRef="k-b", scope="executor", keyHex="a" * 64),
            dict(common, keyRef="k-c", scope="owner", keyHex="c" * 64, owner="native",
                 installationRef="dev-agent", installationGeneration=1, serviceRef="agent",
                 purposeRef="storage.read")])
        cfg = provision.dev_registry(data, "10.10.3.5", "10.10.3.4")
        public = provision.dev_public(data)
        self.assertNotIn("keyHex", str(public))
        write(self.root / "dev-scopes.json", public)
        with self.assertRaises(FileNotFoundError):
            provision.export_dev(self.root)
        write(self.root / "relay.json", cfg)
        self.assertEqual(provision.export_dev(self.root), data)
        public["items"][0]["generation"] = 2
        write(self.root / "dev-scopes.json", public)
        with self.assertRaises(Rejected):
            provision.export_dev(self.root)

    def test_c17_effective_sshd(self):
        good = ("permituserenvironment no\nforcecommand none\nauthorizedkeyscommand none\n"
                "authorizedkeysfile .ssh/authorized_keys\nacceptenv LANG\nacceptenv LC_*\n")
        authority.effective(good)
        with self.assertRaises(Rejected):
            authority.effective(good + "acceptenv LD_*\n")
        with self.assertRaises(Rejected):
            authority.effective(good.replace("environment no", "environment yes"))

    def test_c19_full_table_preflight(self):
        k = api.PINNED_LISTENERS_KEY
        old = {k: [dict(name="keep", port=25000, proxy="retained")], "other": [1]}
        req = dict(expected=digest(old), catalog={"candidate": dict(port=25001, proxy="new")},
                   listenerRef="candidate", remove=False)
        profile = "mode: rule\nrules:\n  - MATCH,REJECT\n"
        updated, rendered = listeners.preview(api, old, {}, req, {"retained", "new"}, set(), profile)
        self.assertEqual(updated[k][0], old[k][0])
        self.assertEqual(updated["other"], [1])
        self.assertIn("candidate", rendered)
        for available, reserved in [({"retained"}, set()), ({"retained", "new"}, {25001})]:
            with self.assertRaises(Rejected):
                listeners.preview(api, old, {}, req, available, reserved, profile)
        with self.assertRaises(Rejected):
            listeners.preview(api, updated, {}, req, {"retained", "new"}, set(), profile)

    def test_c19_c28_rollback(self):
        before = dict(overlay=[], bridge="a", socket="b", service="c", selection="d")
        after = dict(before, overlay=[1], socket="other")
        for j, (flags, expected) in enumerate([((False, False, False), "blocked"),
                                              ((True, False, True), "rolled-back"),
                                              ((True, False, False), "recovery-required"),
                                              ((True, True, False), "verified-in-isolation")]):
            path = self.folder / ("test" + str(j))
            path.mkdir()
            self.assertEqual(listeners.rehearse(path, before, after, *flags), expected)
            self.assertEqual(load(path / "previous.json"), before)
            if expected == "rolled-back":
                self.assertEqual(load(path / "simulation.json"), before)

    def test_c20_durable_receipt_and_restore(self):
        task = self.command()
        result = self.engine.execute(task)
        self.assertEqual(result["phase"], "verified")
        self.clear()
        self.assertEqual(self.engine.execute(task), result)
        self.clear()
        with self.assertRaises(Rejected):
            self.engine.execute(dict(task, planDigest="f" * 64))
        restored = self.engine.execute(self.command("shared-rules", "restore"))
        self.assertEqual(restored["bindingRevision"], 9)
        self.assertEqual(load(self.reg.location(KEY))["profileRef"], "shared-rules")

    def test_c21_expiry_local_only(self):
        self.engine.execute(self.command(lease=utc(self.now + 20)))
        self.clear()
        self.now += 20
        self.engine.recover()
        self.assertEqual(self.state.first("receipt")[1]["phase"], "rolled-back")
        self.assertEqual(load(self.reg.location(KEY))["bindingRevision"], 9)

    def test_c21_same_bytes_new_file_preserved(self):
        self.engine.execute(self.command(lease=utc(self.now + 10)))
        self.clear()
        path = self.reg.location(KEY)
        write(path, load(path), 0o444)
        self.now += 10
        self.engine.recover()
        self.assertEqual(self.state.first("receipt")[1]["phase"], "recovery-required")
        self.assertEqual(load(path)["bindingRevision"], 8)

    def test_c28_uncertain_replace_blocks_consumers(self):
        path = self.reg.location(KEY)
        marker = path.with_suffix(".pending")

        def uncertain(*args):
            self.assertTrue(marker.exists())
            write(*args)
            raise OSError(28, "out of space")

        result = self.executor(replace=uncertain).execute(self.command())
        self.assertEqual(result["phase"], "recovery-required")
        self.assertTrue(marker.exists())
        self.assertIsNone(self.view()["installations"][0]["purposes"][0]["binding"])
        self.assertFalse(self.reg.location(MEMO).with_suffix(".pending").exists())

    def test_c28_no_overwrite_orphan(self):
        marker = self.reg.location(KEY).with_suffix(".pending")
        proposal = self.command()
        write(marker, b"independent")
        self.assertEqual(self.engine.execute(proposal)["phase"], "blocked")
        self.assertEqual(marker.read_bytes(), b"independent")

    def test_c28_crash_after_commit(self):
        with patch.object(self.engine, "_unfence", side_effect=OSError):
            with self.assertRaises(OSError):
                self.engine.execute(self.command())
        self.assertTrue(self.reg.location(KEY).with_suffix(".pending").exists())
        self.engine.recover()
        self.assertFalse(self.reg.location(KEY).with_suffix(".pending").exists())
        self.assertEqual(self.state.pending("receipt"), 1)

    def test_c28_offline_lkg(self):
        before = self.state.current(KEY)
        class Offline:
            def exchange(self, op, data):
                raise OSError()
        for _ in range(2):
            with self.assertRaises(OSError):
                observe(self.reg, self.state, self.facts, Offline())
        self.assertEqual(self.state.pending("snapshot"), 1)
        self.assertEqual(self.state.current(KEY), before)

    def test_c38_retiring_health_does_not_waive_upstream(self):
        self.engine.execute(self.command())
        self.clear()
        self.facts["endpointStatus"]["endpoint-fast"]["healthy"] = False
        fast = self.reg.endpoints["endpoint-fast"]
        fast["dependencies"] = ["endpoint-other"]
        self.assertEqual(self.engine.execute(self.command("shared-rules", "restore"))["phase"], "blocked")
        self.clear()
        fast["dependencies"] = []
        self.assertEqual(self.engine.execute(self.command("shared-rules", "restore"))["phase"], "verified")

    def test_owner_isolated_and_no_hot_switch(self):
        grant = load(self.root / "owner-memo.json")
        proposal = self.command("shared-rules", "maintain", MEMO)
        proposal.update(previousManaged=False, targetManaged=True, restoreRef=None, owner="deployment")
        owner = self.executor(owner_grant=grant, approved=proposal["releaseRef"])
        self.assertEqual(owner.execute(proposal)["phase"], "verified")
        self.assertTrue(self.state.current(MEMO)["managed"])
        self.clear(owner.stream)
        req = self.command("media-fast", "maintain", MEMO)
        req.update(previousManaged=True, targetManaged=True, restoreRef=None, owner="deployment")
        owner = self.executor(owner_grant=grant, approved=req["releaseRef"])
        self.assertEqual(owner.execute(req)["reason"], "PREFLIGHT_FAILED")
        self.assertEqual(self.engine.execute(self.command("shared-rules", "bind", MEMO))["reason"],
                         "AUTH_SCOPE")

    def test_owner_resume_requires_real_confirmation(self):
        class Production:
            fixture = False
            def __getattr__(_, key):
                return getattr(self.reg, key)
        req = self.command("shared-rules", "maintain", MEMO)
        req.update(previousManaged=False, targetManaged=True, restoreRef=None, owner="deployment")
        grant = load(self.root / "owner-memo.json")
        confirmed = False
        engine = Executor(Production(), self.state, self.view, owner_grant=grant,
                          approved=req["releaseRef"], owner_verify=lambda k, b: confirmed)
        with self.assertRaisesRegex(Rejected, "OWNER_READBACK_REQUIRED"):
            engine.execute(req)
        self.assertEqual(self.state.pending(engine.stream), 0)
        self.assertEqual(self.state.current(MEMO)["binding"]["bindingRevision"], 7)
        confirmed = True
        self.assertEqual(engine.recover()["phase"], "verified")
        self.assertEqual(self.state.current(MEMO)["binding"]["bindingRevision"], 8)

    def registration_only(self, check):
        class RealReader:
            fixture = False

            def __getattr__(_, key):
                return getattr(self.reg, key)

        owner = dict(load(self.root / "owner-memo.json"), registrationOnly=True)
        req = self.command("shared-rules", "maintain", MEMO)
        req.update(previousManaged=False, targetManaged=True, restoreRef=None, owner="deployment")
        engine = Executor(RealReader(), self.state, self.view, owner_grant=owner,
                          approved=req["releaseRef"], owner_verify=check)
        return req, engine

    def test_registration_only_cannot_span_process_change(self):
        req, engine = self.registration_only(lambda k, b: digest(b["bindingRevision"]))
        with patch.object(provision, "REGISTRATION", {MEMO}):
            self.assertEqual(engine.execute(req)["phase"], "recovery-required")
        self.assertFalse(self.state.current(MEMO)["managed"])
        self.assertIsNotNone(self.state.get("blocked", "/".join(MEMO)))

    def test_registration_only_same_environment_and_instance(self):
        calls = []

        def owner_check(k, b):
            calls.append(b["bindingRevision"])
            return digest("same verified configuration and process")

        req, engine = self.registration_only(owner_check)
        with patch.object(provision, "REGISTRATION", {MEMO}):
            self.assertEqual(engine.execute(req)["phase"], "verified")
        self.assertEqual(calls, [7, 8])
        self.assertTrue(self.state.current(MEMO)["managed"])

    def test_registration_only_never_overwrites_drift_during_unknown_result(self):
        acknowledged = False

        def owner_check(k, b):
            return (digest("same") if b["bindingRevision"] == 7 or acknowledged else False)

        req, engine = self.registration_only(owner_check)
        with patch.object(provision, "REGISTRATION", {MEMO}):
            with self.assertRaisesRegex(Rejected, "OWNER_READBACK_REQUIRED"):
                engine.execute(req)
            path = self.reg.location(MEMO)
            write(path, dict(load(path), bindingRevision=99), 0o444)
            acknowledged = True
            self.assertEqual(engine.recover()["phase"], "recovery-required")
            self.assertEqual(load(path)["bindingRevision"], 99)
            self.assertFalse(self.state.current(MEMO)["managed"])

    def test_registration_only_local_allowlist_and_preflight_required(self):
        req, engine = self.registration_only(lambda k, b: digest("same"))
        self.assertEqual(engine.execute(req)["phase"], "blocked")
        self.clear(engine.stream)
        req, engine = self.registration_only(lambda k, b: False)
        with patch.object(provision, "REGISTRATION", {MEMO}):
            self.assertEqual(engine.execute(req)["phase"], "blocked")
        self.assertFalse(self.state.current(MEMO)["managed"])
        self.assertEqual(load(self.reg.location(MEMO))["bindingRevision"], 7)

    def test_native_readback_and_mount_alias(self):
        app = self.reg.apps["app-memo"]
        command = []
        def respond(*args, **kwargs):
            command.extend(args)
            return '{"state":"configured","bindingRevision":7}'
        app["package"] = native.PACKAGES["stackmemo"]
        result = native.readback(self.reg, app, "server", "a" * 64, {}, respond)
        self.assertTrue(result["google.drive"])
        self.assertEqual(command[:3], ["/lzcsys/bin/lzc-docker", "exec", "a" * 64])
        sent = json.loads(mounts.render(self.reg, "app-memo", mounts.BASES["stackmemo"][0]))
        server = sent["services"]["server"]
        self.assertEqual(server["restart"], "unless-stopped")
        records = [dict(Source=src, Destination=dst, RW=mode == "rw", Type="bind")
                   for src, dst, mode in (i.split(":") for i in server["volumes"])]
        self.assertTrue(trusted(self.reg, "app-memo", server["environment"], records))
        records.append(dict(Source=str(self.reg.root.parent), Destination="/data", RW=True, Type="bind"))
        self.assertFalse(trusted(self.reg, "app-memo", server["environment"], records))
        with self.assertRaises(Rejected):
            mounts.render(self.reg, "app-memo", b"unreviewed")

    def test_existing_override_no_clobber(self):
        app = self.reg.apps["app-learning"]
        app["package"] = native.PACKAGES["assetizer"]
        self.reg.mappings["app-learning"]["purposes"].append({"serviceRef": "web", "profiles": {}})
        folder = self.folder / "override"
        folder.mkdir()
        path = folder / (app["package"] + ".override.yml")
        write(path, b"independent")
        with self.assertRaises(Rejected):
            mounts.change(self.reg, self.state, "app-learning", "mount", self.folder)
        self.assertEqual(read(path), b"independent")

    def test_native_refuses_unknown_scope(self):
        key = self.reg.location(MEMO)
        write(key, load(key), 0o444)
        self.assertIsNone(self.view()["installations"][1]["purposes"][0]["binding"])
        self.facts["installations"][1]["instances"][0]["readback"] = {}
        with self.assertRaises(Rejected):
            native.readback(self.reg, self.reg.apps["app-memo"], "server", "b" * 64, {}, None)

    def test_expiry_never_rewrites_evidence_or_deletes_control(self):
        old = dict(observedAt=utc(self.now - 7 * 86400 - 1))
        new = dict(observedAt=utc(self.now))
        expired = dict(bootRef="boot-a", seq=4, events=[new, old], observedAt=utc(self.now))
        fresh = dict(expired, seq=5, events=[new])
        with self.state.db:
            self.state.enqueue("evidence", expired)
            self.state.enqueue("evidence", fresh)
            self.state.enqueue("receipt", expired)
        self.state.discard_stale_evidence(self.now)
        self.assertEqual(self.state.pending("evidence"), 1)
        self.assertEqual(self.state.first("evidence")[1], fresh)
        self.assertEqual(self.state.first("receipt")[1], expired)
        self.assertEqual(next(self.state.rows("retired-evidence"))[1]["digest"], digest(expired))
        self.state.ack(self.state.first("evidence")[0])
        gather(self.reg, self.state, self.view(), self.now)
        self.assertTrue(self.state.first("evidence")[1]["gap"])

    def test_revocation_needs_no_enrollment_or_database(self):
        import importlib.util
        script = Path(__file__).resolve().parents[1] / "infra/microserver/egress-host.py"
        spec = importlib.util.spec_from_file_location("local_egress", script)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with patch.object(sys, "argv", [str(script), "relay-revoke", "--confirm"]), \
             patch.object(cli, "Registry", side_effect=AssertionError), \
             patch.object(cli, "Journal", side_effect=AssertionError), \
             patch.object(authority, "authorization_lock"), \
             patch.object(authority, "revoke") as revoke, patch("builtins.print"):
            cli.main()
            revoke.assert_called_once_with(authority.FIXED)

    def test_emergency_revocation_in_isolated_directory(self):
        import base64
        public = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"z" * 32).decode()
        line = authority.restricted("10.10.5.6", public)
        keys = self.folder / "keys"
        root = self.folder / "emergency"
        root.mkdir(mode=0o700)
        write(root / "relay.json", b"corrupt")
        write(root / "relay-entry", line)
        write(keys, b"other\n" + line + b"later\n")
        change = authority._change
        # The test account need not have root privileges. Retain the real
        # path/uid checks on the private fixture, never on system files.
        def isolated_change(parent, path, raw, adding):
            self.assertEqual(path, authority.KEYS)
            with patch.object(authority, "os", os):
                return change(parent, keys, raw, adding)
        uid = os.geteuid()
        with patch.object(authority, "FIXED", root), \
             patch.object(authority, "_change", isolated_change), \
             patch.object(authority, "os", wraps=os) as api_os:
            api_os.geteuid.return_value = 0
            api_os.O_CREAT, api_os.O_RDWR, api_os.O_NOFOLLOW = os.O_CREAT, os.O_RDWR, os.O_NOFOLLOW
            with authority.authorization_lock(root):
                authority.revoke(root)
        self.assertEqual(uid, os.geteuid())
        self.assertFalse((root / "relay.json").exists())
        self.assertEqual(read(keys), b"other\nlater\n")

    def test_explicit_gap_signed_outbox(self):
        spool = self.root / "spools/app-learning"
        (spool / "bad.json").symlink_to(self.reg.location(KEY))
        write(spool / "gap", b"")
        gather(self.reg, self.state, self.view(), self.now)
        self.assertTrue(self.state.first("evidence")[1]["gap"])
        self.assertFalse((spool / "gap").exists())
        self.assertTrue((spool / "bad.json").is_symlink())

    def test_report_binding_order_and_job_dedup(self):
        spool = self.root / "spools/app-learning"
        report = dict(apiVersion="net003/v1", kind="EgressReport", eventRef="ev-a", hostRef="host-a",
                      installationRef="app-learning", generation=1, serviceRef="worker", appRef="assetizer",
                      purposeRef="video.download", bindingRevision=7, endpointRef="endpoint-default",
                      observedAt=utc(self.now), type="business", outcome="ok", family="ipv4",
                      protocol="https", attemptRef="try-a",
                      job=dict(jobRef="job-a", state="succeeded", durationMs=100, gap=False))
        for name in ("ev-a", "ev-b"):
            write(spool / (name + ".json"), dict(report, eventRef=name))
        gather(self.reg, self.state, self.view(), self.now)
        batch = self.state.first("evidence")[1]
        self.assertEqual((len(batch["events"]), len(batch["jobs"])), (1, 1))
        self.assertTrue(batch["gap"])

    def test_maintenance_requires_no_lease_owner_or_in_doubt(self):
        self.state.require_quiescent()
        for kind in ("intent", "prepared", "fence", "blocked", "unresolved", "active"):
            with self.state.db:
                self.state.put(kind, "example", {"after": {"validUntil": utc(self.now)}})
            with self.assertRaises(Rejected):
                self.state.require_quiescent()
            with self.state.db:
                self.state.db.execute("DELETE FROM entries WHERE kind=? AND k='example'", (kind,))
        for stream in ("receipt", "attest/key-a"):
            with self.state.db:
                self.state.enqueue(stream, {})
            with self.assertRaises(Rejected):
                self.state.require_quiescent()
            self.state.ack(self.state.first(stream)[0])
        self.state.require_quiescent()

    def test_schedule_conflicts_and_owned_revoke(self):
        system, vendor = self.folder / "user", self.folder / "vendor"
        system.mkdir(mode=0o700)
        vendor.mkdir(mode=0o700)
        timer = "lzc-egress.timer"
        link = system / "timers.target.wants" / timer
        unit = system / timer
        calls = []
        def show(command, name):
            path = system / name
            state = ("enabled" if link.exists() else "disabled") if name == timer else "static"
            return dict(LoadState="loaded" if path.exists() else "not-found",
                        FragmentPath=str(path) if path.exists() else "", ActiveState="inactive",
                        DropInPaths="", UnitFileState=state if path.exists() else "")
        def run(args, **kw):
            calls.append(args[2])
        with patch.object(egress_install, "unit_view", side_effect=show), \
             patch.object(subprocess, "run", side_effect=run), \
             patch.object(subprocess, "check_output", return_value=f"{system} {vendor}"):
            for path in (vendor / timer, vendor / (timer + ".d"), vendor / "a.wants" / timer):
                path.parent.mkdir(exist_ok=True)
                write(path, b"preexisting")
                with self.assertRaises(ValueError):
                    egress_install.schedule(True, self.root, system)
                self.assertEqual(read(path), b"preexisting")
                self.assertFalse(unit.exists())
                path.unlink()
            egress_install.schedule(True, self.root, system)
            self.assertEqual(calls[-1], "start")
            self.assertEqual(link.resolve(), unit)
            with patch.object(egress_install, "unit_view",
                              side_effect=lambda c, n: dict(show(c,n), DropInPaths="other.conf")):
                with self.assertRaises(ValueError):
                    egress_install.schedule(False, self.root, system)
            self.assertNotIn("stop", calls)
            self.assertTrue(link.exists())
            egress_install.schedule(False, self.root, system)
            self.assertIn("stop", calls)
            self.assertFalse(link.is_symlink())
            self.assertFalse(unit.exists())

    def test_fixed_lock(self):
        with exclusive(self.reg.root):
            with self.assertRaises(RuntimeError):
                with exclusive(self.reg.root):
                    self.fail()

    def test_installer_replaces_only_verified_code_and_can_revert(self):
        entry = Path(egress_install.__file__)
        config = self.folder / "registry.json"
        write(config, {"hostRef": "host-dev", "fixture": False})
        payload = subprocess.check_output([sys.executable, "-I", "-B", str(entry), "build", str(config)])
        root = self.folder / "host"
        prior = egress_install.install("dev", payload, root)
        self.assertEqual(prior, egress_install.verify(root / "bin"))
        with self.assertRaises(FileExistsError):
            egress_install.install("dev", payload, root)
        candidate = root / "candidate"
        egress_install.unpack(payload, candidate, "dev")
        saved = root / "save"
        self.assertEqual(egress_install.swap(root, candidate, saved), prior)
        self.assertEqual(egress_install.swap(root, saved, root / "retained"), prior)
        self.assertFalse((root / "code-transition").exists())
        changed = root / "retained" / "egress-host.py"
        changed.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            egress_install.swap(root, root / "retained", root / "new")
        self.assertEqual(prior, egress_install.verify(root / "bin"))
        self.assertEqual((root / "registry.json").read_bytes(), config.read_bytes())

    def test_official_zip_and_tar_share_installation_stamp(self):
        import hashlib
        import io
        import tarfile
        import zipfile
        from egress_host.discovery import package_identity
        spec = b"package: cloud.lazycat.subhub\nversion: 2.1.0\n"
        expected = self.folder / "pkg"
        expected.mkdir()
        write(expected / "manifest.yml", spec)
        manifest = package_identity(expected)
        members = {"content.tar": b"not a tar stream", "icon.png": b"x",
                   "deploy_params.yml": b"not metadata", "manifest.yml": spec}
        path = self.folder / "test.lpk"

        class NonSeekable(io.BytesIO):
            def seek(self, *args):
                raise io.UnsupportedOperation

        for compression in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            stream = NonSeekable()
            with zipfile.ZipFile(stream, "w", compression) as archive:
                for name, data in members.items():
                    archive.writestr(name, data)
            write(path, stream.getvalue())
            self.assertEqual(egress_bundle.metadata(path, hashlib.sha256(read(path)).hexdigest(), "subhub"),
                             manifest)
            with self.assertRaises(Rejected):
                egress_bundle.metadata(path, "d" * 64, "subhub")
            with self.assertRaises(Rejected):
                egress_bundle.metadata(path, hashlib.sha256(read(path)).hexdigest(), "assetizer")
        with tarfile.open(path, "w") as archive:
            for name, data in members.items():
                item = tarfile.TarInfo("./" + name)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
        self.assertEqual(egress_bundle.metadata(path, hashlib.sha256(read(path)).hexdigest(), "subhub"), manifest)

    def test_zip_rejects_links_aliases_traversal_and_oversized_metadata(self):
        import hashlib
        import stat
        import zipfile
        path = self.folder / "bad.lpk"
        spec = b"package: cloud.lazycat.subhub\nversion: 2.1.0\n"
        link = zipfile.ZipInfo("unrelated")
        link.external_attr = (stat.S_IFLNK | 0o700) << 16
        for name, raw in [(link, b"manifest.yml"), ("../file", b"x"), ("/root", b"x"),
                          ("./manifest.yml", spec), ("Manifest.yml", spec),
                          ("images.lock", b"x" * (egress_bundle.MAX_META + 1)),
                          ("compose.override.yml", b"services: {}")]:
            with self.subTest(member=str(name)):
                with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("manifest.yml", spec)
                    archive.writestr(name, raw)
                with self.assertRaises(Rejected):
                    egress_bundle.metadata(path, hashlib.sha256(read(path)).hexdigest(), "subhub")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.yml", spec)
            archive.comment = b"trailing data"
        with self.assertRaises(Rejected):
            egress_bundle.metadata(path, hashlib.sha256(read(path)).hexdigest(), "subhub")

    def test_installer_archive_rejects_unexpected_code(self):
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("../other.py", "raise ValueError()")
        with self.assertRaises(ValueError):
            egress_install.unpack(buf.getvalue(), self.folder / "candidate", "dev")
        self.assertFalse((self.folder / "other.py").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
