import {
  controllerFetch,
  controllerJson,
  getLzcConfig,
  vergeInvoke,
} from "../runtime";

export type BaseConfig = IConfigData;
export interface ProxyProvider {
  name: string;
  type: string;
  proxies: IProxyItem[];
  updatedAt: string;
  vehicleType: string;
  subscriptionInfo?: {
    Upload: number;
    Download: number;
    Total: number;
    Expire: number;
  };
}

export interface RuleProvider {
  name: string;
  behavior: string;
  format: string;
  ruleCount: number;
  type: string;
  updatedAt: string;
  vehicleType: string;
}

export type Rule = {
  type: string;
  payload: string;
  proxy: string;
  size?: number;
};
export type RulesResponse = { rules: Rule[] };
export type Traffic = {
  up: number;
  down: number;
  upTotal: number;
  downTotal: number;
};
export type DelayProbeResult = {
  target: string;
  status: "success" | "timeout" | "network_error" | "target_unreachable";
  latencyMs?: number;
  delay: number;
  errorCode?: string;
  errorMessage?: string;
};
export type ProxyDelay = DelayProbeResult;
export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR" | "SILENT";
export type ConnectionFrame = IConnections;
export type Log = ILogItem;
export type Memory = { inuse: number; oslimit?: number };

const encodeName = (value: string) => encodeURIComponent(value);

const put = (path: string, body?: unknown) =>
  controllerFetch(path, {
    method: "PUT",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });

const deleteReq = (path: string) =>
  controllerFetch(path, {
    method: "DELETE",
  });

const wsBase = () => {
  const { mihomoBaseUrl, secret } = getLzcConfig();
  const url = new URL(
    mihomoBaseUrl.replace(/^\//, ""),
    window.location.origin.replace(/^http/, "ws"),
  );
  if (secret) {
    url.searchParams.set("token", secret);
  }
  return url;
};

type Decode<T> = (payload: Record<string, unknown>) => T | null;

export const normalizeTraffic = (value: unknown): Traffic => {
  const candidate = value && typeof value === "object" ? value : {};
  const record = candidate as Record<string, unknown>;
  const numberOrZero = (key: string) =>
    typeof record[key] === "number" && Number.isFinite(record[key])
      ? (record[key] as number)
      : 0;

  return {
    up: numberOrZero("up"),
    down: numberOrZero("down"),
    upTotal: numberOrZero("upTotal"),
    downTotal: numberOrZero("downTotal"),
  };
};

export class MihomoWebSocket<Frame extends object = object> {
  private static all = new Set<MihomoWebSocket>();
  private listeners = new Set<(frame: object) => void>();
  private errors = new Set<(message: string) => void>();
  private closed = false;

  private constructor(
    private socket: WebSocket,
    decode: Decode<Frame>,
  ) {
    MihomoWebSocket.all.add(this);
    socket.addEventListener("message", (event) => {
      if (this.closed) return;
      let value: unknown;
      try {
        value = JSON.parse(event.data);
      } catch {
        return;
      }
      if (!value || typeof value !== "object" || Array.isArray(value)) return;
      const frame = decode(value as Record<string, unknown>);
      if (frame) this.listeners.forEach((listener) => listener(frame));
    });
    const disconnected = () => {
      if (this.closed) return;
      this.errors.forEach((listener) => listener("Websocket error"));
      void this.close();
    };
    socket.addEventListener("close", disconnected);
    socket.addEventListener("error", disconnected);
  }

  addListener(listener: (frame: Frame) => void) {
    const receive = (value: object) => listener(value as Frame);
    this.listeners.add(receive);
    return () => this.listeners.delete(receive);
  }

  addErrorListener(listener: (message: string) => void) {
    this.errors.add(listener);
    return () => this.errors.delete(listener);
  }

  async close() {
    this.closed = true;
    this.listeners.clear();
    this.errors.clear();
    MihomoWebSocket.all.delete(this);
    if (this.socket.readyState === WebSocket.OPEN) this.socket.close();
  }

  private static async connect<T extends object>(
    pathWithQuery: string,
    decode: Decode<T>,
  ) {
    const [pathname, rawQuery = ""] = pathWithQuery.split("?", 2);
    const url = wsBase();
    url.pathname = `${url.pathname.replace(/\/$/, "")}${pathname}`;
    if (rawQuery) {
      const query = new URLSearchParams(rawQuery);
      query.forEach((value, key) => {
        url.searchParams.set(key, value);
      });
    }
    const socket = new WebSocket(url.toString());
    await new Promise<void>((resolve, reject) => {
      socket.addEventListener("open", () => resolve(), { once: true });
      socket.addEventListener(
        "error",
        () => reject(new Error("websocket connection failed")),
        {
          once: true,
        },
      );
    });
    return new MihomoWebSocket(socket, decode);
  }

  static connect_traffic() {
    return MihomoWebSocket.connect("/traffic", normalizeTraffic);
  }

  static connect_memory() {
    return MihomoWebSocket.connect<Memory>("/memory", ({ inuse, oslimit }) =>
      typeof inuse === "number"
        ? { inuse, oslimit: typeof oslimit === "number" ? oslimit : undefined }
        : null,
    );
  }

  static connect_connections_count() {
    return MihomoWebSocket.connect("/connections", ({ connections }) =>
      Array.isArray(connections)
        ? { count: connections.length }
        : connections === null
          ? { count: 0 }
          : null,
    );
  }

  static connect_connections() {
    return MihomoWebSocket.connect<ConnectionFrame>(
      "/connections",
      (data) =>
        // The throttled connection hook validates the full snapshot before publishing.
        ({
          ...data,
          connections: data.connections === null ? [] : data.connections,
        }) as ConnectionFrame,
    );
  }

  static connect_logs(level: LogLevel) {
    return MihomoWebSocket.connect<Log>(
      `/logs?level=${encodeURIComponent(level.toLowerCase())}`,
      ({ type, payload }) =>
        typeof type === "string" && typeof payload === "string"
          ? { type, payload }
          : null,
    );
  }

  static cleanupAll() {
    MihomoWebSocket.all.forEach((socket) => {
      socket.close().catch(() => {});
    });
    MihomoWebSocket.all.clear();
  }
}

export const getVersion = () =>
  controllerJson<{ version: string; meta?: boolean }>("/version");
export const getBaseConfig = async () => {
  const data = await controllerJson<BaseConfig>("/configs");
  return {
    ...data,
    mixedPort: data["mixed-port"],
    socksPort: data["socks-port"],
    redirPort: data["redir-port"],
    tproxyPort: data["tproxy-port"],
  };
};
export const getRules = async (): Promise<RulesResponse> => {
  const data = await controllerJson<RulesResponse>("/rules");
  return { rules: data.rules ?? [] };
};
export const getRuleProviders = async () => {
  const data = await controllerJson<{
    providers: Record<string, RuleProvider>;
  }>("/providers/rules");
  return { providers: data.providers ?? {} };
};
export const getProxies = () =>
  controllerJson<{ proxies: Record<string, IProxyItem> }>("/proxies");
export const getProxyProviders = () =>
  controllerJson<{ providers: Record<string, ProxyProvider> }>(
    "/providers/proxies",
  );
export const getConnections = () =>
  controllerJson<IConnections>("/connections");
export const closeAllConnections = async () => {
  await deleteReq("/connections");
};
export const closeConnection = async (id: string) => {
  await deleteReq(`/connections/${encodeName(id)}`);
};
export const selectNodeForGroup = async (group: string, proxy: string) => {
  const response = await put(`/proxies/${encodeName(group)}`, { name: proxy });
  if (!response.ok)
    throw new Error(`Proxy selection failed (HTTP ${response.status})`);
};
export const updateProxyProvider = async (provider: string) => {
  const response = await put(`/providers/proxies/${encodeName(provider)}`);
  if (!response.ok) {
    throw new Error(await response.text());
  }
};
export const updateRuleProvider = async (provider: string) => {
  const response = await put(`/providers/rules/${encodeName(provider)}`);
  if (!response.ok) {
    throw new Error(await response.text());
  }
};
export const healthcheckProxyProvider = async (provider: string) => {
  const response = await put(
    `/providers/proxies/${encodeName(provider)}/healthcheck`,
  );
  if (!response.ok) {
    throw new Error(await response.text());
  }
};
export const healthcheckNodeInProvider = async (
  provider: string,
  name: string,
  url = "http://cp.cloudflare.com",
  timeout = 10000,
): Promise<ProxyDelay> => {
  const result = await vergeInvoke<ProxyDelay>(
    "clash_api_get_provider_proxy_delay",
    { provider, name, url, timeout },
  );
  return {
    ...result,
    target: result.target || name,
    delay:
      typeof result.delay === "number"
        ? result.delay
        : typeof result.latencyMs === "number"
          ? result.latencyMs
          : 1_000_000,
  };
};
export const delayProxyByName = async (
  name: string,
  url = "http://cp.cloudflare.com",
  timeout = 10000,
): Promise<ProxyDelay> =>
  vergeInvoke<DelayProbeResult>("clash_api_get_proxy_delay", {
    name,
    url,
    timeout,
  }).then((result) => ({
    ...result,
    delay:
      typeof result.delay === "number"
        ? result.delay
        : typeof result.latencyMs === "number"
          ? result.latencyMs
          : 1_000_000,
  }));
export const delayGroup = delayProxyByName;
export const updateGeo = async () => {
  await vergeInvoke("update_geo", {});
};
export const upgradeCore = async () => {
  await vergeInvoke("upgrade_core", {});
};

export const unfixedProxy = async (name: string) => {
  const response = await deleteReq(`/group/${encodeName(name)}`);
  if (!response.ok) throw new Error(`Unfix failed (HTTP ${response.status})`);
};
