import type {
  AgentKernel, AgentKernels, ClipboardStatus, Job, LaunchAttempt, LaunchAttemptResult, LaunchToolId,
  LunaHookAssessment, LunaWsStatus, PatchAnnotation, PatchCompatibility, UnityXunityPlan, VndbMatch, VndbRelease,
} from "../types/api";
import { SidecarUnreachable } from "../api";
import type { TaskState } from "../components";
import { tZh, type T } from "../i18n";

// 这个文件里的文案函数都带一个可选的 t（默认中文）：组件里传 useT() 拿到的当前语言，
// 单测和纯逻辑调用不传，拿到的仍是中文原文。

// 独立「存档」页已移除：游戏自带存档，存档位置只在体检与卸载确认里出现；
// 旧偏好里的「存档」会在 readPreferences 里按 pages 过滤掉，不用迁移。
// 页面 id 用中文原文当标识符（偏好存储、导航定位都用它），显示文字经 t() 翻译 —— i18n:ignore
export const pages = ["Agent", "游戏库", "获取游戏", "解压", "翻译工坊", "存储与清理", "设置"] as const;
export type Page = typeof pages[number];
export type Drawer = "tasks" | "search" | "add" | "workspace" | null;
export type Preferences = {
  theme: "ocean" | "mist" | "light" | "sakura";
  accent: "sky" | "lilac" | "sakura";
  wallpaper: "art" | "flow" | "starry" | "sakura" | "forest" | "neon" | "paper" | "local";
  bgOpacity: number;
  bgSaturation: number;
  bgFit: "cover" | "contain";
  bgPosition: "center" | "top" | "bottom";
  dim: number;
  blur: number;
  motion: boolean;
  power: boolean;
  privacy: boolean;
  wallZen: boolean;
  /** 静置进入赏壁纸的毫秒数，支持 0.1 秒精度（100–60000 ms）。 */
  wallZenDelay: number;
  /** wallpaper === "local" 时选中的外部导入壁纸 id（壁纸仓库内可有多张）。 */
  customWallpaperId: string;
  compact: boolean;
  grid: boolean;
  home: Page;
  order: Page[];
  hidden: Page[];
};
export const fixedPages: Page[] = ["Agent", "游戏库", "设置"]; // i18n:ignore 页面 id

// 侧栏导航用各语言的短词（原版设计就是 获取/翻译/存储 的短标签），
// 与页面全名分开：长名（Хранилище и очистка 这类）在 66px 窄栏里放不下。
export function pageNavName(page: Page, t: T = tZh): string {
  if (page === "Agent") return "Agent";
  const short: Partial<Record<Page, string>> = {
    游戏库: t("游戏库"),
    获取游戏: t("获取"),
    解压: t("解压"),
    翻译工坊: t("翻译"),
    存储与清理: t("存储"),
    设置: t("设置"),
  };
  return short[page] ?? page;
}
export function visiblePages(prefs: Preferences) {
  return prefs.order.filter(page => !prefs.hidden.includes(page) || fixedPages.includes(page) || page === prefs.home);
}
export const defaults: Preferences = {
  order: [...pages], hidden: [],
  theme: "ocean", accent: "sky", wallpaper: "art", dim: 28, blur: 6,
  bgOpacity: 68, bgSaturation: 100, bgFit: "cover", bgPosition: "center",
  motion: true, power: false, privacy: false, wallZen: true, wallZenDelay: 1600,
  customWallpaperId: "", compact: false, grid: true, home: "Agent",
};
export const WALL_ZEN_MIN_MS = 100;
export const WALL_ZEN_MAX_MS = 60_000;

export function normalizeWallZenDelayMs(value: unknown, fallback = 1600): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(WALL_ZEN_MAX_MS, Math.max(WALL_ZEN_MIN_MS, Math.round(value)));
}

/** 把用户输入的「秒」字符串解析为毫秒；空串/非数字/非正数返回 null（交回 onBlur 兜底）。 */
export function parseWallZenDelayInput(raw: string): number | null {
  const text = raw.trim();
  if (!text || !/^\d*\.?\d*$/.test(text)) return null;
  const seconds = Number(text);
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  return normalizeWallZenDelayMs(Math.round(seconds * 1000));
}
export const preferenceKey = "gga.appearance.v1";

export function readPreferences(): Preferences {
  try {
    const value = JSON.parse(localStorage.getItem(preferenceKey) ?? "{}");
    const result = { ...defaults };
    for (const key of ["motion", "power", "privacy", "wallZen", "compact", "grid"] as const) {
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
    if (["art", "flow", "starry", "sakura", "forest", "neon", "paper", "local"].includes(value.wallpaper)) result.wallpaper = value.wallpaper;
    if (Number.isFinite(value.bgOpacity)) result.bgOpacity = Math.min(100, Math.max(5, value.bgOpacity));
    if (Number.isFinite(value.bgSaturation)) result.bgSaturation = Math.min(160, Math.max(0, value.bgSaturation));
    if (["cover", "contain"].includes(value.bgFit)) result.bgFit = value.bgFit;
    if (["center", "top", "bottom"].includes(value.bgPosition)) result.bgPosition = value.bgPosition;
    if (Number.isFinite(value.dim)) result.dim = Math.min(90, Math.max(0, value.dim));
    if (Number.isFinite(value.blur)) result.blur = Math.min(30, Math.max(0, value.blur));
    if (Number.isFinite(value.wallZenDelay)) {
      result.wallZenDelay = normalizeWallZenDelayMs(value.wallZenDelay, defaults.wallZenDelay);
    }
    if (typeof value.customWallpaperId === "string") {
      result.customWallpaperId = value.customWallpaperId.slice(0, 64);
    }
    // 旧版把「亮度压暗 × 背景浓淡」相乘，默认 dim=56 / bgOpacity=40 只有约 17.6% 可见度。
    // 对仍是这套旧默认三件套的存储做一次迁移到新默认；用独立标记只迁一次，
    // 迁移后用户手动调回 56/40 不再被覆盖。
    try {
      const flag = localStorage.getItem("gga.wallpaper.opacityV2");
      if (result.dim === 56 && result.bgOpacity === 40 && result.blur === 8 && flag !== "1") {
        result.dim = defaults.dim;
        result.bgOpacity = defaults.bgOpacity;
        result.blur = defaults.blur;
        // 迁移结果与标记一起写回存储：StrictMode 下 useState 初始化器会连调两次，
        // 不写回会让第二次调用读到未迁移的旧 localStorage 再覆盖回来。
        localStorage.setItem(preferenceKey, JSON.stringify(result));
        localStorage.setItem("gga.wallpaper.opacityV2", "1");
      }
    } catch { /* 存储不可写或测试桩无 setItem 时仍返回当次迁移后的值 */ }
    return result;
  } catch {
    return { ...defaults };
  }
}

export function taskDisplay(job: Job, t: T = tZh): { state: TaskState; label?: string } {
  if (job.status === "failed") {
    if (job.error?.code === "interrupted") return { state: "blocked", label: t("被中断") };
    return job.error?.code === "password_required"
      ? { state: "needs_you", label: t("需要密码") } : { state: "blocked", label: t("失败") };
  }
  // 已取消不是失败也不算完成：归到「没在跑」的闲置态，靠文字说清楚。
  if (job.status === "cancelled") return { state: "idle", label: t("已取消") };
  if (job.status === "queued") return { state: "idle" };
  if (job.status === "running") {
    return job.cancel_requested ? { state: "working", label: t("正在取消") } : { state: "working" };
  }
  // 已交棒网盘引擎：是终态但不是「完成」，等对方，归闲置态靠文案说清。
  if (job.status === "submitted") return { state: "idle", label: t("已提交网盘") };
  if (job.kind === "volume-verify") {
    if (job.result?.status === "no_checklist") return { state: "needs_you", label: t("需要校验列表") };
    if (job.result?.status === "problems") return { state: "blocked", label: t("发现分卷问题") };
    return { state: "done", label: t("校验通过") };
  }
  if (job.result?.route === "pan-engine" && job.result.state === "submitted") {
    return { state: "idle", label: t("已提交网盘") };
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
export function taskDetail(job: Job, t: T = tZh) {
  if (job.error?.code === "password_required") return t("需要解压密码：到解压页重新输入，或在任务中心补密码后重试。");
  if (job.error?.code === "interrupted") return t("本地服务重启时任务被打断，可以重试。");
  if (job.status === "failed") return t("请检查文件和本地运行环境，再重新发起任务。");
  if (job.status === "running" && job.cancel_requested) return t("已请求取消，等当前步骤停下。");
  if (job.status === "cancelled") {
    return taskActions(job).retry ? t("任务已取消，可以重试。") : t("任务已取消；这类任务需要到对应页面重新发起。");
  }
  if (job.result?.state === "submitted") return t("等待网盘返回文件，暂未确认下载完成。");
  if (job.status !== "done") return job.status === "queued" ? t("等待处理") : t("正在处理");
  if (job.kind === "volume-verify") {
    if (job.result?.status === "no_checklist") return t("没有可解析的校验列表，无法点名分卷。");
    if (job.result?.status === "problems") return t("报告含有缺卷、坏卷、多余卷或无法判定项。");
    return t("已完成逐卷校验。");
  }
  if (job.kind === "extract") return job.result?.deployed ? t("已解压并加入游戏库") : t("已解压至工作区");
  return t("已保存至下载区");
}

// 任务中心筛选。已取消也是闲置态，所以「进行中」要把它排除；「已结束」含取消。
// 筛选值是数据标识（比较用），按钮文字经 t() 显示 —— i18n:ignore
export const taskFilters = ["全部", "进行中", "需处理", "已结束"] as const;
export type TaskFilter = typeof taskFilters[number];
export function taskFilterMatches(job: Job, filter: TaskFilter): boolean {
  if (filter === "全部") return true; // i18n:ignore 筛选值比较
  if (filter === "已结束") { // i18n:ignore
    // 已提交网盘不算结束；旧库里 status=done 但 result.state=submitted 的行同样排除。
    return (job.status === "done" && job.result?.state !== "submitted")
      || job.status === "failed" || job.status === "cancelled";
  }
  // 这里只用状态，不用标签文字
  const { state } = taskDisplay(job, tZh);
  if (filter === "进行中") return (state === "working" || state === "idle") && job.status !== "cancelled"; // i18n:ignore
  return state === "blocked" || state === "needs_you";
}

// 后端只给这三种任务存了重试参数，其余类型重试会回 retry_unsupported。
const retryableKinds = ["extract", "download"];
// 已请求取消的运行中任务不再给取消入口，等它落地；重试只对结束的任务开放。
export function taskActions(job: Job): { cancel: boolean; retry: boolean } {
  // 磁力链不落库也不暂存：失败/取消后重试拿不到链接，不给重试按钮，回下载页重贴。
  const magnet = job.kind === "download" && job.route === "magnet";
  return {
    cancel: (job.status === "queued" || job.status === "running") && !job.cancel_requested,
    retry: (job.status === "failed" || job.status === "cancelled") && retryableKinds.includes(job.kind) && !magnet,
  };
}


// 网盘挂载目录路径工具（供网盘文件浏览面包屑与上级跳转复用）
export function openlistJoin(dir: string, name: string): string {
  const base = dir.endsWith("/") ? dir.slice(0, -1) : dir;
  return `${base}/${name}`;
}
export function openlistParent(path: string): string {
  const clean = path.replace(/\/+$/, "");
  const idx = clean.lastIndexOf("/");
  return idx <= 0 ? "/" : clean.slice(0, idx);
}
export function openlistCrumbs(path: string, t: T = tZh): Array<{ name: string; path: string }> {
  const parts = path.split("/").filter(Boolean);
  const out = [{ name: t("根目录"), path: "/" }];
  let cur = "";
  for (const p of parts) {
    cur += `/${p}`;
    out.push({ name: p, path: cur });
  }
  return out;
}

export function taskKindLabel(kind: string, t: T = tZh): string {
  const labels: Record<string, string> = {
    extract: t("解压"), download: t("下载"), "volume-verify": t("分卷校验"), openlist: t("网盘"), pan: t("网盘"),
  };
  return labels[kind] ?? t("任务");
}

// 历史落库后 total 是全量条数；快照之后新建的任务还没算进去，取大者。
export function historyNote(total: number | undefined, shown: number, t: T = tZh): string {
  const count = Math.max(total ?? 0, shown);
  return count > shown ? t("共 {count} 条任务记录，当前显示最近 {shown} 条。", { count, shown })
    : t("共 {count} 条任务记录，重启本地服务后仍会保留。", { count });
}

// 一键启动（issue #35 二期）：工具 id 的人话名，计划环与结果环共用。
export function launchToolName(tool: LaunchToolId, t: T = tZh): string {
  return { le: "Locale Emulator", lr: "Locale Remulator", ntleas: "Ntleas", direct: t("直接启动") }[tool];
}

// 计划里一环怎么说：可尝试 / 跳过原因（后端 message 已是人话，直接用）。
export function launchAttemptLine(attempt: LaunchAttempt, t: T = tZh): string {
  const profile = attempt.profile?.name ? t("（配置：{name}）", { name: attempt.profile.name }) : "";
  return `${launchToolName(attempt.tool, t)} · ${attempt.status === "ready" ? t("可尝试") : t("跳过")} · ${attempt.message}${profile}`;
}

// 执行结果里一环怎么说：launched_* 是事实陈述，failed 给退出码与分类建议。
export function launchResultLine(tried: LaunchAttemptResult, t: T = tZh): string {
  const tool = launchToolName(tried.tool, t);
  switch (tried.status) {
    case "launched_admin": return t("{tool} 已按管理员启动", { tool });
    case "launched_running": return t("{tool} 运行中（进程 {pid}）", { tool, pid: tried.pid ?? "?" });
    case "launched_exited_zero": return t("{tool} 工具正常退出（游戏可能已关）", { tool });
    case "spawn_failed": return t("{tool} 进程没拉起来", { tool });
    default: {
      const head = t("{tool} 异常退出（退出码 {code}）", { tool, code: tried.exit_code ?? t("未知") });
      return tried.classification
        ? t("{head}：{message} {suggestion}", { head, message: tried.classification.message, suggestion: tried.classification.suggestion })
        : head;
    }
  }
}

// VNDB 匹配（issue #38）：五种状态各有下一步；限流/降级不冒充查无此作。
export function vndbStatusLabel(status: VndbMatch["status"], t: T = tZh): string {
  return {
    matched: t("已匹配"),
    ambiguous: t("有多个候选"),
    not_found: t("未找到"),
    degraded: t("VNDB 暂时查不了"),
    rate_limited: t("VNDB 限流中"),
  }[status];
}

export function vndbStatusLine(match: VndbMatch, t: T = tZh): string {
  if (match.status === "matched") {
    if (!match.vn) return t("VNDB 返回了已匹配状态，但没有条目信息。");
    const alt = match.vn.alttitle && match.vn.alttitle !== match.vn.title ? ` / ${match.vn.alttitle}` : "";
    return t("已匹配 VNDB 条目「{title}{alt}」（标题匹配度 {percent}%）", {
      title: match.vn.title, alt, percent: Math.round(match.vn.confidence * 100),
    });
  }
  if (match.status === "ambiguous") {
    return t("有 {count} 个标题接近的候选，没有自动绑定；核对 VNDB 页面后把资料标题改成准确标题再匹配。", { count: match.candidates.length });
  }
  if (match.status === "not_found") {
    return t("VNDB 没找到标题足够接近的条目；可以把资料标题改成官方标题再试。");
  }
  if (match.status === "rate_limited") {
    const wait = match.retry_after ? t("约 {seconds} 秒后", { seconds: Math.ceil(match.retry_after) }) : t("稍后");
    return t("VNDB 查询被限流，{wait}再试{detail}。", { wait, detail: match.detail ? `（${match.detail}）` : "" });
  }
  return t("VNDB 暂时查不了：{detail}。稍后重试；这不代表游戏不存在。", { detail: match.detail || t("网络或服务异常") });
}

// 缓存/过期缓存必须说清，别让过期数据冒充实时结果。
export function vndbSourceNote(source: string, t: T = tZh): string {
  if (source === "live") return t("来源：VNDB 实时查询");
  if (source === "cache") return t("来源：VNDB 本地缓存");
  if (source === "stale") return t("来源：VNDB 过期缓存（暂时连不上 VNDB，数据可能不是最新）");
  return "";
}

export function vndbCandidateLine(
  candidate: { title: string; alttitle: string; confidence: number }, t: T = tZh,
): string {
  const alt = candidate.alttitle && candidate.alttitle !== candidate.title ? ` / ${candidate.alttitle}` : "";
  return t("{title}{alt}（匹配度 {percent}%）", { title: candidate.title, alt, percent: Math.round(candidate.confidence * 100) });
}

export function vndbLanguageName(code: string, t: T = tZh): string {
  const names: Record<string, string> = {
    ja: t("日语"), en: t("英语"), zh: t("中文"), "zh-Hans": t("简体中文"), "zh-Hant": t("繁体中文"), ko: t("韩语"),
    ru: t("俄语"), es: t("西班牙语"), fr: t("法语"), de: t("德语"), it: t("意大利语"), vi: t("越南语"),
    "pt-br": t("葡语（巴西）"), pl: t("波兰语"), tr: t("土耳其语"),
  };
  return names[code] ?? code;
}

// VNDB 平台码 → 人话；认不出的原样显示，不猜。
export function vndbPlatformName(code: string, t: T = tZh): string {
  const names: Record<string, string> = {
    win: "Windows", ps2: "PS2", ps3: "PS3", ps4: "PS4", psp: "PSP", psv: "PS Vita",
    swi: "Switch", and: "Android", ios: "iOS", mob: t("手机"), vnd: t("网页"), xb3: "Xbox 360",
  };
  return names[code] ?? code;
}

// 发行版形态是本地推断的，必须标「本地推断」并给证据；patch 指这条
// release 本身是补丁发行（不是本体有无补丁），false 不说「无补丁」；
// patch/official 未知就不说。rtype 是完整度（试玩/部分/完整）。
export function vndbReleaseLine(release: VndbRelease, t: T = tZh): string {
  const parts = [release.title || release.alttitle || release.id];
  if (release.alttitle && release.alttitle !== release.title) parts.push(release.alttitle);
  parts.push(release.edition_source === "inferred"
    ? t("{label}（本地推断{evidence}）", {
      label: release.edition_label, evidence: release.edition_evidence ? t("：{detail}", { detail: release.edition_evidence }) : "",
    })
    : release.edition_label);
  const rtype = { trial: t("试玩版"), partial: t("部分内容"), complete: t("完整版") }[release.rtype];
  if (rtype) parts.push(rtype);
  if (release.released) parts.push(release.released);
  if (release.platforms.length) parts.push(release.platforms.map(code => vndbPlatformName(code, t)).join("/"));
  if (release.languages.length) parts.push(t("语言：{names}", { names: release.languages.map(code => vndbLanguageName(code, t)).join("/") }));
  if (release.mtl_languages.length) {
    parts.push(t("其中机翻：{names}", { names: release.mtl_languages.map(code => vndbLanguageName(code, t)).join("/") }));
  }
  if (release.patch === true) parts.push(t("补丁发行（非完整本体）"));
  if (release.official === true) parts.push(t("官方"));
  else if (release.official === false) parts.push(t("非官方"));
  return parts.join(" · ");
}

export function patchSourceLabel(source: PatchAnnotation["source"], t: T = tZh): string {
  return {
    declared: t("文案/站点声明"), inferred: t("规则推断"), manual: t("人工标注"), unknown: t("未标注"),
  }[source];
}

// 标注行：类型带来源与置信度，未知不冒充人工；AI 相关明标。
export function patchAnnotationLine(annotation: PatchAnnotation, t: T = tZh): string {
  const editions = annotation.edition_labels.length
    ? annotation.edition_labels.join(t("、")) : t("未标注");
  return t("补丁类型：{type}{ai}", { type: annotation.patch_type_label, ai: annotation.is_ai ? t("（AI 相关）") : "" })
    + t(" · 适用发行版：{editions}", { editions })
    + t(" · 标注来源：{source}（置信度 {percent}%）", { source: patchSourceLabel(annotation.source, t), percent: Math.round(annotation.confidence * 100) });
}

// 兼容结论：ok 只说未发现冲突，不替用户保证装了就有用。
export function patchCompatHeadline(compat: PatchCompatibility, t: T = tZh): string {
  return compat.ok ? t("版本与发行版未发现冲突。") : t("不兼容，装上去大概率没用。");
}

// 剪贴板错误（含 G5「一个后端都没启用」）：后端 message 已是人话，直接给用户看，
// 不叠 [code]。返回 null 表示交回 errorText(e) 原样显示。
export function clipboardErrorText(code: string | null, message: string): string | null {
  if (code === "clipboard_no_backend_enabled" || code === "no_backend_enabled") return message;
  return null;
}

// 翻译工坊（issue #36）文案层：状态说事实，错误给下一步。
export function lunaHookLabel(state: LunaHookAssessment["state"], t: T = tZh): string {
  return {
    service_off: t("服务未连上"),
    hook_ok: t("HOOK 正常"),
    hook_silent: t("连上了但没收到原文"),
    waiting: t("等待原文"),
  }[state];
}

export function lunaStatusLine(status: LunaWsStatus, t: T = tZh): string {
  // 未启动时后端的 detail 是接口调用语（POST /api/…），不透出到界面。
  if (!status.running) return t("未启动。先探测 Luna 的网络服务，再点启动。");
  const parts = [status.connected ? t("已连接") : t("未连接")];
  if (typeof status.received === "number") parts.push(t("收到 {count} 句", { count: status.received }));
  if (status.reconnects) parts.push(t("重连 {count} 次", { count: status.reconnects }));
  return parts.join(" · ");
}

export function clipboardScopeLabel(scope: ClipboardStatus["backend_scope"], t: T = tZh): string {
  return { none: t("无启用的后端"), local: t("只用本地后端"), cloud: t("含云端后端") }[scope];
}

// 后端 409 的话里带「confirm=true」接口语，转成人话；认不出结构就原样展示。
// 正则匹配的是后端返回的中文原文，不随界面语言变。
export function clipboardConfirmLine(message: string, t: T = tZh): string {
  const m = message.match(/发到云端后端（([^）]+)）/) ;
  if (!m) return message;
  return t("剪贴板翻译会把复制的内容发到云端后端（{name}）。确认后才开启；只用本地后端（如 Ollama）不用确认。", { name: m[1] });
}

// 翻译失败按错误码给下一步，不贴原始异常。
export function translateErrorGuidance(code: string, t: T = tZh): string {
  if (code === "no_backend_enabled") return t("还没有启用的翻译后端：在下方配置里启用一个（本地 Ollama 或云端 API）。");
  if (code === "backend_disabled") return t("这个后端没有启用：先在配置里勾选启用，或把后端换成自动。");
  if (code === "empty_text") return t("要翻译的文本是空的。");
  return t("翻译后端暂时不可用：检查网络或后端配置，稍后重试，或换个后端。");
}

// 时长记账（issue #184）：秒 → 人话；无记录/0 秒回空串（界面不渲染该行）。
export function playtimeText(seconds: number | undefined, t: T = tZh): string {
  const s = Math.max(0, Math.floor(seconds ?? 0));
  if (s <= 0) return "";
  if (s < 60) return t("不到 1 分钟");
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h === 0) return t("{m} 分钟", { m });
  return t("{h} 小时 {m} 分", { h, m });
}

export function translateBackendName(kind: string, t: T = tZh): string {
  return {
    ollama: t("Ollama 本地模型"),
    openai_compatible: t("OpenAI 兼容 API（自备 key）"),
    microsoft_free: t("微软免费端点（非官方）"),
    google_free: t("谷歌免费端点（非官方）"),
  }[kind] ?? kind;
}

// 术语表每行「原词=译词」（也认 ＞→），有解析不了的行返回 null 让用户改。
export function glossaryParse(text: string): Record<string, string> | null {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const t = line.trim();
    if (!t) continue;
    const m = t.match(/^(.+?)\s*[=＝>＞→]\s*(.+)$/);
    if (!m) return null;
    out[m[1].trim()] = m[2].trim();
  }
  return out;
}

export function glossaryLines(glossary: Record<string, string>): string {
  return Object.entries(glossary).map(([src, tgt]) => `${src}=${tgt}`).join("\n");
}

export type ConnState = "checking" | "connected" | "unauthorized" | "unreachable" | "not_configured";

// 连接卡文案（issue #99/#108/#122）：每个状态给标题 + 人话下一步。
// 密钥态要说清它是什么、为什么需要、去哪找；断线态给分步自助与自动重连。
export function connectionGuide(
  conn: ConnState,
  runtime: string,
  retryCount: number,
  t: T = tZh,
): { title: string; detail: string; hint?: string } {
  if (conn === "checking") return { title: t("正在连接本地服务…"), detail: "" };
  if (conn === "unauthorized") {
    if (runtime === "tauri") {
      return {
        title: t("需要本机连接码"),
        detail: t("桌面版会自动带上连接码，出现这页说明自动传递没成功：完全关闭本程序后重新打开一次即可。"),
      };
    }
    return {
      title: t("需要本机连接码"),
      detail: t("这不是账号密码，也不用注册——它是本机自己的访问口令，用来防止电脑上的其他程序或网页乱动你的文件。用浏览器打开时需要手填一次。"),
      hint: t("去哪找：启动后台时窗口里会打印一行 GG_AGENT_TOKEN=××××（自己没定的话程序会随机生成并打印）。复制等号后面的部分填到下面即可；填错了会一直停在这一页。"),
    };
  }
  if (conn === "not_configured") {
    return {
      title: t("还差一步：选一个放游戏的文件夹"),
      detail: t("这个文件夹用来存放下载和解压出来的游戏，建议选空间大的磁盘。设置好之后就能开始下载和解压。"),
      hint: t("设置方法见 README「三步上手」。"),
    };
  }
  if (conn === "unreachable") {
    const retry = retryCount > 0
      ? t(" 正在自动重连（第 {count} 次，每 5 秒一次），成功会自动恢复，不用一直点。", { count: retryCount })
      : "";
    const steps = runtime === "browser"
      ? t("本程序分两层：眼前的界面和背后的本地服务。现在后台没响应。可以按顺序试：1) 先把后台启动起来（开发模式：python -m gg_agent.server）；2) 完全关闭本程序后重新打开；3) 重启电脑；4) 看是否被杀毒软件拦截。")
      : t("程序的后台部分没有启动成功。可以按顺序试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。");
    return {
      title: t("后台没有启动成功"),
      detail: t("{steps} 还不行就点「复制诊断信息」发给维护者求助。{retry}", { steps, retry }),
    };
  }
  return { title: t("未连接到本地服务"), detail: "" };
}

// Agent 内核状态（#114/#141）：当前连的是哪个内核、没接模型时下一步装什么。
export function availableKernels(kernels: AgentKernels | null): AgentKernel[] {
  return (kernels?.kernels ?? []).filter(k => k.available);
}

export function kernelConnectionLabel(kernels: AgentKernels | null, chosen?: string | null, t: T = tZh): string {
  if (!kernels) return t("正在检测 Agent 内核…");
  const avail = availableKernels(kernels);
  if (!avail.length) return t("本地指令 · 未接模型");
  const active = avail.find(k => k.id === chosen) ?? avail[0];
  return t("当前连接：{title}（ACP 内核）", { title: active.title });
}

// 未接模型时的下一步：逐内核给装法（已装的标可用），不编路径。
export function kernelSetupSteps(
  kernels: AgentKernels | null, t: T = tZh,
): { id: string; title: string; line: string }[] {
  return (kernels?.kernels ?? []).map(k => ({
    id: k.id, title: k.title,
    line: k.available ? t("已安装，可直接选择使用") : k.install_hint,
  }));
}

// 内核建会话/发话失败的如实呈现：带内核名与原因；认证类失败给登录指引。
// 斜杠/横杠指令我们不拦——原样进内核，报什么就透什么。
// Unity/XUnity 判定行（issue #36）：后端与位数是判定事实，选包只报形态；
// blocked 时把第一条原因给全，不让用户对着「不能装」猜。
export function unityXunityLine(plan: UnityXunityPlan, t: T = tZh): string {
  const backend = {
    mono: "Mono", il2cpp: "IL2CPP", conflict: t("Mono/IL2CPP 特征冲突"), unknown: t("后端未判定"),
  }[plan.inspection.backend];
  const head = t("Unity {backend}{bits}", { backend, bits: plan.inspection.bits ? t(" · {bits} 位", { bits: plan.inspection.bits }) : "" });
  if (plan.status === "already_installed") return t("{head} · 已装 XUnity.AutoTranslator", { head });
  if (plan.status === "blocked") return t("{head} · 暂不能自动装：{reason}", { head, reason: plan.blockers[0] ?? t("见详情") });
  if (plan.status === "ready") {
    const pkgs = plan.packages.map((p) => p.asset_pattern).join(" + ");
    return t("{head} · 可装 XUnity（需官方包 {pkgs}；下载与真机出中文待验证）", { head, pkgs });
  }
  return head;
}

// ACP 流事件累积（#141 补全）：思考、工具调用、上下文用量都从
// session/update 里收出来；认不出的更新原样忽略，不打断文本流。
export type AgentToolTrace = { id: string; title: string; status: string };
export type AgentStreamState = {
  text: string;
  thought: string;
  tools: AgentToolTrace[];
  usage: { used: number; size: number } | null;
};

export function emptyAgentStream(): AgentStreamState {
  return { text: "", thought: "", tools: [], usage: null };
}

// turn_failed/failed 的内核错误必须透出来，不能吞成「已完成但没有返回文本」。
export function agentTurnFailure(kind: string, data: Record<string, unknown>, t: T = tZh): string | null {
  if (kind !== "turn_failed" && kind !== "failed") return null;
  const err = typeof data.error === "string" ? data.error.trim() : "";
  return err || t("Agent 本轮执行失败（内核未给出具体原因）。");
}

// 兜底轮询必须等 prompt POST 已下发且会话离开 running/starting 后再收尾；
// 否则刚建完会话的 idle 会被 1.5s 轮询误判成「本轮已完成」。
export function agentPollShouldFinish(status: string, promptAcknowledged: boolean): boolean {
  return promptAcknowledged && status !== "running" && status !== "starting";
}

// 内核链路的失败要和本地流水线的失败分开说（issue #212）。以前建会话、发
// prompt 的异常也被兜底 catch 一把抓，画成带「前往解压」按钮的本地失败卡，
// 看不出是内核没登录。这里给它单独一种错误，兜底认出来就如实说连的是谁、为什么失败。
export class KernelFailure extends Error {
  cause: unknown;
  constructor(cause: unknown) {
    // 这里不翻译：原因在显示时由 kernelFailureText 按当前语言生成
    super(cause instanceof Error ? cause.message : String(cause ?? ""));
    this.cause = cause;
  }
}

// 认证类的内核报错长这样（各内核的措辞不统一，所以按关键词认，认不出就只报原因）。
const KERNEL_LOGIN_HINTS = [
  "authentication", "unauthorized", "not logged", "login", "log in", "sign in", "credential",
  "api key", "apikey", "401", "403",
  "登录", // i18n:ignore 认内核报错用的关键词，不是界面文案
  "认证", // i18n:ignore 认内核报错用的关键词，不是界面文案
  "凭据", // i18n:ignore 认内核报错用的关键词，不是界面文案
];

/** 内核给的原始原因；没给就说没给。太长的截断，别把整段内核日志糊到对话里。 */
export function kernelFailureReason(error: unknown, t: T = tZh): string {
  const raw = (error instanceof Error ? error.message : String(error ?? "")).trim();
  const text = raw || t("内核没有给出具体原因。");
  return text.length > 300 ? `${text.slice(0, 300)}…` : text;
}

export function kernelFailureNeedsLogin(reason: string): boolean {
  const low = reason.toLowerCase();
  return KERNEL_LOGIN_HINTS.some(hint => low.includes(hint));
}

/** 连的是哪个内核：选中的那个；没选就是侧车会用的第一个可用的。 */
export function kernelTitleFor(
  kernels: AgentKernels | null, chosen: string | null | undefined, t: T = tZh,
): string {
  const all = kernels?.kernels ?? [];
  const picked = all.find(k => k.id === chosen) ?? all.find(k => k.available) ?? all[0];
  return picked?.title ?? t("Agent 内核");
}

export function kernelFailureText(
  error: unknown, kernels: AgentKernels | null, chosen: string | null | undefined, t: T = tZh,
): string {
  const reason = kernelFailureReason(error, t);
  const head = t("连接 {kernel} 失败：{reason}", { kernel: kernelTitleFor(kernels, chosen, t), reason });
  if (!kernelFailureNeedsLogin(reason)) return head;
  return `${head}\n\n${t("这是登录问题。先在终端登录这个内核（装法见内核下拉里的提示），登录后点「新对话」再试。")}`;
}

export function kernelProbeTimeoutMs(raw?: string): number {
  const ms = Number(raw);
  return raw?.trim() && Number.isFinite(ms) ? Math.max(5_000, Math.min(15_000, Math.round(ms))) : 10_000;
}

export const KERNEL_PROBE_TIMEOUT_MS = kernelProbeTimeoutMs(import.meta.env?.VITE_GG_KERNEL_PROBE_TIMEOUT_MS);
export type KernelProbeState = {
  kernels: AgentKernels | null;
  error: "timeout" | "offline" | "failed" | null;
  checking: boolean;
};

/** 首次、回前台、定时、重试和安装后刷新共用一个请求。失败只更新提示，不清空上次的清单。 */
export function createKernelProbe(
  load: (signal: AbortSignal) => Promise<AgentKernels>,
  update: (state: KernelProbeState) => void,
) {
  let state: KernelProbeState = { kernels: null, error: null, checking: false };
  let pending: Promise<AgentKernels | null> | null = null;
  let cancel: (() => void) | null = null;
  let stopped = false;

  async function read(signal: AbortSignal): Promise<AgentKernels | "offline" | "failed"> {
    try {
      const data = await load(signal);
      if (!Array.isArray(data?.kernels) || !data.kernels.every(k => k && typeof k.available === "boolean")
        || data.available !== data.kernels.some(k => k.available)) return "failed";
      return data;
    } catch (error) {
      return error instanceof SidecarUnreachable ? "offline" : "failed";
    }
  }

  function refresh(): Promise<AgentKernels | null> {
    if (stopped) return Promise.resolve(null);
    if (pending) return pending;
    const controller = new AbortController();
    const deadline = Date.now() + KERNEL_PROBE_TIMEOUT_MS;
    // 先起计时器，再等侧车就绪、fetch 和响应体。底层即便不理 abort，也要按时释放重试入口。
    let timer: ReturnType<typeof setTimeout>;
    const timeout = new Promise<"timeout">(resolve => {
      cancel = () => {
        clearTimeout(timer);
        resolve("timeout");
        controller.abort();
      };
      timer = setTimeout(cancel, KERNEL_PROBE_TIMEOUT_MS);
    });
    pending = Promise.race([timeout, read(controller.signal)]).then(result => {
      clearTimeout(timer);
      pending = null;
      cancel = null;
      if (stopped) return null;
      // 后台窗口可能延迟执行计时器，过期的成功响应也不能写回。
      if (controller.signal.aborted || Date.now() >= deadline) result = "timeout";
      if (typeof result === "string") {
        state = { ...state, error: result, checking: false };
      } else {
        const kernels = sameKernels(state.kernels, result) ? state.kernels : result;
        state = { kernels, error: null, checking: false };
      }
      update(state);
      return typeof result === "string" ? null : result;
    });
    update({ ...state, checking: true });
    return pending;
  }

  return { refresh, stop() { stopped = true; cancel?.(); } };
}

// 内核列表自动重拉（issue #212）：在终端里装好或登录一个内核，回到窗口就该
// 看得到，不用刷新页面。定时和窗口回到前台各触发一次；窗口不可见时不拉。
export const KERNEL_REFRESH_MS = 60_000;

export type ListenTarget = {
  addEventListener(type: string, listener: () => void): void;
  removeEventListener(type: string, listener: () => void): void;
};

/** 注册定时和回前台的重拉，返回停止函数（组件卸载时调）。 */
export function startKernelRefresh(
  refresh: () => void,
  target: ListenTarget,
  isVisible: () => boolean,
  everyMs: number = KERNEL_REFRESH_MS,
): () => void {
  const wake = () => {
    if (isVisible()) refresh();
  };
  target.addEventListener("focus", wake);
  target.addEventListener("visibilitychange", wake);
  const timer = setInterval(wake, everyMs);
  return () => {
    clearInterval(timer);
    target.removeEventListener("focus", wake);
    target.removeEventListener("visibilitychange", wake);
  };
}

/** 两次检测结果一样就沿用旧对象，内核下拉不必每分钟白重绘一次。 */
export function sameKernels(a: AgentKernels | null, b: AgentKernels | null): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

// 切换内核时的上下文交接摘要：只取干净的「用户指令 + 助手最终回复 + 工具动作轨迹」，
// 不带思考过程和原始 JSON chunk。超预算时先压单条长度、再丢最早轮次，保证最近上下文原样连续。
export type HandoffSourceTurn = {
  prompt: string;
  answer: { text?: string; tools?: AgentToolTrace[] };
};

export type KernelHandoff = { text: string; turns: number; chars: number };

function compactLine(text: string): string {
  return (text || "").replace(/\r\n/g, "\n").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}

function clipHeadTail(text: string, maxChars: number, t: T = tZh): string {
  if (text.length <= maxChars) return text;
  const head = Math.floor(maxChars * 0.7);
  const tail = maxChars - head - 16;
  return `${text.slice(0, head)}${t("\n…（中间 {count} 字略）…\n", { count: text.length - head - tail })}${text.slice(-Math.max(0, tail))}`;
}

// 占位回复（界面在内核还没回话时显示的那两句）不算产出，交接时跳过；
// 界面语言变了占位句也跟着变，所以这里用同一个 t 现取。
export function buildKernelHandoff(turns: HandoffSourceTurn[], maxChars = 12000, t: T = tZh): KernelHandoff {
  const placeholders = new Set([t("正在核对工作区…"), t("Agent 正在工作…")]);
  const items: string[] = [];
  for (const turn of turns) {
    const userText = compactLine(turn.prompt || "");
    const rawAnswer = compactLine(turn.answer?.text || "");
    const answerText = placeholders.has(rawAnswer) ? "" : rawAnswer;
    const tools = (turn.answer?.tools ?? []).slice(-8)
      .map(tool => `${clipHeadTail(compactLine(tool.title || t("工具")), 80, t)}(${tool.status || "unknown"})`);
    // 只交接「已有产出」的轮次（有助手回复或工具动作）。纯占位的未完结轮次不带过去，
    // 否则新内核会看到一条悬而未答的旧指令，和本轮新指令混在一起回答。
    if (!answerText && !tools.length) continue;
    const parts: string[] = [];
    if (userText) parts.push(t("用户：{text}", { text: clipHeadTail(userText, 900, t) }));
    if (tools.length) parts.push(t("  已执行工具：{tools}", { tools: tools.join(t("、")) }));
    if (answerText) parts.push(t("助手：{text}", { text: clipHeadTail(answerText, 1600, t) }));
    items.push(parts.join("\n"));
  }
  if (!items.length || maxChars < 200) return { text: "", turns: 0, chars: 0 };

  // 预算分配：单条最多占预算 1/4，避免某一轮长回复把近期全部挤掉。
  const perTurnCap = Math.max(300, Math.floor(maxChars / 4));
  let selected = items.map(s => (s.length > perTurnCap ? clipHeadTail(s, perTurnCap, t) : s));
  let omitted = 0;
  const joinAll = (arr: string[], omittedCount: number) =>
    (omittedCount > 0 ? t("[更早的 {count} 轮对话已省略，以下保留最近对话原文]\n", { count: omittedCount }) : "")
      + arr.join("\n\n");
  let body = joinAll(selected, omitted);
  while (selected.length > 1 && body.length > maxChars) {
    selected = selected.slice(1);
    omitted += 1;
    body = joinAll(selected, omitted);
  }
  if (body.length > maxChars) body = clipHeadTail(body, maxChars, t);
  return { text: body, turns: items.length - omitted, chars: body.length };
}

export function applyAgentUpdate(state: AgentStreamState, update: Record<string, unknown>): AgentStreamState {
  switch (update.sessionUpdate) {
    case "agent_message_chunk": {
      const text = (update.content as { text?: string } | undefined)?.text;
      return text ? { ...state, text: state.text + text } : state;
    }
    case "agent_thought_chunk": {
      const text = (update.content as { text?: string } | undefined)?.text;
      return text ? { ...state, thought: state.thought + text } : state;
    }
    case "tool_call": {
      if (typeof update.toolCallId !== "string") return state;
      const trace: AgentToolTrace = {
        id: update.toolCallId,
        title: typeof update.title === "string" ? update.title : "",
        status: typeof update.status === "string" && update.status ? update.status : "pending",
      };
      return { ...state, tools: [...state.tools.filter(t => t.id !== trace.id), trace] };
    }
    case "tool_call_update": {
      if (typeof update.toolCallId !== "string") return state;
      return {
        ...state,
        tools: state.tools.map(t => t.id === update.toolCallId
          ? { ...t, status: typeof update.status === "string" && update.status ? update.status : t.status }
          : t),
      };
    }
    case "usage_update": {
      if (typeof update.used !== "number" || typeof update.size !== "number") return state;
      return { ...state, usage: { used: update.used, size: update.size } };
    }
    default:
      return state;
  }
}

// `mcp__gg-agent__library_games` → `gg-agent · library_games`；别的原样。
export function agentToolName(title: string, t: T = tZh): string {
  if (!title.startsWith("mcp__")) return title || t("工具");
  const rest = title.slice(5);
  const idx = rest.indexOf("__");
  return idx > 0 ? `${rest.slice(0, idx)} · ${rest.slice(idx + 2)}` : rest;
}

export function agentToolStatusLabel(status: string, t: T = tZh): string {
  return ({
    pending: t("等待中"), in_progress: t("进行中"), completed: t("已完成"), failed: t("失败"),
  } as Record<string, string>)[status] ?? (status || t("未知"));
}

export function agentUsageLine(
  usage: { used: number; size: number } | null | undefined, t: T = tZh,
): string {
  if (!usage || !usage.size) return "";
  const size = usage.size >= 1_000_000 ? `${(usage.size / 1_000_000).toFixed(1)}M`
    : usage.size >= 1000 ? `${(usage.size / 1000).toFixed(0)}K` : String(usage.size);
  const used = usage.used >= 1000 ? `${(usage.used / 1000).toFixed(1)}K` : String(usage.used);
  return t("上下文 Token {used} / {size}", { used, size });
}

// 一轮的工作用时（内核事件时间戳之差，或前端计时兜底）。
export function agentDurationLine(elapsedMs: number | null | undefined, t: T = tZh): string {
  if (elapsedMs == null || !Number.isFinite(elapsedMs) || elapsedMs < 0) return "";
  if (elapsedMs < 60_000) {
    const seconds = elapsedMs / 1000;
    return t("用时 {seconds} 秒", { seconds: seconds < 10 ? (Math.max(100, elapsedMs) / 1000).toFixed(1) : Math.round(seconds) });
  }
  const total = Math.round(elapsedMs / 1000);
  return t("用时 {minutes} 分 {seconds} 秒", { minutes: Math.floor(total / 60), seconds: total % 60 });
}

export function agentMetaLine(
  elapsedMs: number | null | undefined,
  usage: { used: number; size: number } | null | undefined,
  t: T = tZh,
): string {
  return [agentDurationLine(elapsedMs, t), agentUsageLine(usage, t)].filter(Boolean).join(" · ");
}

// ── MCP 计划确认卡（issue #179）──────────────────────────────────────────

/** 卡片标题按操作类型说人话；未知类型不猜具体动作，给通用文案。 */
export function planCardTitle(kind: string, t: T = tZh): string {
  if (kind === "download") return t("Agent 想下载，请确认");
  if (kind === "extract") return t("Agent 想解压，请确认");
  if (kind === "deploy") return t("Agent 想入库，请确认");
  return t("Agent 想执行操作，请确认");
}

/** 确认按钮文案随操作类型；未知类型只说「确认执行」。 */
export function planConfirmLabel(kind: string, t: T = tZh): string {
  if (kind === "download") return t("确认并下载");
  if (kind === "extract") return t("确认并解压");
  if (kind === "deploy") return t("确认并入库");
  return t("确认执行");
}

/** 有效期：epoch 秒 → 当天 HH:MM；已过期的直接说已过期，不展示旧时刻。 */
export function planExpiryLine(expires: number, t: T = tZh, now = Date.now()): string {
  if (expires * 1000 <= now) return t("已过期");
  const d = new Date(expires * 1000);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}
