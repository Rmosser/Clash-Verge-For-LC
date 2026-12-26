import { load } from "js-yaml";

import { controllerJson, vergeInvoke } from "./runtime";
import {
  closeConnection,
  getConnections,
  getRules,
  selectNodeForGroup,
  unfixedProxy,
} from "./shims/tauri-plugin-mihomo-api";

type Group = { type: string; now?: string; all?: string[]; hidden?: boolean };
type Groups = Record<string, Group>;
type Scope = { type?: string; name?: string; proxies?: string[] };

const liveGroups = async () =>
  (await controllerJson<{ proxies: Groups }>("/proxies")).proxies;

export function parentSelector(
  name: string,
  scopes: Scope[],
  groups: Groups,
  rules: { proxy: string }[],
) {
  const selector = scopes.find(
    (s) =>
      s?.type === "select" &&
      s.name &&
      s.name !== "GLOBAL" &&
      Array.isArray(s.proxies) &&
      s.proxies.includes(name),
  )?.name;
  if (!selector || selector === name) return;
  const parent = groups[selector];
  if (
    parent?.type !== "Selector" ||
    parent.now === name ||
    !parent.all?.includes(name)
  )
    return;
  const seen = new Set<string>();
  for (const rule of rules) {
    let hop: string | undefined = rule.proxy;
    while (hop && !seen.has(hop)) {
      if (hop === name) return;
      seen.add(hop);
      hop = groups[hop]?.now;
    }
  }
  return selector;
}

async function followGroup(name: string) {
  const config = await controllerJson<{ mode: string }>("/configs");
  if (config.mode !== "rule") return;
  const runtime = load(await vergeInvoke<string>("get_runtime_yaml", {})) as {
    "proxy-groups"?: Scope[];
  } | null;
  const scopes = runtime?.["proxy-groups"];
  if (!Array.isArray(scopes)) return;
  const [groups, { rules }] = await Promise.all([liveGroups(), getRules()]);
  const parent = parentSelector(name, scopes, groups, rules);
  if (parent) await selectNodeForGroup(parent, name);
  return parent;
}

export async function switchWebProxy(
  group: string,
  proxy: string,
  unfix: boolean,
) {
  const settings = await vergeInvoke<{
    auto_switch_selector_group?: boolean;
    auto_close_connection?: boolean;
  }>("get_verge_config", {});
  const autoClose = settings.auto_close_connection ?? true;
  const previous = autoClose
    ? (await liveGroups().catch(() => undefined))?.[group]?.now
    : undefined;
  let followed: string | undefined;
  if (unfix) await unfixedProxy(group);
  else await selectNodeForGroup(group, proxy);

  // Selection has committed. Optional follow-up failures cannot undo it.
  if (!unfix && group === "GLOBAL") {
    await vergeInvoke("record_selected_node", {
      groupName: group,
      node: proxy,
    }).catch(() => console.warn("Failed to remember the GLOBAL selection"));
  } else if (!unfix && settings.auto_switch_selector_group !== false) {
    const parent = await followGroup(group).catch(() => {
      console.warn("Could not verify or update the parent selector");
    });
    if (parent && autoClose) followed = parent;
  }
  const changed = previous && (unfix || previous !== proxy);
  if (changed || followed) {
    const snapshot = await getConnections().catch(() => undefined);
    await Promise.allSettled(
      (snapshot?.connections ?? [])
        // Leave other groups using the same node and new connections alone.
        .filter(
          ({ chains }) =>
            (changed && chains?.includes(group) && chains.includes(previous)) ||
            (followed && chains?.includes(followed) && !chains.includes(group)),
        )
        .map((row) => closeConnection(row.id)),
    );
  }
}

export function globalExitTarget(groups: Groups) {
  const global = groups.GLOBAL;
  const builtin = (name: string) => name === "DIRECT" || name === "REJECT";
  if (!global?.now || !builtin(global.now)) return;
  const members = global.all?.filter(
    (name) => name !== "GLOBAL" && !builtin(name),
  );
  return (
    members?.find((name) => groups[name]?.all && !groups[name].hidden) ??
    members?.[0]
  );
}

export async function leaveDefaultGlobalExit() {
  const profiles = await vergeInvoke<IProfilesConfig>("get_profiles", {});
  const current = profiles.items?.find((p) => p.uid === profiles.current);
  if (!current || current.selected?.some((p) => p.name === "GLOBAL")) return;
  const target = globalExitTarget(await liveGroups());
  if (target) await selectNodeForGroup("GLOBAL", target);
}
