import { describe, expect, it } from "vitest";
import { combineJobs, isUserArea, taskDetail, taskDisplay, topDirs } from "../src/shell/model";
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
