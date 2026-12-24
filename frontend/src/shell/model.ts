import type { Job, LaunchAttempt, LaunchAttemptResult, LaunchToolId } from "../types/api";
import type { TaskState } from "../components";

export const pages = ["Agent", "游戏库", "获取游戏", "解压", "翻译工坊", "存档", "存储与清理", "设置"] as const;
export type Page = typeof pages[number];
export type Drawer = "tasks" | "search" | "add" | "workspace" | null;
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
    if (job.error?.code === "interrupted") return { state: "blocked", label: "被中断" };
    return job.error?.code === "password_required"
      ? { state: "needs_you", label: "需要密码" } : { state: "blocked", label: "失败" };
  }
  // 已取消不是失败也不算完成：归到「没在跑」的闲置态，靠文字说清楚。
  if (job.status === "cancelled") return { state: "idle", label: "已取消" };
  if (job.status === "queued") return { state: "idle" };
  if (job.status === "running") {
    return job.cancel_requested ? { state: "working", label: "正在取消" } : { state: "working" };
  }
  // 已交棒网盘引擎：是终态但不是「完成」，等对方，归闲置态靠文案说清。
  if (job.status === "submitted") return { state: "idle", label: "已提交网盘" };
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
  if (job.error?.code === "password_required") return "需要解压密码：到解压页重新输入，或在任务中心补密码后重试。";
  if (job.error?.code === "interrupted") return "本地服务重启时任务被打断，可以重试。";
  if (job.status === "failed") return "请检查文件和本地运行环境，再重新发起任务。";
  if (job.status === "running" && job.cancel_requested) return "已请求取消，等当前步骤停下。";
  if (job.status === "cancelled") {
    return taskActions(job).retry ? "任务已取消，可以重试。" : "任务已取消；这类任务需要到对应页面重新发起。";
  }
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

// 任务中心筛选。已取消也是闲置态，所以「进行中」要把它排除；「已结束」含取消。
export const taskFilters = ["全部", "进行中", "需处理", "已结束"] as const;
export type TaskFilter = typeof taskFilters[number];
export function taskFilterMatches(job: Job, filter: TaskFilter): boolean {
  if (filter === "全部") return true;
  if (filter === "已结束") {
    // 已提交网盘不算结束；旧库里 status=done 但 result.state=submitted 的行同样排除。
    return (job.status === "done" && job.result?.state !== "submitted")
      || job.status === "failed" || job.status === "cancelled";
  }
  const { state } = taskDisplay(job);
  if (filter === "进行中") return (state === "working" || state === "idle") && job.status !== "cancelled";
  return state === "blocked" || state === "needs_you";
}

// 后端只给这三种任务存了重试参数，其余类型重试会回 retry_unsupported。
const retryableKinds = ["extract", "download", "openlist"];
// 已请求取消的运行中任务不再给取消入口，等它落地；重试只对结束的任务开放。
export function taskActions(job: Job): { cancel: boolean; retry: boolean } {
  // 磁力链不落库也不暂存：失败/取消后重试拿不到链接，不给重试按钮，回下载页重贴。
  const magnet = job.kind === "download" && job.route === "magnet";
  return {
    cancel: (job.status === "queued" || job.status === "running") && !job.cancel_requested,
    retry: (job.status === "failed" || job.status === "cancelled") && retryableKinds.includes(job.kind) && !magnet,
  };
}

export function taskKindLabel(kind: string): string {
  const labels: Record<string, string> = { extract: "解压", download: "下载", openlist: "网盘", "volume-verify": "分卷校验" };
  return labels[kind] ?? "任务";
}

// 历史落库后 total 是全量条数；快照之后新建的任务还没算进去，取大者。
export function historyNote(total: number | undefined, shown: number): string {
  const count = Math.max(total ?? 0, shown);
  return count > shown ? `共 ${count} 条任务记录，当前显示最近 ${shown} 条。`
    : `共 ${count} 条任务记录，重启本地服务后仍会保留。`;
}

// 一键启动（issue #35 二期）：工具 id 的人话名，计划环与结果环共用。
export function launchToolName(tool: LaunchToolId): string {
  return { le: "Locale Emulator", lr: "Locale Remulator", ntleas: "Ntleas", direct: "直接启动" }[tool];
}

// 计划里一环怎么说：可尝试 / 跳过原因（后端 message 已是人话，直接用）。
export function launchAttemptLine(attempt: LaunchAttempt): string {
  const profile = attempt.profile?.name ? `（配置：${attempt.profile.name}）` : "";
  return `${launchToolName(attempt.tool)} · ${attempt.status === "ready" ? "可尝试" : "跳过"} · ${attempt.message}${profile}`;
}

// 执行结果里一环怎么说：launched_* 是事实陈述，failed 给退出码与分类建议。
export function launchResultLine(tried: LaunchAttemptResult): string {
  switch (tried.status) {
    case "launched_admin": return `${launchToolName(tried.tool)} 已按管理员启动`;
    case "launched_running": return `${launchToolName(tried.tool)} 运行中（进程 ${tried.pid ?? "?"}）`;
    case "launched_exited_zero": return `${launchToolName(tried.tool)} 工具正常退出（游戏可能已关）`;
    case "spawn_failed": return `${launchToolName(tried.tool)} 进程没拉起来`;
    default:
      return `${launchToolName(tried.tool)} 异常退出（退出码 ${tried.exit_code ?? "未知"}）`
        + (tried.classification ? `：${tried.classification.message} ${tried.classification.suggestion}` : "");
  }
}
