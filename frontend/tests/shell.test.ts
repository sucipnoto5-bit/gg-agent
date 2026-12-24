import { describe, expect, it } from "vitest";
import {
  combineJobs, historyNote, isUserArea, launchAttemptLine, launchResultLine, launchToolName,
  taskActions, taskDetail, taskDisplay, taskFilterMatches, taskFilters, taskKindLabel, topDirs,
} from "../src/shell/model";
import type { Job } from "../src/types/api";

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
  it("磁力任务（链接不落库）不给重试按钮，回下载页重贴", () => {
    const magnet = { ...example, route: "magnet", status: "failed" } as Job;
    expect(taskActions(magnet)).toEqual({ cancel: false, retry: false });
    expect(taskDetail({ ...magnet, status: "cancelled" } as Job)).toContain("对应页面");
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
    expect([taskKindLabel("extract"), taskKindLabel("volume-verify"), taskKindLabel("openlist")])
      .toEqual(["解压", "分卷校验", "网盘"]);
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
