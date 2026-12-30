import { SidecarError } from "../api";

// 启动计划失败的文案分桶（2026-12-29 端到端实测发现：目录在但没主程序
// 的 422 no_main_exe 也被归到「请确认游戏目录还在本机」，误导排查方向）。
// no_main_exe 用侧车原话（后端话术已是人话），其余维持原提示。
const SELF_EXPLAINED = new Set(["no_main_exe"]);

export function launchPlanErrorText(e: unknown, fallback: string): string {
  if (e instanceof SidecarError && SELF_EXPLAINED.has(e.code) && e.message) {
    return e.message;
  }
  return fallback;
}
