import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  globalExitTarget,
  leaveDefaultGlobalExit,
  parentSelector,
  switchWebProxy,
} from "./proxy-selection";

const api = vi.hoisted(() => ({
  controllerJson: vi.fn(),
  vergeInvoke: vi.fn(),
  getRules: vi.fn(),
  getConnections: vi.fn(),
  selectNodeForGroup: vi.fn(),
  unfixedProxy: vi.fn(),
  closeConnection: vi.fn(),
}));
vi.mock("./runtime", () => api);
vi.mock("./shims/tauri-plugin-mihomo-api", () => api);

const scopes = [
  { type: "select", name: "GLOBAL", proxies: ["Child"] },
  { type: "select", name: "Primary", proxies: ["A", "Child"] },
  { type: "select", name: "Backup", proxies: ["Child"] },
];
const groups = {
  Primary: { type: "Selector", now: "A", all: ["A", "Child"] },
  Child: { type: "Selector", now: "A", all: ["A", "B"] },
  GLOBAL: { type: "Selector", now: "DIRECT", all: ["DIRECT", "A", "Primary"] },
};

describe("Web proxy selection", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.controllerJson.mockImplementation(async (path) =>
      path === "/configs" ? { mode: "rule" } : { proxies: groups },
    );
    api.vergeInvoke.mockImplementation(async (cmd) =>
      cmd === "get_runtime_yaml"
        ? JSON.stringify({ "proxy-groups": scopes })
        : {},
    );
    api.getRules.mockResolvedValue({ rules: [{ proxy: "Primary" }] });
    api.getConnections.mockResolvedValue({ connections: [] });
  });

  it("follows the first eligible selector only when the rules miss the child", () => {
    const rules = [{ proxy: "Primary" }];
    expect(parentSelector("Child", scopes, groups, rules)).toBe("Primary");
    expect(
      parentSelector("Child", scopes, groups, [{ proxy: "Child" }]),
    ).toBeUndefined();
    const nested = { ...groups, Other: { type: "Selector", now: "Child" } };
    expect(
      parentSelector("Child", scopes, nested, [{ proxy: "Other" }]),
    ).toBeUndefined();
  });

  it("bounds loops and rejects stale selector membership", () => {
    const loop = { ...groups, A: { type: "Selector", now: "Primary" } };
    expect(parentSelector("Child", scopes, loop, [{ proxy: "Primary" }])).toBe(
      "Primary",
    );
    for (const primary of [
      { ...groups.Primary, type: "URLTest" },
      { ...groups.Primary, now: "Child" },
      { ...groups.Primary, all: ["A"] },
    ]) {
      expect(
        parentSelector("Child", scopes, { ...groups, Primary: primary }, []),
      ).toBeUndefined();
    }
  });

  it("closes stale paths only, including the old parent after an automatic switch", async () => {
    api.getConnections.mockResolvedValue({
      connections: [
        { id: "old-child", chains: ["A", "Child"] },
        { id: "old-parent", chains: ["A", "Primary"] },
        { id: "new", chains: ["B", "Child", "Primary"] },
        { id: "other", chains: ["A", "Other"] },
      ],
    });
    await switchWebProxy("Child", "B", false);
    expect(api.selectNodeForGroup.mock.calls).toEqual([
      ["Child", "B"],
      ["Primary", "Child"],
    ]);
    expect(api.closeConnection.mock.calls).toEqual([
      ["old-child"],
      ["old-parent"],
    ]);
  });

  it("honors explicit opt-outs and non-rule mode", async () => {
    api.vergeInvoke.mockResolvedValueOnce({
      auto_close_connection: false,
      auto_switch_selector_group: false,
    });
    await switchWebProxy("Child", "B", false);
    expect(api.controllerJson).not.toHaveBeenCalled();
    api.controllerJson.mockResolvedValue({ mode: "global", proxies: groups });
    await switchWebProxy("Child", "B", false);
    expect(api.selectNodeForGroup.mock.calls).toEqual([
      ["Child", "B"],
      ["Child", "B"],
    ]);
    expect(api.getRules).not.toHaveBeenCalled();
  });

  it("unfixes without following and propagates a rejected primary action", async () => {
    await switchWebProxy("Child", "B", true);
    expect(api.unfixedProxy).toHaveBeenCalledWith("Child");
    expect(api.selectNodeForGroup).not.toHaveBeenCalled();
    api.selectNodeForGroup.mockRejectedValueOnce(new Error("rejected"));
    await expect(switchWebProxy("Child", "B", false)).rejects.toThrow(
      "rejected",
    );
    expect(api.getRules).not.toHaveBeenCalled();
  });

  it("prefers a visible group, leaves a working selection intact and avoids a loop", () => {
    expect(globalExitTarget(groups)).toBe("Primary");
    expect(
      globalExitTarget({ ...groups, GLOBAL: { ...groups.GLOBAL, now: "A" } }),
    ).toBeUndefined();
    expect(
      globalExitTarget({
        GLOBAL: { ...groups.GLOBAL, all: ["REJECT", "GLOBAL", "DIRECT"] },
      }),
    ).toBeUndefined();
  });

  it("remembers manual GLOBAL exits and never overrides them on a mode change", async () => {
    await switchWebProxy("GLOBAL", "DIRECT", false);
    expect(api.vergeInvoke).toHaveBeenCalledWith("record_selected_node", {
      groupName: "GLOBAL",
      node: "DIRECT",
    });
    api.vergeInvoke.mockResolvedValueOnce({
      current: "p",
      items: [{ uid: "p", selected: [{ name: "GLOBAL", now: "DIRECT" }] }],
    });
    await leaveDefaultGlobalExit();
    expect(api.selectNodeForGroup).toHaveBeenCalledTimes(1);
    api.vergeInvoke.mockResolvedValueOnce({
      current: "p",
      items: [{ uid: "p" }],
    });
    await leaveDefaultGlobalExit();
    expect(api.selectNodeForGroup).toHaveBeenLastCalledWith(
      "GLOBAL",
      "Primary",
    );
  });
});
