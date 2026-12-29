// 侧车 HTTP 客户端。GUI 只认这层，不直接 fetch——
// token、错误形态、SSE 解析都收在这里，页面只管显示诚实的状态。

import type {
  ActionPlan, PanEntry,
  ApiEndpoints, ApiErrorBody, ApiRequest, ApiResponse, JobsQuery, PwdLibraryFlags, SidecarEvent, SidecarInfo, Zone,
} from "./types/api";

export type { ApiErrorBody, Job, SidecarEvent } from "./types/api";

// api 层要在「消息构造时」就拿到当前语言的文案（Error.message 建好就固定），
// 又不能反向 import i18n（会循环）。这里放一个模块级翻译钩子：
// 默认恒等（中文原文），I18nProvider 在语言变化时经 setApiTranslator 注入当前翻译器。
type ApiTranslate = (key: string, params?: Record<string, string | number | boolean | null | undefined>) => string;
let apiTranslate: ApiTranslate = key => key;
export function setApiTranslator(next: ApiTranslate): void { apiTranslate = next; }
const t = ((key: string, params?: Record<string, string | number | boolean | null | undefined>) => apiTranslate(key, params)) as ApiTranslate;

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
    super(t("侧车没响应（{cause}）。它可能没启动，或者端口/代理不对。", { cause }));
  }
}

// token 每次启动自动随机生成，用户不用填：桌面版由 Rust 经 sidecar_info
// 传进内存；浏览器开发模式由 Vite 代理在服务端注入，浏览器里根本没有。
let base = (import.meta.env?.VITE_GG_API as string | undefined) ?? "";
let memoryToken: string | null = null;
let readyWaiters: Set<() => void> | null = new Set();
function markSidecarReady(): void {
  readyWaiters?.forEach(done => done());
  readyWaiters = null;
}
// 纯浏览器（含单元测试）没有桌面壳，不需要等注入；只有 Tauri 才等 initSidecar。
if (!(globalThis as Record<string, unknown>).__TAURI_INTERNALS__) markSidecarReady();

/** 等待桌面壳把侧车地址/token 注入完成；纯浏览器模式也会在 initSidecar 后立刻就绪。
 *  Tauri 下 tauri.localhost 对 /api/* 会回 SPA 的 index.html，抢跑会拿到 HTML 而非 JSON。 */
export function sidecarReady(signal?: AbortSignal): Promise<void> {
  if (!readyWaiters) return Promise.resolve();
  // 桌面壳可能一直未就绪。取消时移除等待者，避免重试积压或就绪后补发旧请求。
  return new Promise((resolve, reject) => {
    const done = () => {
      signal?.removeEventListener("abort", cancel);
      resolve();
    };
    const cancel = () => {
      readyWaiters?.delete(done);
      reject(new DOMException("Aborted", "AbortError"));
    };
    if (signal?.aborted) return cancel();
    readyWaiters?.add(done);
    signal?.addEventListener("abort", cancel, { once: true });
  });
}

export function getToken(): string {
  return memoryToken ?? "";
}

export function setToken(token: string): void {
  memoryToken = token;
}

export function getBase(): string {
  return base;
}

/** Tauri 里向 Rust 要侧车地址+token；纯浏览器里什么都不做，走 Vite 代理。 */
export async function initSidecar(): Promise<"tauri" | "browser"> {
  try {
    const w = globalThis as Record<string, unknown>;
    if (!w.__TAURI_INTERNALS__) return "browser";
    const { invoke } = await import("@tauri-apps/api/core");
    const info = await invoke<SidecarInfo>("sidecar_info");
    base = info.base_url;
    memoryToken = info.token; // 不落 localStorage：每次启动都是新 token
    return "tauri";
  } finally {
    markSidecarReady();
  }
}

// 取消既不是侧车离线，也不是 JSON 损坏。部分 WebView 在取消时只抛 TypeError。
function checkAbort(signal?: AbortSignal, error?: unknown): void {
  if (typeof error === "object" && error !== null && "name" in error && error.name === "AbortError") throw error;
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
}

export async function request<T>(
  method: "GET" | "POST" | "PATCH", path: string, body?: unknown, signal?: AbortSignal,
): Promise<T> {
  await sidecarReady(signal);
  checkAbort(signal);
  let resp: Response;
  try {
    resp = await fetch(base + path, {
      method,
      headers: {
        "Content-Type": "application/json",
        "X-GG-Token": getToken(),
      },
      ...(method !== "GET" ? { body: JSON.stringify(body ?? {}) } : {}),
      ...(signal ? { signal } : {}),
    });
  } catch (e) {
    checkAbort(signal, e);
    throw new SidecarUnreachable(e instanceof Error ? e.message : String(e));
  }
  checkAbort(signal);
  let data: { error?: ApiErrorBody } | T | null;
  try {
    data = (await resp.json()) as { error?: ApiErrorBody } | T | null;
  } catch (e) {
    checkAbort(signal, e);
    // 非 JSON 响应（典型是 Tauri 把 /api/* 回退成 index.html）必须报错，不能静默返回 null。
    throw new SidecarError(resp.status, { code: "invalid_response", message: `HTTP ${resp.status} (non-JSON response)` });
  }
  checkAbort(signal);
  if (!resp.ok) {
    const err = (data as { error?: ApiErrorBody } | null)?.error;
    throw new SidecarError(resp.status, err ?? { code: "http_error", message: `HTTP ${resp.status}` });
  }
  return data as T;
}

function post<K extends keyof ApiEndpoints>(path: string, body: ApiRequest<K>, signal?: AbortSignal) {
  return request<ApiResponse<K>>("POST", path, body, signal);
}

// ── 外部导入壁纸仓库（磁盘存储 + Range 播放，支持 >1GB 视频）──────────────
export type WallpaperItem = {
  id: string;
  name: string;
  kind: "image" | "animated" | "video" | "web";
  ext: string;
  mime: string;
  size: number;
  poster: string;
  width: number;
  height: number;
  created_at: number;
  /** 网页类壁纸（Wallpaper Engine type=web）：站点入口文件与能力路径密钥 */
  entry?: string;
  site_key?: string;
  files?: number;
};

declare const __GG_SIDECAR_ORIGIN__: string | undefined;

/** 侧车直连源：网页壁纸 iframe 必须走独立源（8765），不能走同源 Vite 代理，
 *  否则壁纸脚本能借代理注入的 token 调用应用 API。 */
export function sidecarOrigin(): string {
  if (base) return base.replace(/\/+$/, "");
  return (typeof __GG_SIDECAR_ORIGIN__ === "string" && __GG_SIDECAR_ORIGIN__) || "http://127.0.0.1:8765";
}

/** 网页类壁纸站点入口 URL：路径里的 site_key 就是能力凭证，iframe 内相对路径资源自动继承。 */
export function wallpaperSiteUrl(item: Pick<WallpaperItem, "id" | "site_key" | "entry">): string {
  const entry = (item.entry || "index.html").split("/").map(encodeURIComponent).join("/");
  return `${sidecarOrigin()}/api/wallpapers/${encodeURIComponent(item.id)}/site/${encodeURIComponent(item.site_key ?? "")}/${entry}`;
}

/** 壁纸媒体 URL：<video src> / CSS url() 可直接加载；Tauri 直连侧车时附 token 参数。 */
export function wallpaperMediaUrl(id: string): string {
  const p = `${base}/api/wallpapers/${encodeURIComponent(id)}/file`;
  return memoryToken ? `${p}?token=${encodeURIComponent(memoryToken)}` : p;
}

export function listWallpapers(): Promise<{ items: WallpaperItem[] }> {
  return request("GET", "/api/wallpapers");
}

/** 原始二进制流式上传（不把文件转成 JSON/base64，几 GB 视频也能传）。
 *  用 XMLHttpRequest 而不是 fetch：只有 XHR 的 upload.onprogress 能给出真实已上传字节数。 */
export function uploadWallpaperFile(
  blob: Blob, name: string, kind: string, width = 0, height = 0,
  onProgress?: (loaded: number, total: number) => void,
): Promise<{ item: WallpaperItem }> {
  const params = new URLSearchParams({ name, kind, width: String(width), height: String(height) });
  return sidecarReady().then(() => new Promise<{ item: WallpaperItem }>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${base}/api/wallpapers/upload?${params.toString()}`);
    xhr.setRequestHeader("Content-Type", blob.type || "application/octet-stream");
    const token = getToken();
    if (token) xhr.setRequestHeader("X-GG-Token", token);
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) onProgress?.(event.loaded, event.total);
    };
    xhr.onload = () => {
      type UploadResp = { item?: WallpaperItem; error?: ApiErrorBody };
      let data: UploadResp | null = null;
      try { data = JSON.parse(xhr.responseText) as UploadResp | null; } catch { /* 非 JSON 响应按 HTTP 错误处理 */ }
      if (xhr.status >= 200 && xhr.status < 300 && data?.item) {
        resolve({ item: data.item });
        return;
      }
      reject(new SidecarError(xhr.status || 500, data?.error ?? { code: "http_error", message: `HTTP ${xhr.status}` }));
    };
    xhr.onerror = () => reject(new SidecarUnreachable(t("上传请求失败")));
    xhr.onabort = () => reject(new Error(t("上传已取消")));
    try { xhr.send(blob); }
    catch (e) { reject(new SidecarUnreachable(e instanceof Error ? e.message : String(e))); }
  }));
}

export function saveWallpaperPoster(id: string, poster: string): Promise<{ item: WallpaperItem }> {
  return request("POST", "/api/wallpapers/meta", { id, poster });
}

// ── 网页类 Wallpaper Engine 壁纸：整站目录导入（begin → 逐文件上传 → commit/abort）──
export type WallpaperSiteSession = { id: string; site_key: string; name: string };

export function beginWallpaperSite(name: string): Promise<WallpaperSiteSession> {
  return request("POST", "/api/wallpapers/site/begin", { name });
}

/** 原始二进制上传站点里的单个文件；用 XHR upload.onprogress 报真实已发送字节。 */
export function uploadWallpaperSiteFile(
  id: string, key: string, relPath: string, blob: Blob,
  onProgress?: (loaded: number, total: number) => void,
): Promise<{ file: { path: string; size: number; files: number; bytes: number } }> {
  const q = new URLSearchParams({ key, path: relPath });
  return sidecarReady().then(() => new Promise<{ file: { path: string; size: number; files: number; bytes: number } }>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${base}/api/wallpapers/site/${encodeURIComponent(id)}/file?${q.toString()}`);
    xhr.setRequestHeader("Content-Type", blob.type || "application/octet-stream");
    const token = getToken();
    if (token) xhr.setRequestHeader("X-GG-Token", token);
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) onProgress?.(event.loaded, event.total);
    };
    xhr.onload = () => {
      type UploadResp = { file?: { path: string; size: number; files: number; bytes: number }; error?: ApiErrorBody };
      let data: UploadResp | null = null;
      try { data = JSON.parse(xhr.responseText) as UploadResp | null; } catch { /* 非 JSON 响应按 HTTP 错误处理 */ }
      if (xhr.status >= 200 && xhr.status < 300 && data?.file) {
        resolve({ file: data.file });
        return;
      }
      reject(new SidecarError(xhr.status || 500, data?.error ?? { code: "http_error", message: `HTTP ${xhr.status}` }));
    };
    xhr.onerror = () => reject(new SidecarUnreachable(t("上传请求失败")));
    xhr.onabort = () => reject(new Error(t("上传已取消")));
    try { xhr.send(blob); }
    catch (e) { reject(new SidecarUnreachable(e instanceof Error ? e.message : String(e))); }
  }));
}

export function commitWallpaperSite(
  id: string,
  body: { key: string; name: string; entry: string; poster?: string; width?: number; height?: number },
): Promise<{ item: WallpaperItem }> {
  return request("POST", `/api/wallpapers/site/${encodeURIComponent(id)}/commit`, body);
}

export function abortWallpaperSite(id: string, key: string): Promise<{ ok: boolean }> {
  return request("POST", `/api/wallpapers/site/${encodeURIComponent(id)}/abort`, { key });
}

export type WallpaperDeleteJob = {
  id: string;
  wallpaper_id: string;
  name: string;
  status: "queued" | "running" | "done" | "error";
  progress: number;
  stage: string;
  error: string | null;
  error_code: string | null;
  created_at: number;
  updated_at: number;
};

/** 提交后台卸载任务（幂等：同一壁纸重复提交返回同一个任务），立即返回可轮询的进度对象。 */
export function startWallpaperDelete(id: string): Promise<{ job: WallpaperDeleteJob }> {
  return request("POST", "/api/wallpapers/delete", { id });
}

export function getWallpaperJob(jobId: string): Promise<{ job: WallpaperDeleteJob }> {
  return request("GET", `/api/wallpapers/jobs/${encodeURIComponent(jobId)}`);
}

export function listWallpaperJobs(): Promise<{ jobs: WallpaperDeleteJob[] }> {
  return request("GET", "/api/wallpapers/jobs");
}

// ── 外部导入壁纸仓库（磁盘存储 + Range 播放，支持 >1GB 视频）──────────────
export type WallpaperItem = {
  id: string;
  name: string;
  kind: "image" | "animated" | "video";
  ext: string;
  mime: string;
  size: number;
  poster: string;
  width: number;
  height: number;
  created_at: number;
};

/** 壁纸媒体 URL：<video src> / CSS url() 可直接加载；Tauri 直连侧车时附 token 参数。 */
export function wallpaperMediaUrl(id: string): string {
  const p = `${base}/api/wallpapers/${encodeURIComponent(id)}/file`;
  return memoryToken ? `${p}?token=${encodeURIComponent(memoryToken)}` : p;
}

export function listWallpapers(): Promise<{ items: WallpaperItem[] }> {
  return request("GET", "/api/wallpapers");
}

/** 原始二进制流式上传（不把文件转成 JSON/base64，几 GB 视频也能传）。
 *  用 XMLHttpRequest 而不是 fetch：只有 XHR 的 upload.onprogress 能给出真实已上传字节数。 */
export function uploadWallpaperFile(
  blob: Blob, name: string, kind: string, width = 0, height = 0,
  onProgress?: (loaded: number, total: number) => void,
): Promise<{ item: WallpaperItem }> {
  const params = new URLSearchParams({ name, kind, width: String(width), height: String(height) });
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${base}/api/wallpapers/upload?${params.toString()}`);
    xhr.setRequestHeader("Content-Type", blob.type || "application/octet-stream");
    const token = getToken();
    if (token) xhr.setRequestHeader("X-GG-Token", token);
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) onProgress?.(event.loaded, event.total);
    };
    xhr.onload = () => {
      type UploadResp = { item?: WallpaperItem; error?: ApiErrorBody };
      let data: UploadResp | null = null;
      try { data = JSON.parse(xhr.responseText) as UploadResp | null; } catch { /* 非 JSON 响应按 HTTP 错误处理 */ }
      if (xhr.status >= 200 && xhr.status < 300 && data?.item) {
        resolve({ item: data.item });
        return;
      }
      reject(new SidecarError(xhr.status || 500, data?.error ?? { code: "http_error", message: `HTTP ${xhr.status}` }));
    };
    xhr.onerror = () => reject(new SidecarUnreachable("上传请求失败"));
    xhr.onabort = () => reject(new Error("上传已取消"));
    try { xhr.send(blob); }
    catch (e) { reject(new SidecarUnreachable(e instanceof Error ? e.message : String(e))); }
  });
}

export function saveWallpaperPoster(id: string, poster: string): Promise<{ item: WallpaperItem }> {
  return request("POST", "/api/wallpapers/meta", { id, poster });
}

export type WallpaperDeleteJob = {
  id: string;
  wallpaper_id: string;
  name: string;
  status: "queued" | "running" | "done" | "error";
  progress: number;
  stage: string;
  error: string | null;
  error_code: string | null;
  created_at: number;
  updated_at: number;
};

/** 提交后台卸载任务（幂等：同一壁纸重复提交返回同一个任务），立即返回可轮询的进度对象。 */
export function startWallpaperDelete(id: string): Promise<{ job: WallpaperDeleteJob }> {
  return request("POST", "/api/wallpapers/delete", { id });
}

export function getWallpaperJob(jobId: string): Promise<{ job: WallpaperDeleteJob }> {
  return request("GET", `/api/wallpapers/jobs/${encodeURIComponent(jobId)}`);
}

export function listWallpaperJobs(): Promise<{ jobs: WallpaperDeleteJob[] }> {
  return request("GET", "/api/wallpapers/jobs");
}

// 只带给了值的筛选条件；一个都没给就不出现查询串，路径和原先一样。
function jobsQuery(query: JobsQuery): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined) params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

export const api = {
  health: () => request<ApiResponse<"health">>("GET", "/health"),
  version: () => request<ApiResponse<"version">>("GET", "/version"),
  status: () => request<ApiResponse<"status">>("GET", "/api/status"),
  workspaces: () => request<ApiResponse<"workspaces">>("GET", "/api/workspaces"),
  // 切换工作区：只打开已有目录；有任务在跑会 409 workspace_busy，不打断任务。
  openWorkspace: (path: string) => post<"openWorkspace">("/api/workspaces/open", { path }),
  // 更改位置前预检：目标盘余量够不够、已有文件不会自动移动（#148）。
  checkWorkspace: (path: string) => post<"checkWorkspace">("/api/workspaces/check", { path }),
  openLocation: (zone: ApiRequest<"openLocation">["zone"]) => post<"openLocation">("/api/library/open-location", { zone }),
  files: (zone: Zone = "downloads") => request<ApiResponse<"files">>("GET", `/api/files?zone=${zone}`),
  games: () => request<ApiResponse<"games">>("GET", "/api/library/games"),
  scan: () => request<ApiResponse<"scan">>("POST", "/api/library/scan"),
  // 游戏资料与封面（issue #58）：单款取图数据，PATCH 只改给出的字段。
  gameMeta: (name: string) =>
    request<ApiResponse<"gameMeta">>(
      "GET", `/api/library/games/${encodeURIComponent(name)}/meta`),
  updateGameMeta: (name: string, patch: ApiRequest<"updateGameMeta">["patch"]) =>
    request<ApiResponse<"updateGameMeta">>(
      "PATCH", `/api/library/games/${encodeURIComponent(name)}/meta`, patch),
  storage: () => request<ApiResponse<"storage">>("GET", "/api/library/storage"),
  junk: () => request<ApiResponse<"junk">>("GET", "/api/library/junk"),
  deploy: (extracted: string, game_name: string) =>
    post<"deploy">("/api/library/deploy", { extracted, game_name }),
  prelaunch: (game: string, target_path?: string) =>
    post<"prelaunch">("/api/library/prelaunch", target_path ? { game, target_path } : { game }),
  // 一键启动（issue #35 二期）：plan 只拼降级链不执行；launch 真启动。
  // profile 是每游戏记忆（区域/时区/工具/参数），feedback 回报结果换
  // 人话分类和下一环计划。启动设置只走这些类型化方法，不拼 URL。
  launchPlan: (req: ApiRequest<"launchPlan">) =>
    post<"launchPlan">("/api/library/launch/plan", req),
  launch: (req: ApiRequest<"launch">) => post<"launch">("/api/library/launch", req),
  launchProfileGet: (game: string) =>
    request<ApiResponse<"launchProfileGet">>(
      "GET", `/api/library/launch/profile?game=${encodeURIComponent(game)}`),
  launchProfileSave: (req: ApiRequest<"launchProfileSave">) =>
    post<"launchProfileSave">("/api/library/launch/profile", req),
  launchFeedback: (req: ApiRequest<"launchFeedback">) =>
    post<"launchFeedback">("/api/library/launch/feedback", req),
  extractPlan: (archive: string, password?: string) =>
    post<"extractPlan">("/api/extract/plan", { archive, password }),
  // 社区密码库的两个开关随请求走（library 没给就不带字段，侧车一律不联网）。
  extractJob: (archive: string, password?: string, deploy_as?: string, library: PwdLibraryFlags = {}) =>
    post<"extractJob">("/api/extract/jobs", { archive, password, deploy_as, ...library }),
  repairVolumes: (archive: string, renames: { from: string; to: string }[]) =>
    post<"repairVolumes">("/api/extract/volumes/repair", { archive, renames }),
  verifyVolumes: (archive: string, checklist: string) =>
    post<"verifyVolumes">("/api/extract/volumes/verify", { archive, checklist }),
  jobs: (query: JobsQuery = {}) => request<ApiResponse<"jobs">>("GET", `/api/jobs${jobsQuery(query)}`),
  job: (id: string) => request<ApiResponse<"job">>("GET", `/api/jobs/${encodeURIComponent(id)}`),
  // 取消：排队中立即生效，运行中只置取消标记、等检查点停下。重试用
  // 原参数新建任务（retry_of 指回原任务），原记录保留；密码只进请求体。
  cancelJob: (id: string) =>
    request<ApiResponse<"cancelJob">>("POST", `/api/jobs/${encodeURIComponent(id)}/cancel`),
  retryJob: (id: string, extra: ApiRequest<"retryJob"> = {}) =>
    post<"retryJob">(`/api/jobs/${encodeURIComponent(id)}/retry`, extra),
  detect: (text: string) => post<"detect">("/api/downloads/detect", { text }),
  download: (text: string, expected_sha256?: string) =>
    post<"download">("/api/downloads", { text, expected_sha256 }),
  downloads: () => request<ApiResponse<"downloads">>("GET", "/api/downloads"),
  qrStart: (provider: string) => post<"qrStart">("/api/downloads/qr/start", { provider }),
  qrStatus: () => request<ApiResponse<"qrStatus">>("GET", "/api/downloads/qr/status"),
  qrPoll: (provider: string, qrId: string) =>
    request<ApiResponse<"qrPoll">>("GET", `/api/downloads/qr/poll?provider=${encodeURIComponent(provider)}&qr_id=${encodeURIComponent(qrId)}`),
  panProviders: () => request<ApiResponse<"panProviders">>("GET", "/api/pan/providers"),
  panAccounts: (refresh = false) =>
    request<ApiResponse<"panAccounts">>("GET", `/api/pan/accounts${refresh ? "?refresh=1" : ""}`),
  panQrStart: (provider: string) => post<"panQrStart">("/api/pan/qr/start", { provider }),
  panQrPoll: (provider: string, qrId: string) =>
    request<ApiResponse<"panQrPoll">>(
      "GET",
      `/api/pan/qr/poll?provider=${encodeURIComponent(provider)}&qr_id=${encodeURIComponent(qrId)}`),
  panLoginToken: (provider: string, token: string) =>
    post<"panLoginToken">("/api/pan/login/token", { provider, token }),
  panWebLoginStart: (provider: string, clientId?: string, clientSecret?: string) =>
    post<"panWebLoginStart">("/api/pan/web-login/start", {
      provider,
      ...(clientId ? { clientId } : {}),
      ...(clientSecret ? { clientSecret } : {}),
    }),
  panWebLoginPoll: (session: string) =>
    request<ApiResponse<"panWebLoginPoll">>(
      "GET",
      `/api/pan/web-login/poll?session=${encodeURIComponent(session)}`),
  panWebLoginCancel: (session: string) =>
    post<"panWebLoginCancel">("/api/pan/web-login/cancel", { session }),
  panLoginForm: (provider: string, fields: Record<string, string>) =>
    post<"panLoginForm">("/api/pan/login/form", { provider, fields }),
  panLogout: (provider: string) => post<"panLogout">("/api/pan/logout", { provider }),
  panOpenExternal: (url: string) => post<"panOpenExternal">("/api/pan/open-external", { url }),
  panShareOpen: (text: string, pwd?: string) =>
    post<"panShareOpen">("/api/pan/share/open", pwd ? { text, pwd } : { text }),
  panShareListDir: (sessionKey: string, dirId: string, name?: string) =>
    post<"panShareListDir">("/api/pan/share/list_dir", { sessionKey, dirId, name: name ?? "" }),
  panShareDownload: (sessionKey: string, entries: PanEntry[], expected_sha256?: string) =>
    post<"panShareDownload">("/api/pan/share/download", {
      sessionKey, entries, ...(expected_sha256 ? { expected_sha256 } : {}),
    }),
  panShareSave: (sessionKey: string, entries: PanEntry[], targetDir?: string) =>
    post<"panShareSave">("/api/pan/share/save", {
      sessionKey, entries, ...(targetDir ? { targetDir } : {}),
    }),
  panEngineTasks: () => request<ApiResponse<"panEngineTasks">>("GET", "/api/pan/engine/tasks"),
  panDriveList: (provider: string, path = "", refresh = false) =>
    request<ApiResponse<"panDriveList">>(
      "GET",
      `/api/pan/drive/list?provider=${encodeURIComponent(provider)}&path=${encodeURIComponent(path)}&refresh=${refresh ? "1" : "0"}`),
  panDriveDownload: (provider: string, entries: PanEntry[]) =>
    post<"panDriveDownload">("/api/pan/drive/download", { provider, entries }),
  panTg: (body: { action: string; [key: string]: unknown }, signal?: AbortSignal) => post<"panTg">("/api/pan/tg", body, signal),
  cleanupPlan: (paths?: string[]) => post<"cleanupPlan">("/api/cleanup/plan", { paths }),
  cleanupConfirm: (plan_id: string) =>
    post<"cleanupConfirm">("/api/cleanup/confirm", { plan_id, confirmed: true }),
  cleanupExecute: (plan_id: string, confirmation_token: string) =>
    post<"cleanupExecute">("/api/cleanup/execute", { plan_id, confirmation_token }),
  // #179 写操作确认门：计划卡 → 用户确认发 token → 执行（与 MCP 同一套）
  actionPlan: (action: ActionPlan["action"], params: Record<string, unknown>) =>
    post<"actionPlan">("/api/actions/plan", { action, params }),
  actionConfirm: (plan_id: string) =>
    post<"actionConfirm">("/api/actions/confirm", { plan_id, confirmed: true }),
  actionExecute: (plan_id: string, confirmation_token: string) =>
    post<"actionExecute">("/api/actions/execute", { plan_id, confirmation_token }),
  actionPlans: () => request<ApiResponse<"actionPlans">>("GET", "/api/actions/plans"),
  // 隔离区：恢复是单人单份（一次一条），过期清理可整批或挑子集；确认
  // 要显式 acknowledge_permanent，因为清理是真删，不进回收站。
  quarantine: () => request<ApiResponse<"quarantine">>("GET", "/api/quarantine"),
  quarantineRestorePlan: (path: string) =>
    post<"quarantineRestorePlan">("/api/quarantine/restore/plan", { path }),
  quarantineRestoreConfirm: (plan_id: string) =>
    post<"quarantineRestoreConfirm">("/api/quarantine/restore/confirm", { plan_id, confirmed: true }),
  quarantineRestore: (plan_id: string, confirmation_token: string) =>
    post<"quarantineRestore">("/api/quarantine/restore", { plan_id, confirmation_token }),
  quarantinePurgePlan: (paths?: string[], all?: boolean) =>
    post<"quarantinePurgePlan">(
      "/api/quarantine/purge/plan", all ? { all: true } : paths ? { paths } : {}),
  quarantinePurgeConfirm: (plan_id: string) =>
    post<"quarantinePurgeConfirm">(
      "/api/quarantine/purge/confirm", { plan_id, confirmed: true, acknowledge_permanent: true }),
  quarantinePurge: (plan_id: string, confirmation_token: string) =>
    post<"quarantinePurge">("/api/quarantine/purge", { plan_id, confirmation_token }),
  uninstallPlan: (game: string) => post<"uninstallPlan">("/api/uninstall/plan", { game }),
  uninstallConfirm: (plan_id: string) =>
    post<"uninstallConfirm">("/api/uninstall/confirm", { plan_id, confirmed: true }),
  uninstallExecute: (plan_id: string, confirmation_token: string) =>
    post<"uninstallExecute">("/api/uninstall/execute", { plan_id, confirmation_token }),
  parseShare: (text: string, game_version?: string) =>
    post<"parseShare">("/api/translate/parse-share", { text, game_version }),
  engine: (game: string) => post<"engine">("/api/translate/engine", { game }),
  // VNDB 匹配与补丁兼容检查（issue #38）：都只读查询，不写游戏目录。
  // 匹配失败以 status=degraded/rate_limited/not_found 回来，不是 HTTP 错误。
  vndbMatch: (title: string) => post<"vndbMatch">("/api/vndb/match", { title }),
  patchCheck: (req: ApiRequest<"patchCheck">) =>
    post<"patchCheck">("/api/translate/patch-check", req),
  // 翻译工坊（issue #36）：来源只受控启停；剪贴板带云后端时后端要 confirm。
  lunaWsStatus: () => request<ApiResponse<"lunaWsStatus">>("GET", "/api/translate/luna-ws/status"),
  lunaWsProbe: (port?: number) =>
    post<"lunaWsProbe">("/api/translate/luna-ws/probe", port ? { port } : {}),
  lunaWsStart: (port?: number) =>
    post<"lunaWsStart">("/api/translate/luna-ws/start", port ? { port } : {}),
  lunaWsStop: () => request<ApiResponse<"lunaWsStop">>("POST", "/api/translate/luna-ws/stop"),
  translateInfo: () => request<ApiResponse<"translateInfo">>("GET", "/api/translate/backends"),
  translateSave: (req: ApiRequest<"translateSave">) =>
    post<"translateSave">("/api/translate/backends", req),
  translateTest: (kind: ApiRequest<"translateTest">["kind"]) =>
    post<"translateTest">("/api/translate/backends/test", { kind }),
  translateText: (req: ApiRequest<"translateText">) => post<"translateText">("/api/translate", req),
  clipboardStatus: () =>
    request<ApiResponse<"clipboardStatus">>("GET", "/api/translate/clipboard/status"),
  clipboardStart: (confirm?: boolean) =>
    post<"clipboardStart">("/api/translate/clipboard/start", confirm ? { confirm: true } : {}),
  clipboardStop: () =>
    request<ApiResponse<"clipboardStop">>("POST", "/api/translate/clipboard/stop"),
  // 密码库：列表后端就不解密，所以这里也拿不到明文；明文只有 reveal
  // 一条路，密码只出现在 POST 请求体里，绝不拼进 URL（URL 会进各种日志）。
  passwords: () => request<ApiResponse<"passwords">>("GET", "/api/passwords"),
  addPassword: (site_pattern: string, password: string, note?: string) =>
    post<"addPassword">("/api/passwords", { site_pattern, password, note }),
  revealPassword: (id: number) =>
    request<ApiResponse<"revealPassword">>("POST", `/api/passwords/${id}/reveal`),
  deletePassword: (id: number) =>
    request<ApiResponse<"deletePassword">>("POST", `/api/passwords/${id}/delete`),
  checkPasswords: () => request<ApiResponse<"checkPasswords">>("POST", "/api/passwords/check"),
  // 社区密码库：把这次解压用的密码分享出去 / 存进本机密码库。密码在侧车留的短期凭据里，
  // 这里只发任务 id（走路径），界面前后都拿不到明文。
  shareJobPassword: (id: string) =>
    request<ApiResponse<"shareJobPassword">>("POST", `/api/jobs/${encodeURIComponent(id)}/share-password`),
  rememberJobPassword: (id: string) =>
    request<ApiResponse<"rememberJobPassword">>("POST", `/api/jobs/${encodeURIComponent(id)}/remember-password`),
  // ACP Agent 内核（issue #56）：无内核时 kernels.available=false，前端降级本地指令。
  agentKernels: (signal?: AbortSignal) => request<ApiResponse<"agentKernels">>("GET", "/api/agent/kernels", undefined, signal),
  agentKernelInstall: (id: string) =>
    post<"agentKernelInstall">("/api/agent/kernels/install", { id }),
  agentKernelLogin: (id: string) =>
    post<"agentKernelLogin">("/api/agent/kernels/login", { id }),
  agentKernelTest: (id: string) =>
    post<"agentKernelTest">("/api/agent/kernels/test", { id }),
  agentSessionCreate: (kernel_id?: string, model_id?: string) =>
    post<"agentSessionCreate">("/api/agent/sessions", { kernel_id, model_id }),
  agentSessionModel: (id: string, model_id: string) =>
    post<"agentSessionModel">(
      `/api/agent/sessions/${encodeURIComponent(id)}/model`,
      { id, model_id },
    ),
  agentSession: (id: string, after_seq = 0) =>
    request<ApiResponse<"agentSession">>(
      "GET", `/api/agent/sessions/${encodeURIComponent(id)}?after_seq=${after_seq}`),
  agentPrompt: (id: string, text: string, handoff?: string) =>
    post<"agentPrompt">(`/api/agent/sessions/${encodeURIComponent(id)}/prompt`, { id, text, handoff }),
  agentPermission: (id: string, request_id: string, option_id: string | null) =>
    post<"agentPermission">(
      `/api/agent/sessions/${encodeURIComponent(id)}/permission`,
      { id, request_id, option_id }),
  agentCancel: (id: string) =>
    post<"agentCancel">(`/api/agent/sessions/${encodeURIComponent(id)}/cancel`, { id }),
  agentClose: (id: string) =>
    post<"agentClose">(`/api/agent/sessions/${encodeURIComponent(id)}/close`, { id }),
  // MCP 计划卡（issue #179）：确认发一次性确认码（404 plan_not_found / 409
  // plan_already_executed 由调用方按 code 处理），取消只作废计划不执行。
  agentMcpPlans: () => request<ApiResponse<"agentMcpPlans">>("GET", "/api/agent/mcp-plans"),
  agentMcpPlanConfirm: (plan_id: string) =>
    post<"agentMcpPlanConfirm">("/api/agent/mcp-plans/confirm", { plan_id }),
  agentMcpPlanCancel: (plan_id: string) =>
    post<"agentMcpPlanCancel">("/api/agent/mcp-plans/cancel", { plan_id }),
};

export type { PasswordEntry, VaultState } from "./types/api";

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
    await sidecarReady();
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
  if (n === null || n === undefined) return t("未知");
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

// 存储位置卡三个业务码（#148 / #93 五桶）：桶2 给可执行下一步（重选目录/复制路径）、
// 桶4 指明回到合法分区，均不裸露 [code] 也不诱导盲目重试。
export function storageLocationErrorText(e: unknown): string {
  if (e instanceof SidecarError) {
    if (e.code === "invalid_workspace_path")
      return t("目录路径不能用：{message}（请改填目标盘上已建好的绝对目录，再点预检）", { message: e.message });
    if (e.code === "open_location_failed")
      return t("{message}（可以直接点「复制路径」，到文件管理器里粘贴打开）", { message: e.message });
    if (e.code === "unknown_zone")
      return t("这个位置不支持直接打开，请从上方列出的分区里选择。");
  }
  return errorText(e);
}
