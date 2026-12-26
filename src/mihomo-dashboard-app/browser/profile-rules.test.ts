import { load } from "js-yaml";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  getConnectionIPRule,
  getConnectionRootDomain,
  getConnectionRuleTargets,
  getConnectionRules,
  isConnectionRuleDomain,
  saveConnectionRule,
} from "@/components/connection/connection-rule";

import { saveWebRules } from "./profile-rules";

const api = vi.hoisted(() => ({
  vergeInvoke: vi.fn(),
  dispatchAppEvent: vi.fn(),
}));
vi.mock("./runtime", () => api);

describe("Connection rules in the Web runtime", () => {
  beforeEach(() => vi.resetAllMocks());

  it("builds process, domain and CIDR targets from connection metadata", () => {
    expect(
      getConnectionRuleTargets({
        host: "app.example.com",
        process: "app",
        processPath: "/bin/app",
        sourceIP: "192.0.2.3",
        remoteDestination: "2001:db8::42",
      }),
    ).toEqual({
      domain: { type: "DOMAIN", value: "app.example.com" },
      process: { type: "PROCESS-PATH", value: "/bin/app" },
      source: { type: "SRC-IP-CIDR", value: "192.0.2.3/32" },
      destination: { type: "IP-CIDR6", value: "2001:db8::42/128" },
    });
    expect(getConnectionIPRule("fe80::1%eth0/128", false)).toBeUndefined();
    expect(getConnectionIPRule("192.0.2.0/33", true)).toBeUndefined();
  });

  it("respects both public and private domain boundaries", async () => {
    await expect(getConnectionRootDomain("a.shop.example.co.uk")).resolves.toBe(
      "example.co.uk",
    );
    await expect(getConnectionRootDomain("a.demo.github.io")).resolves.toBe(
      "demo.github.io",
    );
    expect(isConnectionRuleDomain("other.com", "demo.example.com")).toBe(false);
    expect(isConnectionRuleDomain("example.com", "demo.example.com")).toBe(
      true,
    );
  });

  it("replaces duplicates, preserving no-resolve and unrelated deletions", () => {
    const existing = "IP-CIDR,192.0.2.3/32,DIRECT";
    const previous = JSON.stringify({
      prepend: [existing + ",no-resolve"],
      append: [existing],
      delete: ["MATCH,Old"],
    });
    const next = saveConnectionRule(
      previous,
      { type: "IP-CIDR", value: "192.0.2.3/32" },
      "Proxy",
    );
    expect(getConnectionRules(next)).toEqual([
      "IP-CIDR,192.0.2.3/32,Proxy,no-resolve",
    ]);
    expect(load(next)).toMatchObject({ delete: ["MATCH,Old"] });
  });

  it("compares the original version, asks the server to recheck the active profile and refreshes after commit", async () => {
    api.vergeInvoke.mockResolvedValue({ status: "valid" });
    const next = saveConnectionRule(
      "{}",
      { type: "DOMAIN", value: "app.example.com" },
      "DIRECT",
    );
    await expect(saveWebRules("lzc-rules:p", next, "{}", true)).resolves.toBe(
      true,
    );
    expect(api.vergeInvoke).toHaveBeenCalledWith("save_profile_rules", {
      index: "lzc-rules:p",
      requireActive: true,
      expected: {},
      extension: { prepend: ["DOMAIN,app.example.com,DIRECT"] },
    });
    expect(api.dispatchAppEvent.mock.calls).toEqual([
      ["verge://refresh-clash-config", null],
      ["verge://refresh-proxy-config", null],
    ]);
  });

  it("does not signal success on busy, stale or invalid saves", async () => {
    await expect(saveWebRules("id", "{}", undefined, false)).rejects.toThrow(
      /original/,
    );
    await expect(
      saveWebRules("id", "{}\n---\n{}", "{}", false),
    ).rejects.toThrow();
    expect(api.vergeInvoke).not.toHaveBeenCalled();
    api.vergeInvoke
      .mockResolvedValueOnce({ status: "busy" })
      .mockResolvedValueOnce({ status: "invalid", message: "stale" });
    await expect(saveWebRules("id", "{}", "{}", false)).resolves.toBe(false);
    await expect(saveWebRules("id", "{}", "{}", false)).rejects.toThrow(
      "stale",
    );
    expect(api.dispatchAppEvent).not.toHaveBeenCalled();
  });
});
