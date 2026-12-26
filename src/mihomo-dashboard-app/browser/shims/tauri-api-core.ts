import { normalizeDnsValidationOutcome } from "../dns-config";
import { leaveDefaultGlobalExit, switchWebProxy } from "../proxy-selection";
import {
  basename,
  createWebCommandResult,
  dispatchAppEvent,
  getWebActionPolicy,
  getUnsupportedWebFeatureMessage,
  getRegisteredFile,
  getLzcConfig,
  isWebCommandResult,
  isLzcWebRuntime,
  resolveAppFileUrl,
  saveBlob,
  textToBase64,
  vergeInvoke,
} from "../runtime";

import {
  normalizeSystemInfo,
  normalizeTestDelay,
} from "./web-command-contracts";

const maybeSerializeRegisteredPath = async (
  value: unknown,
): Promise<unknown> => {
  if (typeof value === "string") {
    const file = getRegisteredFile(value);
    if (file) {
      return {
        __registeredFile: true,
        name: file.name,
        content_b64: textToBase64(await file.text()),
      };
    }
    return value;
  }
  if (Array.isArray(value)) {
    return Promise.all(value.map((item) => maybeSerializeRegisteredPath(item)));
  }
  if (value && typeof value === "object") {
    const entries = await Promise.all(
      Object.entries(value as Record<string, unknown>).map(
        async ([key, item]) => [key, await maybeSerializeRegisteredPath(item)],
      ),
    );
    return Object.fromEntries(entries);
  }
  return value;
};

export const invoke = async <T>(
  cmd: string,
  args?: Record<string, unknown>,
): Promise<T> => {
  if (cmd === "notify_ui_ready" || cmd === "update_ui_stage") {
    return undefined as T;
  }
  if (cmd === "open_devtools") {
    const policy = getWebActionPolicy("devtools");
    return createWebCommandResult("unsupported", policy.reason, {
      policy,
    }) as T;
  }
  if (cmd === "open_web_url") {
    const url = typeof args?.url === "string" ? args.url : "";
    if (url) {
      window.open(url, "_blank", "noopener,noreferrer");
      return createWebCommandResult(
        "success",
        getWebActionPolicy("externalOpen").reason,
        { url },
      ) as T;
    }
    return createWebCommandResult("error", "URL is required.") as T;
  }
  if (
    cmd === "exit_app" ||
    cmd === "restart_app" ||
    cmd === "exit_lightweight_mode"
  ) {
    window.location.reload();
    return undefined as T;
  }
  if (cmd === "get_embedded_server_port") return 0 as T;
  if (cmd === "switch_proxy_node") {
    if (
      typeof args?.groupName !== "string" ||
      typeof args.proxyName !== "string" ||
      typeof args.unfix !== "boolean"
    ) {
      throw new Error("Invalid proxy selection");
    }
    await switchWebProxy(args.groupName, args.proxyName, args.unfix);
    dispatchAppEvent("verge://refresh-proxy-config", null);
    return null as T;
  }
  if (isLzcWebRuntime()) {
    if (cmd === "entry_lightweight_mode") {
      throw new Error(getUnsupportedWebFeatureMessage("lightweight-mode"));
    }
    if (
      cmd === "install_service" ||
      cmd === "uninstall_service" ||
      cmd === "reinstall_service" ||
      cmd === "repair_service"
    ) {
      throw new Error(getUnsupportedWebFeatureMessage("system-service"));
    }
    if (cmd === "invoke_uwp_tool") {
      throw new Error(getUnsupportedWebFeatureMessage("uwp-tool"));
    }
  }

  const payload = (await maybeSerializeRegisteredPath(args ?? {})) as Record<
    string,
    unknown
  >;
  const rawResult = await vergeInvoke<unknown>(cmd, payload);
  const result =
    cmd === "validate_dns_config"
      ? normalizeDnsValidationOutcome(rawResult)
      : cmd === "test_delay"
        ? normalizeTestDelay(rawResult)
        : cmd === "get_system_info"
          ? normalizeSystemInfo(rawResult)
          : rawResult;
  const resultRecord =
    result && typeof result === "object" && !Array.isArray(result)
      ? (result as Record<string, unknown>)
      : null;
  if (isWebCommandResult(result)) {
    return result as T;
  }

  if (
    cmd === "export_local_backup" &&
    typeof resultRecord?.filename === "string" &&
    typeof resultRecord.content_b64 === "string"
  ) {
    const buffer = Uint8Array.from(atob(resultRecord.content_b64), (char) =>
      char.charCodeAt(0),
    );
    saveBlob(
      new Blob([buffer], {
        type:
          typeof resultRecord.content_type === "string"
            ? resultRecord.content_type
            : "application/gzip",
      }),
      typeof resultRecord.download_name === "string"
        ? resultRecord.download_name
        : basename(resultRecord.filename),
    );
    return createWebCommandResult("success", "已开始下载备份文件。", {
      filename:
        typeof resultRecord.download_name === "string"
          ? resultRecord.download_name
          : basename(resultRecord.filename),
    }) as T;
  }

  if (
    cmd === "view_profile" &&
    typeof resultRecord?.filename === "string" &&
    typeof resultRecord.content === "string"
  ) {
    saveBlob(
      new Blob([resultRecord.content], {
        type:
          typeof resultRecord.content_type === "string"
            ? resultRecord.content_type
            : "text/plain; charset=utf-8",
      }),
      basename(resultRecord.filename),
    );
    return createWebCommandResult("success", "已开始下载配置文件。", {
      filename: basename(resultRecord.filename),
    }) as T;
  }

  if (cmd === "copy_clash_env") {
    const text =
      typeof result === "string"
        ? result
        : typeof resultRecord?.text === "string"
          ? resultRecord.text
          : "";
    if (!text) {
      return createWebCommandResult(
        "error",
        "未返回可复制的环境变量内容。",
      ) as T;
    }
    await navigator.clipboard.writeText(text);
    return createWebCommandResult("success", "环境变量已复制到剪贴板。", {
      text,
      policy: getWebActionPolicy("clipboard"),
    }) as T;
  }

  if (
    (cmd === "open_app_dir" ||
      cmd === "open_core_dir" ||
      cmd === "open_logs_dir") &&
    typeof resultRecord?.path === "string"
  ) {
    await navigator.clipboard.writeText(resultRecord.path);
    return createWebCommandResult(
      "degraded",
      getWebActionPolicy("directoryOpen").reason,
      {
        path: resultRecord.path,
        policy: getWebActionPolicy("directoryOpen"),
      },
    ) as T;
  }

  if (
    cmd === "export_diagnostic_info" &&
    typeof resultRecord?.filename === "string" &&
    typeof resultRecord.content_b64 === "string"
  ) {
    const buffer = Uint8Array.from(atob(resultRecord.content_b64), (char) =>
      char.charCodeAt(0),
    );
    saveBlob(
      new Blob([buffer], {
        type:
          typeof resultRecord.content_type === "string"
            ? resultRecord.content_type
            : "application/json",
      }),
      typeof resultRecord.download_name === "string"
        ? resultRecord.download_name
        : basename(resultRecord.filename),
    );
    return createWebCommandResult("success", "已开始下载诊断文件。", {
      filename:
        typeof resultRecord.download_name === "string"
          ? resultRecord.download_name
          : basename(resultRecord.filename),
    }) as T;
  }

  if (cmd === "copy_icon_file" && typeof resultRecord?.path === "string") {
    return resultRecord.path as T;
  }

  if (
    cmd === "patch_profiles_config" &&
    args?.profiles &&
    typeof args.profiles === "object"
  ) {
    const profiles = args.profiles as { current?: string };
    if (profiles.current) {
      dispatchAppEvent("profile-changed", profiles.current);
    }
    dispatchAppEvent("verge://refresh-clash-config", null);
    dispatchAppEvent("verge://refresh-proxy-config", null);
  }

  if (cmd === "patch_clash_mode") {
    if (args?.payload === "global") {
      await leaveDefaultGlobalExit().catch(() =>
        console.warn("Could not verify the default global exit"),
      );
    }
    dispatchAppEvent("verge://refresh-clash-config", null);
    dispatchAppEvent("verge://refresh-proxy-config", null);
  }
  if (cmd === "patch_clash_config") {
    if (typeof resultRecord?.secret === "string") {
      const mutableWindow = window as unknown as {
        __LZCAPP_MIHOMO__?: ReturnType<typeof getLzcConfig>;
      };
      mutableWindow.__LZCAPP_MIHOMO__ = {
        ...getLzcConfig(),
        secret: resultRecord.secret,
      };
    }
    dispatchAppEvent("verge://refresh-clash-config", null);
    dispatchAppEvent("verge://refresh-proxy-config", null);
  }

  if (
    cmd === "patch_verge_config" ||
    cmd === "apply_dns_config" ||
    cmd === "restart_core"
  ) {
    dispatchAppEvent("verge://refresh-clash-config", null);
    dispatchAppEvent("verge://refresh-proxy-config", null);
  }

  return result as T;
};

export const convertFileSrc = (path: string) => resolveAppFileUrl(path);

// Desktop streaming commands are unsupported by the Web runtime.
export class Channel<T> {
  onmessage: (message: T) => void = () => {};
}
