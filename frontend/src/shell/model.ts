import type { Job } from "../types/api";
import type { TaskState } from "../components";

export const pages = ["Agent", "游戏库", "获取游戏", "解压", "翻译工坊", "存档", "存储与清理", "设置"] as const;
export type Page = typeof pages[number];
export type Drawer = "tasks" | "search" | "add" | null;
export type Preferences = {
  theme: "ocean" | "mist" | "light" | "sakura";
  accent: "sky" | "lilac" | "sakura";
  wallpaper: "art" | "flow" | "local";
  dim: number;
  blur: number;
  motion: boolean;
  power: boolean;
  privacy: boolean;
  compact: boolean;
  grid: boolean;
  home: Page;
  order: Page[];
  hidden: Page[];
};
export const fixedPages: Page[] = ["Agent", "游戏库", "设置"];
export function visiblePages(prefs: Preferences) {
  return prefs.order.filter(page => !prefs.hidden.includes(page) || fixedPages.includes(page) || page === prefs.home);
}
export const defaults: Preferences = {
  order: [...pages], hidden: [],
  theme: "ocean", accent: "sky", wallpaper: "art", dim: 56, blur: 8,
  motion: true, power: false, privacy: false, compact: false, grid: true, home: "Agent",
};
export const preferenceKey = "gga.appearance.v1";

export function readPreferences(): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(preferenceKey) ?? "{}");
    const result = { ...defaults };
    for (const key of ["motion", "power", "privacy", "compact", "grid"] as const) {
      if (typeof value[key] === "boolean") result[key] = value[key];
    }
    if (pages.includes(value.home)) result.home = value.home;
    if (Array.isArray(value.order)) {
      result.order = [...new Set<Page>([...value.order.filter((page: Page) => pages.includes(page)), ...pages])];
    }
    if (Array.isArray(value.hidden)) {
      result.hidden = pages.filter(page => value.hidden.includes(page) && !fixedPages.includes(page) && page !== result.home);
    }
    if (["ocean", "mist", "light", "sakura"].includes(value.theme)) result.theme = value.theme;
    if (["sky", "lilac", "sakura"].includes(value.accent)) result.accent = value.accent;
    if (["art", "flow", "local"].includes(value.wallpaper)) result.wallpaper = value.wallpaper;
    if (Number.isFinite(value.dim)) result.dim = Math.min(90, Math.max(0, value.dim));
    if (Number.isFinite(value.blur)) result.blur = Math.min(30, Math.max(0, value.blur));
    return result;
  } catch {
    return { ...defaults };
  }
}

export function taskDisplay(job: Job): { state: TaskState; label?: string } {
  if (job.status === "failed") {
    return job.error?.code === "password_required"
      ? { state: "needs_you", label: "需要密码" } : { state: "blocked", label: "失败" };
  }
  if (job.status === "queued") return { state: "idle" };
  if (job.status === "running") return { state: "working" };
  if (job.kind === "volume-verify") {
    if (job.result?.status === "no_checklist") return { state: "needs_you", label: "需要校验列表" };
    if (job.result?.status === "problems") return { state: "blocked", label: "发现分卷问题" };
    return { state: "done", label: "校验通过" };
  }
  if (job.result?.route === "pan-engine" && job.result.state === "submitted") {
    return { state: "idle", label: "已提交网盘" };
  }
  return { state: "done" };
}

export function combineJobs(current: Job[], incoming: Job[]) {
  const byId = new Map(current.map(job => [job.id, job]));
  for (const job of incoming) {
    const prev = byId.get(job.id);
    if (!prev || prev.updated_at <= job.updated_at) byId.set(job.id, job);
  }
  return [...byId.values()].sort((a, b) => b.created_at - a.created_at).slice(0, 100);
}

// 侧车的内部目录（隔离区、暂存目录）在顶层、以 . 开头。列表接口会原样吐出来，
// 它们不该出现在压缩包选择器和可清理目录里。
export function isUserArea(path: string): boolean {
  return !path.split("/")[1]?.startsWith(".");
}
export function topDirs(paths: string[]): string[] {
  return [...new Set(paths.filter(isUserArea).map((path) => path.split("/").slice(0, 2).join("/")))];
}

// 只展示受控提示，不直接渲染引擎输出、查询字符串或任意异常文本。
export function taskDetail(job: Job) {
  if (job.error?.code === "password_required") return "请在解压页重新输入密码。";
  if (job.status === "failed") return "请检查文件和本地运行环境，再重新发起任务。";
  if (job.result?.state === "submitted") return "等待网盘返回文件，暂未确认下载完成。";
  if (job.status !== "done") return job.status === "queued" ? "等待处理" : "正在处理";
  if (job.kind === "volume-verify") {
    if (job.result?.status === "no_checklist") return "没有可解析的校验列表，无法点名分卷。";
    if (job.result?.status === "problems") return "报告含有缺卷、坏卷、多余卷或无法判定项。";
    return "已完成逐卷校验。";
  }
  if (job.kind === "extract") return job.result?.deployed ? "已解压并加入游戏库" : "已解压至工作区";
  return "已保存至下载区";
}
