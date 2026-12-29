import { useSyncExternalStore } from "react";
import { errorText, SidecarError } from "../api";
import { tZh, type T } from "../i18n";
import type { ExtractJob, ExtractResult, Job, PwdLibraryFlags } from "../types/api";

// 社区密码库的开关放在界面上、不落侧车：解压请求带不带 pwd_library 标记全看这里。
// 默认全关——会把密码发到网上的事得用户自己点头；首次提示问过一次就不再问。

export type PwdLibraryPrefs = { enabled: boolean; shareTyped: boolean; prompted: boolean };
export const pwdLibraryKey = "gga.pwd-library.v1";
export const pwdLibraryDefaults: PwdLibraryPrefs = { enabled: false, shareTyped: false, prompted: false };
const prefKeys = ["enabled", "shareTyped", "prompted"] as const;

/** 解析存下来的开关：缺的、不是布尔的、整个坏了的都回落默认。 */
export function parsePwdLibrary(raw: string | null): PwdLibraryPrefs {
  const result = { ...pwdLibraryDefaults };
  if (!raw) return result;
  try {
    const stored: unknown = JSON.parse(raw);
    if (!stored || typeof stored !== "object") return result;
    const record = stored as Record<string, unknown>;
    for (const key of prefKeys) {
      const flag = record[key];
      if (typeof flag === "boolean") result[key] = flag;
    }
  } catch { /* 坏 JSON 当没设置过 */ }
  return result;
}

type ReadStorage = Pick<Storage, "getItem">;

/** 从本机存储读一遍开关（不走下面的缓存）；storage 一般不传，单测里可以塞一个只有 getItem 的桩。 */
export function readPwdLibrary(storage?: ReadStorage | null): PwdLibraryPrefs {
  try {
    return parsePwdLibrary((storage ?? globalThis.localStorage)?.getItem(pwdLibraryKey) ?? null);
  } catch {
    return { ...pwdLibraryDefaults };
  }
}

const listeners = new Set<() => void>();
let cachedRaw: string | null | undefined;
let cached: PwdLibraryPrefs = pwdLibraryDefaults;
// 存储写不进去时记住本次窗口里设过的值：界面照常生效，重启后才丢。
let memoryRaw: string | null = null;
let watching = false;

function storedRaw(): string | null {
  if (memoryRaw !== null) return memoryRaw;
  try { return globalThis.localStorage?.getItem(pwdLibraryKey) ?? null; }
  catch { return null; }
}

// getSnapshot 每次渲染都会调：只在存储里的字符串变了才换对象引用，不然会无限重渲染。
function snapshot(): PwdLibraryPrefs {
  const raw = storedRaw();
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cached = parsePwdLibrary(raw);
  }
  return cached;
}

function emit() { for (const listener of listeners) listener(); }

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // 别的窗口（比如独立对话窗）改了开关，这边跟着切。这份开关跟页面一样长命，storage 监听只挂一次。
  if (!watching && typeof window !== "undefined") {
    watching = true;
    window.addEventListener("storage", (event: StorageEvent) => {
      if (event.key === pwdLibraryKey || event.key === null) emit();
    });
  }
  return () => { listeners.delete(listener); };
}

/** 当前开关；解压页和密码库卡片各读各的，改一处两边同步。 */
export function usePwdLibrary(): PwdLibraryPrefs {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

export function setPwdLibrary(patch: Partial<PwdLibraryPrefs>): void {
  const raw = JSON.stringify({ ...snapshot(), ...patch });
  try {
    globalThis.localStorage.setItem(pwdLibraryKey, raw);
    memoryRaw = null;
  } catch {
    memoryRaw = raw; // 写不进去（或根本没有存储）：本次窗口内仍按刚设的值走
  }
  emit();
}

/** 解压/重试请求随带的两个开关。库没开、或在隐私模式下，什么都不带：侧车没收到标记一律不联网。 */
export function pwdLibraryFlags(prefs: PwdLibraryPrefs, privacy = false): PwdLibraryFlags | undefined {
  if (!prefs.enabled || privacy) return undefined;
  return { pwd_library: true, share_typed_password: prefs.shareTyped };
}

// 侧车给结果卡片留的短期凭据只活 30 分钟（PWD_OFFER_TTL_SECONDS），过期后分享/存库一律 no_offer；
// 过了这个点的旧任务不再画卡片，也不触发首次提示。
export const PWD_OFFER_TTL_MS = 30 * 60 * 1000;

/** 最近一条留了密码分享回执的已完成解压任务（任务列表按创建时间倒序）；凭据过期的不要。 */
export function passwordShareJob(jobs: Job[], now = Date.now()): ExtractJob | undefined {
  const job = jobs.find((j: Job) => j.kind === "extract" && j.status === "done"
    && (j.result as ExtractResult | null)?.password_share != null
    && now - j.updated_at * 1000 < PWD_OFFER_TTL_MS);
  return job as ExtractJob | undefined;
}

/** 缺密码的首次提示弹不弹：隐私模式下不弹，问过一次（prompted）就不再弹。 */
export function askPwdLibraryForPassword(
  stuckOnPassword: boolean,
  prefs: PwdLibraryPrefs,
  privacy: boolean,
): boolean {
  return !privacy && !prefs.prompted && stuckOnPassword;
}

// 侧车已经写成完整人话（带下一步、不带内部词）的几个码：直接用它的 message，不再套 [code]。
const selfExplainedCodes = new Set(["share_failed", "cooldown", "already_shared", "no_offer", "archive_gone"]);

// 分享/存库失败的说明：没配端点给下一步，上面那几个码用侧车原话，其余沿用统一错误文本。
export function pwdLibraryErrorText(e: unknown, t: T = tZh): string {
  if (e instanceof SidecarError && e.code === "not_configured") {
    return t("社区密码库还没有配置端点，分享不了；配置好以后再试。");
  }
  if (e instanceof SidecarError && selfExplainedCodes.has(e.code)) return e.message;
  return errorText(e);
}
