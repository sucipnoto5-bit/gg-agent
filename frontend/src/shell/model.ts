import type {
  AgentKernel, AgentKernels, ClipboardStatus, Job, LaunchAttempt, LaunchAttemptResult, LaunchToolId,
  LunaHookAssessment, LunaWsStatus, PatchAnnotation, PatchCompatibility, UnityXunityPlan, VndbMatch, VndbRelease,
} from "../types/api";
import type { TaskState } from "../components";

// 独立「存档」页已移除：游戏自带存档，存档位置只在体检与卸载确认里出现；
// 旧偏好里的「存档」会在 readPreferences 里按 pages 过滤掉，不用迁移。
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
export const fixedPages: Page[] = ["Agent", "游戏库", "设置"];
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
export function openlistCrumbs(path: string): Array<{ name: string; path: string }> {
  const parts = path.split("/").filter(Boolean);
  const out = [{ name: "根目录", path: "/" }];
  let cur = "";
  for (const p of parts) {
    cur += `/${p}`;
    out.push({ name: p, path: cur });
  }
  return out;
}

export function taskKindLabel(kind: string): string {
  const labels: Record<string, string> = { extract: "解压", download: "下载", "volume-verify": "分卷校验", openlist: "网盘", pan: "网盘" };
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

// VNDB 匹配（issue #38）：五种状态各有下一步；限流/降级不冒充查无此作。
export function vndbStatusLabel(status: VndbMatch["status"]): string {
  return {
    matched: "已匹配",
    ambiguous: "有多个候选",
    not_found: "未找到",
    degraded: "VNDB 暂时查不了",
    rate_limited: "VNDB 限流中",
  }[status];
}

export function vndbStatusLine(match: VndbMatch): string {
  if (match.status === "matched") {
    if (!match.vn) return "VNDB 返回了已匹配状态，但没有条目信息。";
    const alt = match.vn.alttitle && match.vn.alttitle !== match.vn.title ? ` / ${match.vn.alttitle}` : "";
    return `已匹配 VNDB 条目「${match.vn.title}${alt}」（标题匹配度 ${Math.round(match.vn.confidence * 100)}%）`;
  }
  if (match.status === "ambiguous") {
    return `有 ${match.candidates.length} 个标题接近的候选，没有自动绑定；核对 VNDB 页面后把资料标题改成准确标题再匹配。`;
  }
  if (match.status === "not_found") {
    return "VNDB 没找到标题足够接近的条目；可以把资料标题改成官方标题再试。";
  }
  if (match.status === "rate_limited") {
    const wait = match.retry_after ? `约 ${Math.ceil(match.retry_after)} 秒后` : "稍后";
    return `VNDB 查询被限流，${wait}再试${match.detail ? `（${match.detail}）` : ""}。`;
  }
  return `VNDB 暂时查不了：${match.detail || "网络或服务异常"}。稍后重试；这不代表游戏不存在。`;
}

// 缓存/过期缓存必须说清，别让过期数据冒充实时结果。
export function vndbSourceNote(source: string): string {
  if (source === "live") return "来源：VNDB 实时查询";
  if (source === "cache") return "来源：VNDB 本地缓存";
  if (source === "stale") return "来源：VNDB 过期缓存（暂时连不上 VNDB，数据可能不是最新）";
  return "";
}

export function vndbCandidateLine(candidate: { title: string; alttitle: string; confidence: number }): string {
  const alt = candidate.alttitle && candidate.alttitle !== candidate.title ? ` / ${candidate.alttitle}` : "";
  return `${candidate.title}${alt}（匹配度 ${Math.round(candidate.confidence * 100)}%）`;
}

export function vndbLanguageName(code: string): string {
  const names: Record<string, string> = {
    ja: "日语", en: "英语", zh: "中文", "zh-Hans": "简体中文", "zh-Hant": "繁体中文", ko: "韩语",
    ru: "俄语", es: "西班牙语", fr: "法语", de: "德语", it: "意大利语", vi: "越南语",
    "pt-br": "葡语（巴西）", pl: "波兰语", tr: "土耳其语",
  };
  return names[code] ?? code;
}

// VNDB 平台码 → 人话；认不出的原样显示，不猜。
export function vndbPlatformName(code: string): string {
  const names: Record<string, string> = {
    win: "Windows", ps2: "PS2", ps3: "PS3", ps4: "PS4", psp: "PSP", psv: "PS Vita",
    swi: "Switch", and: "Android", ios: "iOS", mob: "手机", vnd: "网页", xb3: "Xbox 360",
  };
  return names[code] ?? code;
}

// 发行版形态是本地推断的，必须标「本地推断」并给证据；patch 指这条
// release 本身是补丁发行（不是本体有无补丁），false 不说「无补丁」；
// patch/official 未知就不说。rtype 是完整度（试玩/部分/完整）。
export function vndbReleaseLine(release: VndbRelease): string {
  const parts = [release.title || release.alttitle || release.id];
  if (release.alttitle && release.alttitle !== release.title) parts.push(release.alttitle);
  parts.push(release.edition_source === "inferred"
    ? `${release.edition_label}（本地推断${release.edition_evidence ? `：${release.edition_evidence}` : ""}）`
    : release.edition_label);
  const rtype = { trial: "试玩版", partial: "部分内容", complete: "完整版" }[release.rtype];
  if (rtype) parts.push(rtype);
  if (release.released) parts.push(release.released);
  if (release.platforms.length) parts.push(release.platforms.map(vndbPlatformName).join("/"));
  if (release.languages.length) parts.push(`语言：${release.languages.map(vndbLanguageName).join("/")}`);
  if (release.mtl_languages.length) {
    parts.push(`其中机翻：${release.mtl_languages.map(vndbLanguageName).join("/")}`);
  }
  if (release.patch === true) parts.push("补丁发行（非完整本体）");
  if (release.official === true) parts.push("官方");
  else if (release.official === false) parts.push("非官方");
  return parts.join(" · ");
}

export function patchSourceLabel(source: PatchAnnotation["source"]): string {
  return { declared: "文案/站点声明", inferred: "规则推断", manual: "人工标注", unknown: "未标注" }[source];
}

// 标注行：类型带来源与置信度，未知不冒充人工；AI 相关明标。
export function patchAnnotationLine(annotation: PatchAnnotation): string {
  const editions = annotation.edition_labels.length ? annotation.edition_labels.join("、") : "未标注";
  return `补丁类型：${annotation.patch_type_label}${annotation.is_ai ? "（AI 相关）" : ""}`
    + ` · 适用发行版：${editions}`
    + ` · 标注来源：${patchSourceLabel(annotation.source)}（置信度 ${Math.round(annotation.confidence * 100)}%）`;
}

// 兼容结论：ok 只说未发现冲突，不替用户保证装了就有用。
export function patchCompatHeadline(compat: PatchCompatibility): string {
  return compat.ok ? "版本与发行版未发现冲突。" : "不兼容，装上去大概率没用。";
}

// 剪贴板错误（含 G5「一个后端都没启用」）：后端 message 已是人话，直接给用户看，
// 不叠 [code]。返回 null 表示交回 errorText(e) 原样显示。
export function clipboardErrorText(code: string | null, message: string): string | null {
  if (code === "clipboard_no_backend_enabled" || code === "no_backend_enabled") return message;
  return null;
}

// 翻译工坊（issue #36）文案层：状态说事实，错误给下一步。
export function lunaHookLabel(state: LunaHookAssessment["state"]): string {
  return {
    service_off: "服务未连上",
    hook_ok: "HOOK 正常",
    hook_silent: "连上了但没收到原文",
    waiting: "等待原文",
  }[state];
}

export function lunaStatusLine(status: LunaWsStatus): string {
  // 未启动时后端的 detail 是接口调用语（POST /api/…），不透出到界面。
  if (!status.running) return "未启动。先探测 Luna 的网络服务，再点启动。";
  const parts = [`${status.connected ? "已连接" : "未连接"}`];
  if (typeof status.received === "number") parts.push(`收到 ${status.received} 句`);
  if (status.reconnects) parts.push(`重连 ${status.reconnects} 次`);
  return parts.join(" · ");
}

export function clipboardScopeLabel(scope: ClipboardStatus["backend_scope"]): string {
  return { none: "无启用的后端", local: "只用本地后端", cloud: "含云端后端" }[scope];
}

// 后端 409 的话里带「confirm=true」接口语，转成人话；认不出结构就原样展示。
export function clipboardConfirmLine(message: string): string {
  const m = message.match(/发到云端后端（([^）]+)）/) ;
  if (!m) return message;
  return `剪贴板翻译会把复制的内容发到云端后端（${m[1]}）。确认后才开启；只用本地后端（如 Ollama）不用确认。`;
}

// 翻译失败按错误码给下一步，不贴原始异常。
export function translateErrorGuidance(code: string): string {
  if (code === "no_backend_enabled") return "还没有启用的翻译后端：在下方配置里启用一个（本地 Ollama 或云端 API）。";
  if (code === "backend_disabled") return "这个后端没有启用：先在配置里勾选启用，或把后端换成自动。";
  if (code === "empty_text") return "要翻译的文本是空的。";
  return "翻译后端暂时不可用：检查网络或后端配置，稍后重试，或换个后端。";
}

export function translateBackendName(kind: string): string {
  return {
    ollama: "Ollama 本地模型",
    openai_compatible: "OpenAI 兼容 API（自备 key）",
    microsoft_free: "微软免费端点（非官方）",
    google_free: "谷歌免费端点（非官方）",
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
): { title: string; detail: string; hint?: string } {
  if (conn === "checking") return { title: "正在连接本地服务…", detail: "" };
  if (conn === "unauthorized") {
    if (runtime === "tauri") {
      return {
        title: "需要本机连接码",
        detail: "桌面版会自动带上连接码，出现这页说明自动传递没成功：完全关闭本程序后重新打开一次即可。",
      };
    }
    return {
      title: "需要本机连接码",
      detail: "这不是账号密码，也不用注册——它是本机自己的访问口令，用来防止电脑上的其他程序或网页乱动你的文件。用浏览器打开时需要手填一次。",
      hint: "去哪找：启动后台时窗口里会打印一行 GG_AGENT_TOKEN=××××（自己没定的话程序会随机生成并打印）。复制等号后面的部分填到下面即可；填错了会一直停在这一页。",
    };
  }
  if (conn === "not_configured") {
    return {
      title: "还差一步：选一个放游戏的文件夹",
      detail: "这个文件夹用来存放下载和解压出来的游戏，建议选空间大的磁盘。设置好之后就能开始下载和解压。",
      hint: "设置方法见 README「三步上手」。",
    };
  }
  if (conn === "unreachable") {
    const retry = retryCount > 0
      ? ` 正在自动重连（第 ${retryCount} 次，每 5 秒一次），成功会自动恢复，不用一直点。`
      : "";
    return {
      title: "后台没有启动成功",
      detail: (runtime === "browser"
        ? "本程序分两层：眼前的界面和背后的本地服务。现在后台没响应。可以按顺序试：1) 先把后台启动起来（开发模式：python -m gg_agent.server）；2) 完全关闭本程序后重新打开；3) 重启电脑；4) 看是否被杀毒软件拦截。"
        : "程序的后台部分没有启动成功。可以按顺序试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。")
      + ` 还不行就点「复制诊断信息」发给维护者求助。${retry}`,
    };
  }
  return { title: "未连接到本地服务", detail: "" };
}

// Agent 内核状态（#114/#141）：当前连的是哪个内核、没接模型时下一步装什么。
export function availableKernels(kernels: AgentKernels | null): AgentKernel[] {
  return (kernels?.kernels ?? []).filter(k => k.available);
}

export function kernelConnectionLabel(kernels: AgentKernels | null, chosen?: string | null): string {
  if (!kernels) return "正在检测 Agent 内核…";
  const avail = availableKernels(kernels);
  if (!avail.length) return "本地指令 · 未接模型";
  const active = avail.find(k => k.id === chosen) ?? avail[0];
  return `当前连接：${active.title}（ACP 内核）`;
}

// 未接模型时的下一步：逐内核给装法（已装的标可用），不编路径。
export function kernelSetupSteps(kernels: AgentKernels | null): { id: string; title: string; line: string }[] {
  return (kernels?.kernels ?? []).map(k => ({
    id: k.id, title: k.title,
    line: k.available ? "已安装，可直接选择使用" : k.install_hint,
  }));
}

// Unity/XUnity 判定行（issue #36）：后端与位数是判定事实，选包只报形态；
// blocked 时把第一条原因给全，不让用户对着「不能装」猜。
export function unityXunityLine(plan: UnityXunityPlan): string {
  const backend = { mono: "Mono", il2cpp: "IL2CPP", conflict: "Mono/IL2CPP 特征冲突", unknown: "后端未判定" }[plan.inspection.backend];
  const head = `Unity ${backend}${plan.inspection.bits ? ` · ${plan.inspection.bits} 位` : ""}`;
  if (plan.status === "already_installed") return `${head} · 已装 XUnity.AutoTranslator`;
  if (plan.status === "blocked") return `${head} · 暂不能自动装：${plan.blockers[0] ?? "见详情"}`;
  if (plan.status === "ready") {
    const pkgs = plan.packages.map((p) => p.asset_pattern).join(" + ");
    return `${head} · 可装 XUnity（需官方包 ${pkgs}；下载与真机出中文待验证）`;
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
export function agentTurnFailure(kind: string, data: Record<string, unknown>): string | null {
  if (kind !== "turn_failed" && kind !== "failed") return null;
  const err = typeof data.error === "string" ? data.error.trim() : "";
  return err || "Agent 本轮执行失败（内核未给出具体原因）。";
}

// 兜底轮询必须等 prompt POST 已下发且会话离开 running/starting 后再收尾；
// 否则刚建完会话的 idle 会被 1.5s 轮询误判成「本轮已完成」。
export function agentPollShouldFinish(status: string, promptAcknowledged: boolean): boolean {
  return promptAcknowledged && status !== "running" && status !== "starting";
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

function clipHeadTail(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text;
  const head = Math.floor(maxChars * 0.7);
  const tail = maxChars - head - 16;
  return `${text.slice(0, head)}\n…（中间 ${text.length - head - tail} 字略）…\n${text.slice(-Math.max(0, tail))}`;
}

export function buildKernelHandoff(turns: HandoffSourceTurn[], maxChars = 12000): KernelHandoff {
  const placeholders = new Set(["正在核对工作区…", "Agent 正在工作…"]);
  const items: string[] = [];
  for (const t of turns) {
    const userText = compactLine(t.prompt || "");
    const rawAnswer = compactLine(t.answer?.text || "");
    const answerText = placeholders.has(rawAnswer) ? "" : rawAnswer;
    const tools = (t.answer?.tools ?? []).slice(-8)
      .map(tool => `${clipHeadTail(compactLine(tool.title || "工具"), 80)}(${tool.status || "unknown"})`);
    // 只交接「已有产出」的轮次（有助手回复或工具动作）。纯占位的未完结轮次不带过去，
    // 否则新内核会看到一条悬而未答的旧指令，和本轮新指令混在一起回答。
    if (!answerText && !tools.length) continue;
    const parts: string[] = [];
    if (userText) parts.push(`用户：${clipHeadTail(userText, 900)}`);
    if (tools.length) parts.push(`  已执行工具：${tools.join("、")}`);
    if (answerText) parts.push(`助手：${clipHeadTail(answerText, 1600)}`);
    items.push(parts.join("\n"));
  }
  if (!items.length || maxChars < 200) return { text: "", turns: 0, chars: 0 };

  // 预算分配：单条最多占预算 1/4，避免某一轮长回复把近期全部挤掉。
  const perTurnCap = Math.max(300, Math.floor(maxChars / 4));
  let selected = items.map(s => (s.length > perTurnCap ? clipHeadTail(s, perTurnCap) : s));
  let omitted = 0;
  const joinAll = (arr: string[], omittedCount: number) =>
    (omittedCount > 0 ? `[更早的 ${omittedCount} 轮对话已省略，以下保留最近对话原文]\n` : "") + arr.join("\n\n");
  let body = joinAll(selected, omitted);
  while (selected.length > 1 && body.length > maxChars) {
    selected = selected.slice(1);
    omitted += 1;
    body = joinAll(selected, omitted);
  }
  if (body.length > maxChars) body = clipHeadTail(body, maxChars);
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
export function agentToolName(title: string): string {
  if (!title.startsWith("mcp__")) return title || "工具";
  const rest = title.slice(5);
  const idx = rest.indexOf("__");
  return idx > 0 ? `${rest.slice(0, idx)} · ${rest.slice(idx + 2)}` : rest;
}

export function agentToolStatusLabel(status: string): string {
  return ({
    pending: "等待中", in_progress: "进行中", completed: "已完成", failed: "失败",
  } as Record<string, string>)[status] ?? (status || "未知");
}

export function agentUsageLine(usage: { used: number; size: number } | null | undefined): string {
  if (!usage || !usage.size) return "";
  const size = usage.size >= 1_000_000 ? `${(usage.size / 1_000_000).toFixed(1)}M`
    : usage.size >= 1000 ? `${(usage.size / 1000).toFixed(0)}K` : String(usage.size);
  const used = usage.used >= 1000 ? `${(usage.used / 1000).toFixed(1)}K` : String(usage.used);
  return `上下文 Token ${used} / ${size}`;
}

// 一轮的工作用时（内核事件时间戳之差，或前端计时兜底）。
export function agentDurationLine(elapsedMs: number | null | undefined): string {
  if (elapsedMs == null || !Number.isFinite(elapsedMs) || elapsedMs < 0) return "";
  if (elapsedMs < 60_000) {
    const seconds = elapsedMs / 1000;
    return `用时 ${seconds < 10 ? (Math.max(100, elapsedMs) / 1000).toFixed(1) : Math.round(seconds)} 秒`;
  }
  const total = Math.round(elapsedMs / 1000);
  return `用时 ${Math.floor(total / 60)} 分 ${total % 60} 秒`;
}

export function agentMetaLine(
  elapsedMs: number | null | undefined,
  usage: { used: number; size: number } | null | undefined,
): string {
  return [agentDurationLine(elapsedMs), agentUsageLine(usage)].filter(Boolean).join(" · ");
}
