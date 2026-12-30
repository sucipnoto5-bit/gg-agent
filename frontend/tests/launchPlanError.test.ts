import { describe, expect, it } from "vitest";

import { SidecarError } from "../src/api";
import { launchPlanErrorText } from "../src/shell/launchPlanError";

const FALLBACK = "启动计划没有生成，请确认游戏目录还在本机后重试。";

describe("launchPlanErrorText", () => {
  it("no_main_exe 用侧车原话：目录在但没主程序，不说「目录不在本机」", () => {
    const e = new SidecarError(422, {
      code: "no_main_exe",
      message: "体检没找到能启动的主程序，先看体检报告",
    });
    expect(launchPlanErrorText(e, FALLBACK)).toBe("体检没找到能启动的主程序，先看体检报告");
  });

  it("侧车原话为空时回落原提示", () => {
    const e = new SidecarError(422, { code: "no_main_exe", message: "" });
    expect(launchPlanErrorText(e, FALLBACK)).toBe(FALLBACK);
  });

  it("其他错误码与非侧车错误维持原提示", () => {
    expect(launchPlanErrorText(new SidecarError(422, { code: "game_dir_missing", message: "x" }), FALLBACK)).toBe(FALLBACK);
    expect(launchPlanErrorText(new Error("boom"), FALLBACK)).toBe(FALLBACK);
    expect(launchPlanErrorText(undefined, FALLBACK)).toBe(FALLBACK);
  });
});
