import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../src/api";
import { defaults, pages, readPreferences, visiblePages } from "../src/shell/model";
import {
  blockedPlan, inspectPackage, intentOf, isPackage, matchNames, prelaunchOnce, submitPlan, titleOf, workflowError,
} from "../src/shell/workflow";
import type { ExtractPlan, Job, PrelaunchReport } from "../src/types/api";

const file = { path: "downloads/海风来信.zip", name: "海风来信.zip", size: 100, mtime: 1 };
const plan: ExtractPlan = {
  archive: file.path, dest: "extracted/海风来信", dest_exists: false, volumes: null,
  password_supplied: false, format: "zip", backend: "zip-stdlib", total_bytes: 42,
  entries: [{ name: "Game.exe", size: 42, is_dir: false, is_link: false, encrypted: false }],
  encrypted: false, needs_password: false, password_rejected: false, degraded: null, safety_error: null,
};

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("Agent 工作区", () => {
  it("首次打开 Agent，旧偏好里的已删除存档页被清理，固定入口不丢", () => {
    expect(defaults.home).toBe("Agent");
    expect(pages).not.toContain("存档");
    vi.stubGlobal("localStorage", { getItem: () => JSON.stringify({
      home: "存档", order: ["存档", "未知", "存档"], hidden: ["Agent", "存档", "翻译工坊", "设置"],
    }) });
    const prefs = readPreferences();
    expect(prefs.home).toBe("Agent");
    expect(prefs.order).toHaveLength(pages.length);
    expect(prefs.hidden).toEqual(["翻译工坊"]);
    expect(visiblePages(prefs)).toEqual(["Agent", "游戏库", "获取游戏", "解压", "存储与清理", "设置"]);
  });
  it("本地指令区分查库、体检、入库和分享，不执行删除或否定指令", () => {
    expect(intentOf("把海风来信装进游戏库")).toBe("install");
    expect(intentOf("海风来信打不开")).toBe("check");
    expect(intentOf("查看游戏库")).toBe("library");
    expect(intentOf("帮我安装 https://example.org/demo.zip")).toBe("link");
    for (const text of ["不要安装", "卸载游戏库", "删除压缩包", "清理任务"]) expect(intentOf(text)).toBe("unsupported");
  });
  it("避免误选隐藏目录、已解压文件、后续分卷和未落地文件", () => {
    for (const path of [null, "extracted/Game.zip", "downloads/.quarantine/Game.zip", "downloads/a/.staging/Game.zip"]) {
      expect(isPackage({ ...file, path })).toBe(false);
    }
    for (const name of ["Game.exe", "file.zip.part", "game.part02.rar", "data.7z.002"]) {
      expect(isPackage({ ...file, name, path: `downloads/${name}` })).toBe(false);
    }
    for (const name of ["游戏.part01.rar", "游戏.7z.001", "游戏.tar.gz"]) {
      const first = { ...file, name, path: `downloads/${name}` };
      expect(isPackage(first)).toBe(true);
      expect(titleOf(first)).toBe("游戏");
    }
  });
  it("重名时保留全部候选，不擅自挑第一项", () => {
    expect(matchNames("安装海风来信", [file, { ...file, path: "downloads/old/海风来信.zip" }], titleOf)).toHaveLength(2);
  });
  it("缺卷、加密、空间不足、已有内容和不安全计划一律停下", () => {
    expect(blockedPlan(plan)).toBeNull();
    for (const patch of [
      { volumes: { base: "one", missing: [2], present: [1] } }, { needs_password: true }, { encrypted: true },
      { password_rejected: true }, { diagnosis: { code: "disk_full" } }, { dest_exists: true },
      { safety_error: "unsafe" }, { degraded: "unsupported" }, { entries: [] }, { backend: null },
    ]) expect(blockedPlan({ ...plan, ...patch })).toBeTruthy();
    expect(workflowError(new Error("private text"))).not.toContain("private text");
  });
  it("加密 ZIP 缺后端时优先展示安装提示", () => {
    const degraded = "请安装官方 7-Zip，稍后重新计划。";
    const missing = { ...plan, encrypted: true, backend: null, diagnosis: { code: "backend_missing" }, degraded };
    expect(blockedPlan(missing)).toBe(degraded);
    expect(blockedPlan({ ...missing, safety_error: "blocked" })).toContain("安全检查");
  });
  it("预检不创建任务，确认时文件或计划变化则拒绝提交", async () => {
    const inspect = vi.spyOn(api, "extractPlan").mockResolvedValue(plan);
    vi.spyOn(api, "games").mockResolvedValue({ games: [] });
    const files = vi.spyOn(api, "files").mockResolvedValue({ files: [{ ...file, mtime: 2 }] });
    const submit = vi.spyOn(api, "extractJob").mockRejectedValue(new Error("意外提交"));
    const review = await inspectPackage(file);
    expect(submit).not.toHaveBeenCalled();
    await expect(submitPlan(review)).rejects.toThrow("已变化");
    files.mockResolvedValue({ files: [file] });
    inspect.mockResolvedValue({ ...plan, total_bytes: 999 });
    await expect(submitPlan(review)).rejects.toThrow("已变化");
    expect(submit).not.toHaveBeenCalled();
  });
  it("同一份入库回执只体检一次，新的入库回执不复用旧结果", async () => {
    const check = vi.spyOn(api, "prelaunch").mockResolvedValue({ read_only: true } as PrelaunchReport);
    const receipt = { id: "one" } as Job;
    const first = prelaunchOnce(receipt, "games/示例");
    expect(prelaunchOnce(receipt, "games/示例")).toBe(first);
    await first;
    await prelaunchOnce(receipt, "games/示例");
    expect(check).toHaveBeenCalledTimes(1);
    await prelaunchOnce({ ...receipt, id: "two" }, "games/示例");
    expect(check).toHaveBeenCalledTimes(2);
  });
});
