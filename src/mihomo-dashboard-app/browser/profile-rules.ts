import { load } from "js-yaml";

import { dispatchAppEvent, vergeInvoke } from "./runtime";

export async function saveWebRules(
  index: string,
  fileData: string,
  previous: string | undefined,
  requireActive: boolean,
) {
  if (previous === undefined)
    throw new Error("Missing original rule extension");
  const result = await vergeInvoke<{ status: string; message?: string }>(
    "save_profile_rules",
    {
      index,
      requireActive,
      expected: JSON.parse(previous),
      extension: load(fileData) ?? {},
    },
  );
  if (result.status === "invalid") throw new Error(result.message);
  if (result.status !== "valid") return false;
  dispatchAppEvent("verge://refresh-clash-config", null);
  dispatchAppEvent("verge://refresh-proxy-config", null);
  return true;
}
