import { describe, expect, it } from "vitest";
import {
  agentDurationLine, agentMetaLine, agentPollShouldFinish, agentToolName, agentToolStatusLabel,
  agentTurnFailure, agentUsageLine, applyAgentUpdate, availableKernels, buildKernelHandoff,
  clipboardConfirmLine, clipboardErrorText, clipboardScopeLabel, combineJobs,
  connectionGuide, emptyAgentStream, glossaryLines, glossaryParse, historyNote, isUserArea,
  kernelConnectionLabel, kernelSetupSteps, launchAttemptLine, launchResultLine, launchToolName,
  lunaHookLabel, lunaStatusLine,
  patchAnnotationLine, patchCompatHeadline, patchSourceLabel, taskActions, taskDetail, taskDisplay,
  taskFilterMatches, taskFilters, taskKindLabel, topDirs, translateBackendName,
  translateErrorGuidance, vndbCandidateLine, vndbLanguageName,
  vndbPlatformName, vndbReleaseLine, vndbSourceNote, vndbStatusLabel, vndbStatusLine,
} from "../src/shell/model";
import type { AgentKernels, Job, PatchAnnotation, VndbMatch, VndbRelease } from "../src/types/api";

const example: Job = {
  id: "1", kind: "download", label: "下载", status: "running", progress: null,
  message: "内部事件文本", result: null, error: null, created_at: 1, updated_at: 1,
};

describe("任务中心", () => {
  it("网盘提交回执不等于本机已有文件", () => {
    const job = { ...example, status: "done", result: { route: "pan-engine", state: "submitted" } } as const;
    expect(taskDisplay(job)).toEqual({ state: "idle", label: "已提交网盘" });
    expect(taskDetail(job)).toContain("暂未确认");
  });
  it("等待密码与普通失败分开，消息不回显内部文本", () => {
    const job = { ...example, status: "failed", error: { code: "password_required", message: "内部事件文本" } } as const;
    expect(taskDisplay(job).state).toBe("needs_you");
    expect(taskDisplay({ ...job, error: null }).state).toBe("blocked");
    expect(taskDetail(job)).not.toContain("内部事件文本");
  });
  it("逐卷校验任务按结果状态显示，不把校验报告当成下载回执", () => {
    const noList = {
      ...example, kind: "volume-verify", status: "done", result: { status: "no_checklist" },
    } as Job;
    const problems = {
      ...example, kind: "volume-verify", status: "done", result: { status: "problems" },
    } as Job;
    const ok = {
      ...example, kind: "volume-verify", status: "done", result: { status: "ok" },
    } as Job;
    expect(taskDisplay(noList)).toEqual({ state: "needs_you", label: "需要校验列表" });
    expect(taskDetail(noList)).toContain("无法点名");
    expect(taskDisplay(problems)).toEqual({ state: "blocked", label: "发现分卷问题" });
    expect(taskDetail(problems)).toContain("缺卷、坏卷");
    expect(taskDisplay(ok)).toEqual({ state: "done", label: "校验通过" });
    expect(taskDetail(ok)).toBe("已完成逐卷校验。");
  });
  it("取消分两步：已请求时显示正在取消且不给入口，落地后是已取消并可重试", () => {
    const requested = { ...example, cancel_requested: true } as Job;
    expect(taskDisplay(requested)).toEqual({ state: "working", label: "正在取消" });
    expect(taskDetail(requested)).toContain("等当前步骤停下");
    expect(taskActions(requested).cancel).toBe(false);
    const cancelled = { ...example, status: "cancelled" } as Job;
    expect(taskDisplay(cancelled)).toEqual({ state: "idle", label: "已取消" });
    expect(taskDetail(cancelled)).toBe("任务已取消，可以重试。");
    expect(taskActions(cancelled)).toEqual({ cancel: false, retry: true });
  });
  it("服务重启打断的任务说明原因并可重试；没有重试参数的类型不给入口", () => {
    const interrupted = {
      ...example, status: "failed", error: { code: "interrupted", message: "内部事件文本" },
    } as Job;
    expect(taskDisplay(interrupted)).toEqual({ state: "blocked", label: "被中断" });
    expect(taskDetail(interrupted)).toContain("重启");
    expect(taskDetail(interrupted)).not.toContain("内部事件文本");
    expect(taskActions(interrupted).retry).toBe(true);
    const verify = { ...example, kind: "volume-verify", status: "failed" } as Job;
    expect(taskActions(verify)).toEqual({ cancel: false, retry: false });
    expect(taskDetail({ ...verify, status: "cancelled" } as Job)).toContain("对应页面");
    expect(taskActions({ ...example, status: "done" } as Job)).toEqual({ cancel: false, retry: false });
    expect(taskActions(example)).toEqual({ cancel: true, retry: false });
  });
  it("磁力/种子任务链接已落库（#185）给重试按钮；与直链同规", () => {
    const magnet = { ...example, route: "magnet", status: "failed" } as Job;
    expect(taskActions(magnet)).toEqual({ cancel: false, retry: true });
    expect(taskDetail({ ...magnet, status: "cancelled" } as Job)).toContain("可以重试");
    expect(taskActions({ ...example, route: "torrent", status: "failed" } as Job).retry).toBe(true);
    expect(taskActions({ ...example, route: "direct", status: "failed" } as Job).retry).toBe(true);
    expect(taskActions({ ...example, route: null, status: "cancelled" } as Job).retry).toBe(true);
  });
  it("筛选：已取消不算进行中但算已结束；任务类型有可读名字", () => {
    const cancelled = { ...example, status: "cancelled" } as Job;
    const failed = { ...example, status: "failed" } as Job;
    const done = { ...example, status: "done" } as Job;
    for (const job of [example, cancelled, failed, done]) expect(taskFilterMatches(job, "全部")).toBe(true);
    expect(taskFilterMatches(example, "进行中")).toBe(true);
    expect(taskFilterMatches(cancelled, "进行中")).toBe(false);
    expect(taskFilterMatches(failed, "需处理")).toBe(true);
    for (const job of [failed, cancelled, done]) expect(taskFilterMatches(job, "已结束")).toBe(true);
    expect(taskFilterMatches(example, "已结束")).toBe(false);
    expect(taskFilters).toContain("已结束");
    expect([taskKindLabel("extract"), taskKindLabel("volume-verify"), taskKindLabel("download")])
      .toEqual(["解压", "分卷校验", "下载"]);
    expect(taskKindLabel("something-new")).toBe("任务");
  });
  it("历史条数：全量比快照多时如实说明只显示最近一段", () => {
    expect(historyNote(250, 100)).toBe("共 250 条任务记录，当前显示最近 100 条。");
    expect(historyNote(3, 5)).toBe("共 5 条任务记录，重启本地服务后仍会保留。");
    expect(historyNote(undefined, 2)).toBe("共 2 条任务记录，重启本地服务后仍会保留。");
  });
  it("一键启动文案：计划环区分可尝试与跳过原因，结果环按状态说人话", () => {
    expect(launchToolName("direct")).toBe("直接启动");
    expect(launchToolName("lr")).toBe("Locale Remulator");
    const ready = {
      tool: "lr", status: "ready", reason_code: "ok", message: "已找到 LR",
      command: ["LRProc.exe"], profile: { name: "日本語" }, warnings: [],
    };
    expect(launchAttemptLine(ready as never)).toContain("可尝试 · 已找到 LR");
    expect(launchAttemptLine(ready as never)).toContain("配置：日本語");
    const skipped = {
      tool: "le", status: "skipped", reason_code: "not_installed",
      message: "没检测到 Locale Emulator。装一下再试", command: null, profile: null, warnings: [],
    };
    expect(launchAttemptLine(skipped as never)).toContain("跳过 · 没检测到");
    expect(launchResultLine({ tool: "lr", status: "launched_running", exit_code: null, pid: 4321 }))
      .toBe("Locale Remulator 运行中（进程 4321）");
    expect(launchResultLine({ tool: "direct", status: "launched_admin", exit_code: null, pid: null }))
      .toBe("直接启动 已按管理员启动");
    expect(launchResultLine({ tool: "le", status: "spawn_failed", exit_code: null, pid: null }))
      .toBe("Locale Emulator 进程没拉起来");
    const failed = launchResultLine({
      tool: "ntleas", status: "failed", exit_code: 2, pid: 99,
      classification: { kind: "bits_mismatch", message: "位数不匹配", suggestion: "换对应位数的工具" },
    });
    expect(failed).toContain("异常退出（退出码 2）");
    expect(failed).toContain("位数不匹配");
    expect(failed).toContain("换对应位数的工具");
  });
  it("断线后迟到的旧快照不覆盖较新的任务结果", () => {
    const done = { ...example, status: "done", updated_at: 2 } as const;
    expect(combineJobs([done], [example])).toEqual([done]);
    expect(combineJobs([example], [done])).toEqual([done]);
  });
  it("保留最近 100 个任务，按创建时间排序", () => {
    const rows = Array.from({ length: 111 }, (_, n) => ({ ...example, id: String(n), created_at: n }));
    const jobs = combineJobs([], rows);
    expect(jobs).toHaveLength(100);
    expect(jobs[0].id).toBe("110");
    expect(jobs[99].id).toBe("11");
  });
  it("网盘 submitted 是独立终态：归进行中、不算已结束、无取消/重试；旧库 done+submitted 同样不算结束", () => {
    const handed = { ...example, status: "submitted", result: { route: "pan-engine", state: "submitted" } } as Job;
    expect(taskDisplay(handed)).toEqual({ state: "idle", label: "已提交网盘" });
    expect(taskDetail(handed)).toContain("暂未确认");
    expect(taskActions(handed)).toEqual({ cancel: false, retry: false });
    expect(taskFilterMatches(handed, "进行中")).toBe(true);
    expect(taskFilterMatches(handed, "已结束")).toBe(false);
    expect(taskFilterMatches(handed, "需处理")).toBe(false);
    const legacy = { ...example, status: "done", result: { route: "pan-engine", state: "submitted" } } as Job;
    expect(taskFilterMatches(legacy, "已结束")).toBe(false);
    expect(taskFilterMatches(legacy, "进行中")).toBe(true);
    expect(taskFilterMatches({ ...example, status: "done", result: null } as Job, "已结束")).toBe(true);
  });
});

describe("VNDB 匹配与补丁检查", () => {
  const matched: VndbMatch = {
    status: "matched", query: "海风来信",
    vn: { id: "v123", title: "海风来信", alttitle: "Sea Breeze Letters", confidence: 0.8, vndb_url: "https://vndb.org/v123" },
    candidates: [], releases: [], source: "live", detail: "", retry_after: null,
    attribution: "数据来自 VNDB (vndb.org)，发行版形态为本地推断标注",
  };
  it("匹配成功说条目名与匹配度；多候选不冒充已绑定", () => {
    expect(vndbStatusLine(matched)).toContain("已匹配 VNDB 条目「海风来信 / Sea Breeze Letters」");
    expect(vndbStatusLine(matched)).toContain("匹配度 80%");
    const ambiguous = {
      ...matched, status: "ambiguous", vn: null,
      candidates: [{ id: "v1", title: "海风来信", alttitle: "", confidence: 0.75 },
        { id: "v2", title: "海风来信 初回版", alttitle: "", confidence: 0.72 }],
    } as VndbMatch;
    expect(vndbStatusLine(ambiguous)).toContain("没有自动绑定");
    expect(vndbCandidateLine(ambiguous.candidates[1])).toBe("海风来信 初回版（匹配度 72%）");
    expect(vndbCandidateLine({ title: "A", alttitle: "A", confidence: 0.8 })).not.toContain("/");
  });
  it("查不到、限流、降级各有诚实说法，限流给等待秒数", () => {
    expect(vndbStatusLine({ ...matched, status: "not_found", vn: null })).toContain("没找到标题足够接近");
    const limited = { ...matched, status: "rate_limited", vn: null, retry_after: 42.7, detail: "本地限流自律" } as VndbMatch;
    expect(vndbStatusLine(limited)).toContain("约 43 秒后再试");
    const degraded = { ...matched, status: "degraded", vn: null, detail: "连接超时" } as VndbMatch;
    expect(vndbStatusLine(degraded)).toContain("连接超时");
    expect(vndbStatusLine(degraded)).toContain("不代表游戏不存在");
    expect(vndbStatusLabel("matched")).toBe("已匹配");
    expect(vndbStatusLabel("degraded")).toBe("VNDB 暂时查不了");
    expect(vndbStatusLabel("not_found")).toBe("未找到");
  });
  it("缓存与过期缓存说清来源，发行版形态标本地推断，机翻语言单独说", () => {
    expect(vndbSourceNote("live")).toContain("实时查询");
    expect(vndbSourceNote("stale")).toContain("过期缓存");
    expect(vndbSourceNote("")).toBe("");
    const release: VndbRelease = {
      id: "r1", title: "海风来信 DL版", alttitle: "", released: "2024-03-29",
      platforms: ["win", "ps2"], languages: ["ja", "zh-Hans"], producers: [], minage: null,
      edition_kind: "download", edition_label: "DL 下载版", edition_source: "inferred",
      edition_confidence: 0.85, edition_evidence: "标题:DL版", patch: false, official: true, mtl_languages: ["zh-Hans"],
      rtype: "complete", extlinks: [], vndb_url: "https://vndb.org/r1",
    };
    const line = vndbReleaseLine(release);
    expect(line).toContain("DL 下载版（本地推断：标题:DL版）");
    expect(line).toContain("完整版");
    expect(line).toContain("Windows/PS2");
    expect(line).toContain("语言：日语/简体中文");
    expect(line).toContain("其中机翻：简体中文");
    expect(line).not.toContain("无补丁");  // patch=false 不是「本体无补丁」
    expect(vndbReleaseLine({ ...release, patch: true, rtype: "partial" }))
      .toContain("补丁发行（非完整本体）");
    expect(line).toContain("官方");
    expect(vndbReleaseLine({ ...release, patch: null, official: null, edition_source: "unknown", edition_label: "发行版未标注" }))
      .not.toContain("补丁");
    expect(vndbLanguageName("ko")).toBe("韩语");
    expect(vndbLanguageName("xx")).toBe("xx");
    expect(vndbPlatformName("swi")).toBe("Switch");
    expect(vndbPlatformName("win")).toBe("Windows");
    expect(vndbPlatformName("pc88")).toBe("pc88");
  });
  it("补丁标注未知不冒充人工，AI 相关明标；兼容结论不含糊", () => {
    const unknown: PatchAnnotation = {
      patch_type: "unknown", patch_type_label: "类型未标注", is_ai: false,
      editions: [], edition_labels: [], source: "unknown", confidence: 0, evidence: "",
    };
    expect(patchAnnotationLine(unknown)).toContain("类型未标注");
    expect(patchAnnotationLine(unknown)).toContain("适用发行版：未标注");
    expect(patchAnnotationLine(unknown)).toContain("置信度 0%");
    const declared: PatchAnnotation = {
      patch_type: "machine", patch_type_label: "纯机翻", is_ai: true,
      editions: ["steam"], edition_labels: ["Steam 版"], source: "declared", confidence: 0.9,
      evidence: "命中「机翻」",
    };
    const line = patchAnnotationLine(declared);
    expect(line).toContain("纯机翻（AI 相关）");
    expect(line).toContain("适用发行版：Steam 版");
    expect(line).toContain("标注来源：文案/站点声明（置信度 90%）");
    expect(patchSourceLabel("manual")).toBe("人工标注");
    expect(patchSourceLabel("inferred")).toBe("规则推断");
    expect(patchCompatHeadline({ ok: true, reasons: [], warnings: [] })).toContain("未发现冲突");
    expect(patchCompatHeadline({ ok: false, reasons: ["发行版不同"], warnings: [] })).toContain("大概率没用");
  });
});

describe("翻译工坊文案", () => {
  it("Luna 状态：未启动说引导语，启动后报连接与句数", () => {
    expect(lunaStatusLine({
      running: false, connected: false, url: "ws://127.0.0.1:2333/x",
      detail: "原文消费端未启动；POST /api/translate/luna-ws/start 启动",
    })).toContain("未启动");
    const running = lunaStatusLine({
      running: true, connected: true, url: "ws://127.0.0.1:2333/x", received: 12, reconnects: 2,
    });
    expect(running).toContain("已连接");
    expect(running).toContain("收到 12 句");
    expect(running).toContain("重连 2 次");
    expect(lunaStatusLine({ running: true, connected: false, url: "ws://x" })).toContain("未连接");
    expect(lunaHookLabel("hook_silent")).toContain("没收到原文");
    expect(lunaHookLabel("service_off")).toContain("未连上");
    expect(lunaHookLabel("waiting")).toContain("等待原文");
  });
  it("剪贴板作用域、后端名与翻译错误各给下一步", () => {
    expect(clipboardScopeLabel("cloud")).toBe("含云端后端");
    expect(clipboardScopeLabel("local")).toBe("只用本地后端");
    expect(clipboardScopeLabel("none")).toBe("无启用的后端");
    // 后端 409 的话里带 confirm=true 接口语，界面转成人话；认不出原样展示。
    expect(clipboardConfirmLine(
      "剪贴板翻译会把复制的文本发到云端后端（google_free）。确认要开启请带 confirm=true 重新请求；只用本地 Ollama 则不用确认。",
    )).toBe("剪贴板翻译会把复制的内容发到云端后端（google_free）。确认后才开启；只用本地后端（如 Ollama）不用确认。");
    expect(clipboardConfirmLine("普通错误文本")).toBe("普通错误文本");
    expect(translateErrorGuidance("no_backend_enabled")).toContain("启用");
    expect(translateErrorGuidance("backend_disabled")).toContain("没有启用");
    expect(translateErrorGuidance("empty_text")).toContain("空");
    expect(translateErrorGuidance("backend_error")).toContain("换个后端");
    expect(translateBackendName("google_free")).toContain("谷歌");
    expect(translateBackendName("something_new")).toBe("something_new");
  });
  it("术语表按行解析，认不出的行整体拒绝，不悄悄丢一半", () => {
    expect(glossaryParse("魔物=怪物\n少女＞少女")).toEqual({ 魔物: "怪物", 少女: "少女" });
    expect(glossaryParse("某行不是键值对")).toBeNull();
    expect(glossaryParse("")).toEqual({});
    expect(glossaryLines({ 原词: "译词" })).toBe("原词=译词");
  });
});

describe("连接卡文案（#99/#108/#122）", () => {
  it("连接码态说清它是什么、为什么、去哪找；桌面版与浏览器版不同", () => {
    const browser = connectionGuide("unauthorized", "browser", 0);
    expect(browser.title).toBe("需要本机连接码");
    expect(browser.detail).toContain("不是账号密码");
    expect(browser.detail).toContain("防止电脑上的其他程序");
    expect(browser.hint).toContain("GG_AGENT_TOKEN=");
    const tauri = connectionGuide("unauthorized", "tauri", 0);
    expect(tauri.detail).toContain("自动");
    expect(tauri.hint).toBeUndefined();
  });
  it("后台未起与密钥错标题分开；断线给分步自助与自动重连次数", () => {
    expect(connectionGuide("unauthorized", "browser", 0).title)
      .not.toBe(connectionGuide("unreachable", "browser", 0).title);
    const down = connectionGuide("unreachable", "tauri", 2);
    expect(down.title).toContain("后台没有启动成功");
    expect(down.detail).toContain("重启电脑");
    expect(down.detail).toContain("杀毒软件");
    expect(down.detail).toContain("第 2 次");
    const dev = connectionGuide("unreachable", "browser", 0);
    expect(dev.detail).toContain("python -m gg_agent.server");
    expect(dev.detail).not.toContain("第 0 次");
  });
  it("工作区未配置解释用途并给指引；检查中只有标题", () => {
    const nc = connectionGuide("not_configured", "browser", 0);
    expect(nc.title).toContain("文件夹");
    expect(nc.detail).toContain("存放下载和解压");
    expect(nc.hint).toContain("三步上手");
    expect(connectionGuide("checking", "browser", 0).detail).toBe("");
  });
});

describe("文件列表", () => {
  it("隔离区和暂存目录不进用户可见列表，游戏里的隐藏文件不受影响", () => {
    expect(isUserArea("extracted/.quarantine/2026-12-21/.staging-43287725.f9703164.meta")).toBe(false);
    expect(isUserArea("extracted/海风来信/data/.hidden")).toBe(true);
    expect(isUserArea("downloads/海风来信.zip")).toBe(true);
    expect(isUserArea("相对路径没有区")).toBe(true);
  });
  it("可清理目录按区下一层归并，只出现一次", () => {
    expect(topDirs([
      "extracted/海风来信/Game.exe",
      "extracted/海风来信/data.xp3",
      "extracted/.quarantine/2026-12-21/.staging-43287725.f9703164.meta",
    ])).toEqual(["extracted/海风来信"]);
  });
});

describe("剪贴板错误文案", () => {
  it("没启用后端时直接用后端的人话，不带 [code]", () => {
    expect(clipboardErrorText("clipboard_no_backend_enabled", "还没启用任何翻译后端"))
      .toBe("还没启用任何翻译后端");
    expect(clipboardErrorText("no_backend_enabled", "还没启用任何翻译后端"))
      .toBe("还没启用任何翻译后端");
  });
  it("其余错误交回 errorText 原样显示", () => {
    expect(clipboardErrorText("something_else", "x")).toBeNull();
    expect(clipboardErrorText(null, "x")).toBeNull();
  });
});

describe("Agent 内核状态（#141）", () => {
  const k = (id: string, title: string, available: boolean, install_hint = "") => ({
    id, title, command: [id], available, path: available ? `/bin/${id}` : null, install_hint,
  });
  const mixed: AgentKernels = {
    kernels: [
      k("codex", "Codex", true, "装 codex-acp"),
      k("dsh", "DeepSeek Harness", true, "装 dsh"),
      k("gemini", "Gemini CLI", false, "npm install -g @google/gemini-cli"),
    ],
    available: true,
    fallback: null,
  };
  const none: AgentKernels = {
    kernels: [k("codex", "Codex", false, "装 codex-acp"), k("dsh", "DeepSeek Harness", false, "装 dsh")],
    available: false,
    fallback: "未检测到 ACP Agent 内核",
  };
  it("连的是哪个内核：可用里选中的优先，否则第一个可用；全不可用说未接模型", () => {
    expect(availableKernels(mixed).map(x => x.id)).toEqual(["codex", "dsh"]);
    expect(kernelConnectionLabel(mixed, null)).toBe("当前连接：Codex（ACP 内核）");
    expect(kernelConnectionLabel(mixed, "dsh")).toBe("当前连接：DeepSeek Harness（ACP 内核）");
    expect(kernelConnectionLabel(mixed, "gemini")).toBe("当前连接：Codex（ACP 内核）");
    expect(kernelConnectionLabel(none, "dsh")).toBe("本地指令 · 未接模型");
    expect(kernelConnectionLabel(null)).toBe("正在检测 Agent 内核…");
  });
  it("未接模型逐内核给下一步；已装的说可用，未装的给安装命令", () => {
    const steps = kernelSetupSteps(mixed);
    expect(steps).toHaveLength(3);
    expect(steps[0].line).toContain("已安装");
    expect(steps[2].line).toContain("npm install -g");
    expect(kernelSetupSteps(none).every(s => s.line.includes("装"))).toBe(true);
    expect(kernelSetupSteps(null)).toEqual([]);
  });
});

describe("Agent 流事件显示（思考/工具调用/用量）", () => {
  it("累积思考、工具状态、用量与正文；未知更新不打断", () => {
    let s = emptyAgentStream();
    s = applyAgentUpdate(s, { sessionUpdate: "agent_thought_chunk", content: { text: "先查" } });
    s = applyAgentUpdate(s, { sessionUpdate: "agent_thought_chunk", content: { text: "游戏库" } });
    s = applyAgentUpdate(s, {
      sessionUpdate: "tool_call", toolCallId: "c1",
      title: "mcp__gg-agent__library_games", status: "in_progress",
    });
    s = applyAgentUpdate(s, { sessionUpdate: "usage_update", used: 9659, size: 1048576 });
    s = applyAgentUpdate(s, { sessionUpdate: "something_new", x: 1 });
    expect(s.thought).toBe("先查游戏库");
    expect(s.tools).toEqual([{ id: "c1", title: "mcp__gg-agent__library_games", status: "in_progress" }]);
    expect(s.usage).toEqual({ used: 9659, size: 1048576 });
    s = applyAgentUpdate(s, { sessionUpdate: "tool_call_update", toolCallId: "c1", status: "completed" });
    s = applyAgentUpdate(s, { sessionUpdate: "tool_call_update", toolCallId: "missing", status: "failed" });
    s = applyAgentUpdate(s, { sessionUpdate: "agent_message_chunk", content: { text: "正常" } });
    expect(s.tools).toEqual([{ id: "c1", title: "mcp__gg-agent__library_games", status: "completed" }]);
    expect(s.text).toBe("正常");
  });
  it("工具名去掉 mcp 前缀、状态与用量转人话", () => {
    expect(agentToolName("mcp__gg-agent__library_games")).toBe("gg-agent · library_games");
    expect(agentToolName("mcp__plain")).toBe("plain");
    expect(agentToolName("")).toBe("工具");
    expect(agentToolStatusLabel("in_progress")).toBe("进行中");
    expect(agentToolStatusLabel("completed")).toBe("已完成");
    expect(agentToolStatusLabel("failed")).toBe("失败");
    expect(agentToolStatusLabel("weird")).toBe("weird");
    expect(agentUsageLine({ used: 9659, size: 1048576 })).toBe("上下文 Token 9.7K / 1.0M");
    expect(agentUsageLine(null)).toBe("");
  });
  it("失败事件透出真实错误；兜底轮询不在 prompt 下发前提前收尾", () => {
    expect(agentTurnFailure("turn_failed", { error: "AcpError: Quota exceeded 429" }))
      .toBe("AcpError: Quota exceeded 429");
    expect(agentTurnFailure("failed", {})).toContain("失败");
    expect(agentTurnFailure("turn_done", {})).toBeNull();
    // 刚建会话 status=idle 但 prompt 尚未下发完：不能收尾
    expect(agentPollShouldFinish("idle", false)).toBe(false);
    expect(agentPollShouldFinish("running", true)).toBe(false);
    expect(agentPollShouldFinish("starting", true)).toBe(false);
    expect(agentPollShouldFinish("idle", true)).toBe(true);
    expect(agentPollShouldFinish("closed", true)).toBe(true);
  });
  it("内核交接摘要保留对话与工具动作、跳过占位文本并受预算约束", () => {
    const h = buildKernelHandoff([
      { prompt: "先下载游戏A", answer: { text: "正在核对工作区…" } },
      { prompt: "下载游戏B到E盘", answer: { text: "已开始下载游戏B，任务号T-9。", tools: [{ id: "t1", title: "mcp__gg-agent__download", status: "completed" }] } },
    ]);
    expect(h.turns).toBe(1);
    expect(h.text).toContain("用户：下载游戏B到E盘");
    expect(h.text).toContain("已开始下载游戏B");
    expect(h.text).toContain("已执行工具");
    expect(h.text).not.toContain("正在核对工作区");

    expect(buildKernelHandoff([])).toEqual({ text: "", turns: 0, chars: 0 });
    expect(buildKernelHandoff([{ prompt: "x", answer: { text: "Agent 正在工作…" } }])).toEqual({
      text: "", turns: 0, chars: 0,
    });

    const many = Array.from({ length: 20 }, (_, i) => ({
      prompt: `第${i + 1}轮` + "背景".repeat(200),
      answer: { text: "结论" + "详情".repeat(300) },
    }));
    const budgeted = buildKernelHandoff(many, 1500);
    expect(budgeted.text.length).toBeLessThanOrEqual(1500);
    expect(budgeted.text).toContain("第20轮");
    expect(budgeted.text).not.toContain("第1轮背景");
    expect(budgeted.text).toContain("已省略");
  });
  it("用时按秒/分显示，并与 Token 用量拼成一行", () => {
    expect(agentDurationLine(0)).toBe("用时 0.1 秒");
    expect(agentDurationLine(800)).toBe("用时 0.8 秒");
    expect(agentDurationLine(4230)).toBe("用时 4.2 秒");
    expect(agentDurationLine(43_000)).toBe("用时 43 秒");
    expect(agentDurationLine(125_000)).toBe("用时 2 分 5 秒");
    expect(agentDurationLine(null)).toBe("");
    expect(agentDurationLine(Number.NaN)).toBe("");
    expect(agentMetaLine(43_000, { used: 20_300, size: 1_048_576 })).toBe(
      "用时 43 秒 · 上下文 Token 20.3K / 1.0M",
    );
    expect(agentMetaLine(undefined, null)).toBe("");
    expect(agentMetaLine(2500, null)).toBe("用时 2.5 秒");
  });
});
