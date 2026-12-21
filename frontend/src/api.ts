// 侧车 HTTP 客户端。GUI 只认这层，不直接 fetch——
// token、错误形态、SSE 解析都收在这里，页面只管显示诚实的状态。

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export class SidecarError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;
  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.code = body.code;
    this.details = body.details ?? {};
  }
}

/** 连不上和 token 错是两回事，UI 必须分开说，所以单独一种错误。 */
export class SidecarUnreachable extends Error {
  constructor(cause: string) {
    super(`侧车没响应（${cause}）。它可能没启动，或者端口/代理不对。`);
  }
}

export interface Job {
  id: string;
  kind: string;
  label: string;
  status: "queued" | "running" | "done" | "failed";
  progress: number | null;
  message: string;
  result: Record<string, unknown> | null;
  error: { code: string; message: string } | null;
  created_at: number;
  updated_at: number;
  task_id?: string;
}

export interface SidecarEvent {
  kind: string;
  data: Record<string, unknown>;
  ts: number;
}

const TOKEN_KEY = "gg-agent-token";

// 开发模式：Vite 把 /api 等代理到侧车（vite.config.ts），base 留空就是同源。
// Tauri：Rust spawn 侧车后经 sidecar_info 命令把真地址和 token 给我们，只存内存。
let base = (import.meta.env?.VITE_GG_API as string | undefined) ?? "";
let memoryToken: string | null = null;

export function getToken(): string {
  if (memoryToken !== null) return memoryToken;
  try {
    return (
      localStorage.getItem(TOKEN_KEY) ??
      ((import.meta.env?.VITE_GG_TOKEN as string | undefined) || "")
    );
  } catch {
    return (import.meta.env?.VITE_GG_TOKEN as string | undefined) || "";
  }
}

export function setToken(token: string): void {
  memoryToken = null;
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    memoryToken = token;
  }
}

export function getBase(): string {
  return base;
}

/** Tauri 里向 Rust 要侧车地址+token；纯浏览器里什么都不做，走 Vite 代理。 */
export async function initSidecar(): Promise<"tauri" | "browser"> {
  const w = globalThis as Record<string, unknown>;
  if (!w.__TAURI_INTERNALS__) return "browser";
  const { invoke } = await import("@tauri-apps/api/core");
  const info = await invoke<{ base_url: string; token: string }>("sidecar_info");
  base = info.base_url;
  memoryToken = info.token; // 不落 localStorage：每次启动都是新 token
  return "tauri";
}

export async function request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  let resp: Response;
  try {
    resp = await fetch(base + path, {
      method,
      headers: {
        "Content-Type": "application/json",
        "X-GG-Token": getToken(),
      },
      body: method === "POST" ? JSON.stringify(body ?? {}) : undefined,
    });
  } catch (e) {
    throw new SidecarUnreachable(e instanceof Error ? e.message : String(e));
  }
  const data = (await resp.json().catch(() => null)) as
    | { error?: ApiErrorBody }
    | T
    | null;
  if (!resp.ok) {
    const err = (data as { error?: ApiErrorBody } | null)?.error;
    throw new SidecarError(resp.status, err ?? { code: "http_error", message: `HTTP ${resp.status}` });
  }
  return data as T;
}

export const api = {
  status: () => request<Record<string, any>>("GET", "/api/status"),
  files: (zone: string) => request<{ files: any[] }>("GET", `/api/files?zone=${zone}`),
  games: () => request<{ games: any[] }>("GET", "/api/library/games"),
  scan: () => request<{ games: any[] }>("POST", "/api/library/scan"),
  storage: () => request<Record<string, any>>("GET", "/api/library/storage"),
  junk: () => request<{ junk: any[] }>("GET", "/api/library/junk"),
  deploy: (extracted: string, game_name: string) =>
    request<any>("POST", "/api/library/deploy", { extracted, game_name }),
  extractPlan: (archive: string, password?: string) =>
    request<Record<string, any>>("POST", "/api/extract/plan", { archive, password }),
  extractJob: (archive: string, password?: string, deploy_as?: string) =>
    request<{ job: Job }>("POST", "/api/extract/jobs", { archive, password, deploy_as }),
  jobs: () => request<{ jobs: Job[] }>("GET", "/api/jobs"),
  detect: (text: string) => request<Record<string, any>>("POST", "/api/downloads/detect", { text }),
  download: (text: string, expected_sha256?: string) =>
    request<{ job: Job }>("POST", "/api/downloads", { text, expected_sha256 }),
  downloads: () => request<Record<string, any>>("GET", "/api/downloads"),
  cleanupPlan: (paths?: string[]) =>
    request<Record<string, any>>("POST", "/api/cleanup/plan", paths ? { paths } : {}),
  cleanupConfirm: (plan_id: string) =>
    request<any>("POST", "/api/cleanup/confirm", { plan_id, confirmed: true }),
  cleanupExecute: (plan_id: string, confirmation_token: string) =>
    request<any>("POST", "/api/cleanup/execute", { plan_id, confirmation_token }),
  uninstallPlan: (game: string) => request<Record<string, any>>("POST", "/api/uninstall/plan", { game }),
  uninstallConfirm: (plan_id: string) =>
    request<any>("POST", "/api/uninstall/confirm", { plan_id, confirmed: true }),
  uninstallExecute: (plan_id: string, confirmation_token: string) =>
    request<any>("POST", "/api/uninstall/execute", { plan_id, confirmation_token }),
  parseShare: (text: string, game_version?: string) =>
    request<Record<string, any>>("POST", "/api/translate/parse-share", { text, game_version }),
  engine: (game: string) => request<Record<string, any>>("POST", "/api/translate/engine", { game }),
  // 密码库：列表后端就不解密，所以这里也拿不到明文；明文只有 reveal
  // 一条路，密码只出现在 POST 请求体里，绝不拼进 URL（URL 会进各种日志）。
  passwords: () => request<VaultState>("GET", "/api/passwords"),
  addPassword: (site_pattern: string, password: string, note?: string) =>
    request<{ entry: PasswordEntry }>("POST", "/api/passwords", { site_pattern, password, note }),
  revealPassword: (id: number) =>
    request<{ id: number; password: string }>("POST", `/api/passwords/${id}/reveal`),
  deletePassword: (id: number) =>
    request<{ deleted: number; keyring_cleared: boolean; detail: string }>(
      "POST",
      `/api/passwords/${id}/delete`,
    ),
  checkPasswords: () =>
    request<{ total: number; readable: number; unreadable_ids: number[] }>(
      "POST",
      "/api/passwords/check",
    ),
  prelaunch: (game: string, target_path?: string) =>
    request<Record<string, any>>("POST", "/api/library/prelaunch", {
      game,
      ...(target_path ? { target_path } : {}),
    }),
};

/** 密码条目的元数据。没有明文、没有长度——后端列表根本不解密。 */
export interface PasswordEntry {
  id: number;
  site_pattern: string;
  source: string;
  note: string;
  created_at: string;
}

export interface VaultState {
  entries: PasswordEntry[];
  backend: { name: string | null; available: boolean; detail: string };
  builtin: { patterns: number; entries: number; path: string; error: string | null; detail: string };
}

/** 这次失败是不是「包加密了、库里没有」？是的话 UI 该把人引到加密码。 */
export function passwordGuidance(e: unknown): { unreadable: number } | null {
  if (!(e instanceof SidecarError) || e.code !== "password_required") return null;
  const n = e.details.vault_unreadable;
  return { unreadable: typeof n === "number" ? n : 0 };
}

/** 从 SSE 文本缓冲里切出完整帧。纯函数，单独测——分帧错一位进度就全乱。 */
export function parseSseBuffer(buffer: string): { events: SidecarEvent[]; rest: string } {
  const events: SidecarEvent[] = [];
  let rest = buffer;
  let idx: number;
  while ((idx = rest.indexOf("\n\n")) >= 0) {
    const frame = rest.slice(0, idx);
    rest = rest.slice(idx + 2);
    for (const line of frame.split("\n")) {
      if (line.startsWith("data: ")) {
        try {
          events.push(JSON.parse(line.slice(6)) as SidecarEvent);
        } catch {
          // 一帧坏了不该杀掉整条流
        }
      }
    }
  }
  return { events, rest };
}

export type StreamState = "connected" | "unauthorized" | "unreachable" | "closed";

/**
 * SSE 订阅。用 fetch 流而不是 EventSource：EventSource 带不了
 * X-GG-Token 头，把 token 塞 URL 查询串会进各种日志，不干。
 */
export function subscribeEvents(
  onEvent: (e: SidecarEvent) => void,
  onState: (s: StreamState) => void,
): () => void {
  const ctrl = new AbortController();
  (async () => {
    let resp: Response;
    try {
      resp = await fetch(base + "/events", {
        headers: { "X-GG-Token": getToken() },
        signal: ctrl.signal,
      });
    } catch {
      if (!ctrl.signal.aborted) onState("unreachable");
      return;
    }
    if (resp.status === 401) return onState("unauthorized");
    if (!resp.ok || !resp.body) return onState("unreachable");
    onState("connected");
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parsed = parseSseBuffer(buffer);
        buffer = parsed.rest;
        parsed.events.forEach(onEvent);
      }
      if (!ctrl.signal.aborted) onState("closed");
    } catch {
      if (!ctrl.signal.aborted) onState("closed");
    }
  })();
  return () => ctrl.abort();
}

export function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "未知";
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n;
  let i = -1;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`;
}

export function errorText(e: unknown): string {
  if (e instanceof SidecarError) return `[${e.code}] ${e.message}`;
  return e instanceof Error ? e.message : String(e);
}
