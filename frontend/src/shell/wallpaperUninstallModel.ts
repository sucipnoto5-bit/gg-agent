import type { WallpaperDeleteJob } from "../api";
<<<<<<< HEAD
import { tZh, type T } from "../i18n";
=======
>>>>>>> origin/feat/wallpaper-repo-large-files

export type { WallpaperDeleteJob } from "../api";

export type JobStatus = WallpaperDeleteJob["status"];

export function isJobActive(job: Pick<WallpaperDeleteJob, "status"> | null | undefined): boolean {
  return job?.status === "queued" || job?.status === "running";
}

/** 从任务表里挑出每张壁纸当前最相关的一条任务（进行中的优先，其次最近更新）。 */
export function latestJobByWallpaper(
  jobs: Record<string, WallpaperDeleteJob>,
): Record<string, WallpaperDeleteJob> {
  const out: Record<string, WallpaperDeleteJob> = {};
  for (const job of Object.values(jobs)) {
    const prev = out[job.wallpaper_id];
    if (!prev || (isJobActive(job) && !isJobActive(prev)) || job.updated_at >= prev.updated_at) {
      out[job.wallpaper_id] = job;
    }
  }
  return out;
}

export function progressPercent(job: Pick<WallpaperDeleteJob, "progress">): number {
  if (!Number.isFinite(job.progress)) return 0;
  return Math.min(100, Math.max(0, Math.round(job.progress)));
}

<<<<<<< HEAD
/** 卸载弹窗标题：和 model.ts 一样带可选 t（默认中文），组件里传 useT() 的版本。 */
export function jobHeadline(job: Pick<WallpaperDeleteJob, "status">, t: T = tZh): string {
  switch (job.status) {
    case "done": return t("壁纸已卸载完成");
    case "error": return t("壁纸卸载未完成");
    default: return t("正在卸载壁纸");
=======
export function jobHeadline(job: Pick<WallpaperDeleteJob, "status">): string {
  switch (job.status) {
    case "done": return "壁纸已卸载完成";
    case "error": return "壁纸卸载未完成";
    default: return "正在卸载壁纸";
>>>>>>> origin/feat/wallpaper-repo-large-files
  }
}

/** 后台轮询退避：连续网络抖动时延长间隔，不轻易放弃仍在后台运行的任务。 */
export function nextPollDelay(consecutiveErrors: number): number {
  return consecutiveErrors <= 0 ? 280 : Math.min(2000, 400 * consecutiveErrors);
}
