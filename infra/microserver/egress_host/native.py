"""Adapter-owner readback. Fixed argv, no write action, shell or external call."""
from .common import HEX, decode, digest, fields, integer, load, require, text

PACKAGES = {"subhub": "cloud.lazycat.subhub", "assetizer": "cloud.lazycat.app.assetizer",
            "stackmemo": "net.rainierlab.stackmemo", "discordmemo": "net.rainierlab.discordmemo",
            "lcbackup": "net.rainierlab.lcbackup", "substack2notion": "cloud.lazycat.app.substack2notion"}

COMMANDS = {
    ("discordmemo", "server"): ("node", "/app/dist/egress-status.js"),
    ("lcbackup", "agent"): ("node", "--disable-warning=ExperimentalWarning",
                            "/app/src/agent/egress-check.ts"),
    ("substack2notion", "web"): ("/tmp/s2n-runtime/node", "--disable-warning=ExperimentalWarning",
                                 "/app/dist/server/server/egress-status.js"),
    ("stackmemo", "server"): (
        "node", "--input-type=module", "-e",
        "import { googleEgress } from '/app/dist/google-egress.js';"
        "const x=googleEgress(process.env.STACKMEMO_DATA_DIR,process.env.STACKMEMO_GOOGLE_PROXY_URL,"
        "process.env,'readback'); console.log(JSON.stringify(x)); if(x.state!=='configured')process.exitCode=1;")
}


def readback(reg, app, service, cid, names, call):
    alias = app["manifest"]["appRef"]
    install = app["installationRef"]
    require(PACKAGES.get(alias) == app["package"])
    if alias == "subhub":
        # Environment ownership only. This neither observes nor rewrites per-source exceptions.
        return {"subscription.pull": service == "web" and "subscription.pull" in names
                and names["subscription.pull"][1]["variables"] == ["HTTPS_PROXY"]}
    if (alias, service) not in COMMANDS:
        return {}
    args = COMMANDS[alias, service]
    result = decode(call("/lzcsys/bin/lzc-docker", "exec", text(cid, HEX), *args, limit=4096).encode(), 4096)

    def binding(purpose):
        return load(reg.location((install, service, purpose)), 65536)

    if alias == "discordmemo":
        fields(result, "media.read google.drive media.external")
        require(result["media.external"] == "observe")
        return {purpose: result[purpose] == "configured" for purpose in ("media.read", "google.drive")}
    if alias == "stackmemo":
        fields(result, "state bindingRevision")
        return {"google.drive": result["state"] == "configured"
                and integer(result["bindingRevision"]) == binding("google.drive")["bindingRevision"]}
    if alias == "lcbackup":
        fields(result, "appRef serviceRef managed nativeMatch idle googleRevision rcloneRevision")
        require(result["appRef"] == alias and result["serviceRef"] == service)
        return {"cloud.google": all(result[k] is True for k in ("managed", "nativeMatch", "idle"))
                and integer(result["googleRevision"]) == binding("cloud.google")["bindingRevision"]
                and integer(result["rcloneRevision"]) == binding("cloud.rclone")["bindingRevision"]}
    require(alias == "substack2notion")
    fields(result, "managed generation bindingRevision bindingDigest installationDigest running queued")
    expected = binding("sync.default")
    return {"sync.default": result["managed"] is True and integer(result["generation"]) == app["generation"]
            and integer(result["bindingRevision"]) == expected["bindingRevision"]
            and result["bindingDigest"] == digest(expected)
            and result["installationDigest"] == digest(reg.mappings[install])
            and integer(result["running"], lo=0) == integer(result["queued"], lo=0) == 0}
