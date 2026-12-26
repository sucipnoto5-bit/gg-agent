// 背景系统（issue #150）：内置原创背景清单、自定义文件分类、
// Wallpaper Engine 本地壁纸目录解析、导入失败详细说明。纯函数层，方便单测钉住契约。

import { tZh, type T } from "../i18n";

// name 是界面上的中文名，同时当翻译键用（显示处经 t() 取当前语言）—— i18n:ignore
export const builtinWallpapers = [
  { id: "art", name: "海边车站", src: "/dusk.svg" }, // i18n:ignore 壁纸名数据
  // 「流光渐变」重做为极光夜幕：旧版是平铺的紫蓝渐变块。
  { id: "flow", name: "极光夜幕", src: "/bg/aurora.svg" }, // i18n:ignore 壁纸名数据
  { id: "starry", name: "星湖月夜", src: "/bg/starry.svg" }, // i18n:ignore
  { id: "sakura", name: "樱雨黄昏", src: "/bg/sakura.svg" }, // i18n:ignore
  { id: "forest", name: "林间晨光", src: "/bg/forest.svg" }, // i18n:ignore
  { id: "neon", name: "霓虹夜城", src: "/bg/neon.svg" }, // i18n:ignore
  { id: "paper", name: "素纸山岚", src: "/bg/paper.svg" }, // i18n:ignore
] as const;
export type BuiltinWallpaperId = typeof builtinWallpapers[number]["id"];

export function builtinSrc(id: string): string {
  return builtinWallpapers.find(item => item.id === id)?.src ?? "/dusk.svg";
}

export type CustomKind = "image" | "animated" | "video";

// 静态图走压缩转 WebP；GIF / 动图 WebP 保留原文件逐帧播放；
// 视频用 <video> 循环。扩展名兜底：部分系统给文件报空 MIME。
const byExt: Record<string, CustomKind> = {
  png: "image", jpg: "image", jpeg: "image", avif: "image", bmp: "image",
  gif: "animated", webp: "animated",
  mp4: "video", webm: "video", mov: "video", m4v: "video",
};

export function classifyWallpaperFile(name: string, type: string): CustomKind | null {
  const ext = name.split(".").pop()?.toLowerCase() ?? "";
  if (type === "image/gif" || type === "image/webp") return "animated";
  if (type.startsWith("video/")) return "video";
  if (type.startsWith("image/")) return byExt[ext] ?? "image";
  return byExt[ext] ?? null;
}

// 外部导入壁纸存工作区 .wallpapers 目录（磁盘流式写入、按 Range 播放），
// 不再塞进浏览器 IndexedDB，因此不再有 16/32/96 MB 这类小上限；侧车端只设 16 GB 防呆上限。
export function resolveActiveWall<T extends { id?: string }>(
  prefs: { wallpaper: string; customWallpaperId?: string },
  walls: T[],
): T | null {
  if (prefs.wallpaper !== "local" || !walls.length) return null;
  return walls.find(w => w.id && w.id === prefs.customWallpaperId) ?? walls[0] ?? null;
}

/** 移除一张外部壁纸后的选中项回退：优先剩余的第一张外部壁纸，没有则回内置「海边车站」。 */
export function wallpaperAfterRemoval(
  prefs: { wallpaper: string; customWallpaperId?: string },
  wallsAfter: { id?: string }[],
): { wallpaper: string; customWallpaperId: string } {
  if (prefs.wallpaper !== "local") {
    return { wallpaper: prefs.wallpaper, customWallpaperId: prefs.customWallpaperId ?? "" };
  }
  const first = wallsAfter[0];
  return first
    ? { wallpaper: "local", customWallpaperId: first.id ?? "" }
    : { wallpaper: "art", customWallpaperId: "" };
}

// Wallpaper Engine 壁纸目录里有 project.json：type 决定形态，
// file 指向主文件。只导入用户本地已有的图片/视频类；
// scene（.pkg 场景包）、web（HTML/JS）、application（exe）
// 出于安全与体积不执行、不解包，明说并可退而用 preview 图。
export type WeProject = {
  title: string;
  type: string;
  file: string;
  preview: string;
  supported: boolean;
  reason: string;
};

export function parseWeProject(text: string, t: T = tZh): WeProject | null {
  let value: Record<string, unknown>;
  try { value = JSON.parse(text); } catch { return null; }
  if (!value || typeof value !== "object") return null;
  const type = typeof value.type === "string" ? value.type.toLowerCase() : "";
  const file = typeof value.file === "string" ? value.file : "";
  const preview = typeof value.preview === "string" ? value.preview : "";
  const title = typeof value.title === "string" && value.title ? value.title : t("Wallpaper Engine 壁纸");
  if (!type && !file) return null;
  const kind = file ? classifyWallpaperFile(file, "") : null;
  if ((type === "video" || type === "image") && kind) {
    return { title, type, file, preview, supported: true, reason: "" };
  }
  const reason = type === "scene"
    ? t("这是场景类壁纸（.pkg 场景包），GGA 不解包场景引擎；可以改用它的预览图做静态背景。")
    : type === "web"
      ? t("这是网页类壁纸（HTML/JS），出于安全 GGA 不执行壁纸脚本；可以改用它的预览图做静态背景。")
      : type === "application"
        ? t("这是程序类壁纸（exe），GGA 不运行外部程序做背景。")
        : t("没认出这个壁纸的主文件类型。");
  return { title, type, file, preview, supported: false, reason };
}

// 在用户选的目录文件列表里找主文件：先按相对路径尾段对，
// 再按文件名对。路径分隔符 Windows 是反斜杠，两边都归一。
export function findWeFile<T extends { name: string; webkitRelativePath?: string }>(
  files: T[], target: string,
): T | null {
  if (!target) return null;
  const norm = (p: string) => p.replace(/\\/g, "/").toLowerCase();
  const wanted = norm(target);
  const base = wanted.split("/").pop();
  return files.find(f => norm(f.webkitRelativePath || f.name).endsWith(`/${wanted}`))
    ?? files.find(f => f.name.toLowerCase() === base)
    ?? null;
}

// 上传中的壁纸占位：先占画廊格子（圈圈 + 进度条 + 阶段文字），上传完成后才变成可点击缩略图。
export type WallpaperUpload = {
  key: string;
  name: string;
  kind: CustomKind | null;
  stage: string;
  /** 0–99 的已上传百分比；null 表示还在读取/处理文件或总大小未知（不确定进度条） */
  percent: number | null;
  poster: string;
};

/** 已上传字节 → 百分比：完成前最多显示 99%，等侧车落盘并返回成功才由缩略图替换占位。 */
export function wallpaperUploadPercent(loaded: number, total: number): number | null {
  if (!Number.isFinite(loaded) || !Number.isFinite(total) || total <= 0) return null;
  return Math.max(0, Math.min(99, Math.floor((loaded / total) * 100)));
}

// 导入失败时的详细说明：带上出错的文件/文件夹名与具体原因（含侧车错误码），
// 直接展示在居中报错弹框里，不再在壁纸区底部堆提示文字。
type ImportErrorLike = { message?: unknown; code?: unknown };

export function wallpaperImportErrorDetail(error: unknown, label: string, t: T = tZh): string {
  const target = label ? t("「{label}」", { label }) : t("这个文件");
  const info = (error && typeof error === "object" ? error : {}) as ImportErrorLike;
  const message = typeof info.message === "string" ? info.message.trim() : "";
  const code = typeof info.code === "string" ? info.code.trim() : "";
  if (code === "disk_full") {
    return t("{target}没能保存：{reason}。请清理工作区所在磁盘（壁纸保存在工作区的 .wallpapers 目录）的剩余空间后再导入。", {
      target, reason: message || t("磁盘剩余空间不足"),
    });
  }
  if (code === "body_too_large") {
    return t("{target}没能导入：{reason}。", { target, reason: message || t("文件太大") });
  }
  if (code === "workspace_not_configured") {
    return t("{target}没能导入：{reason}。请重新打开应用，或先在设置里确认工作区。", { target, reason: message || t("侧车没配置工作区") });
  }
  if (code === "wallpaper_deleting") {
    return t("{target}正在卸载中，等卸载完成后再导入同名壁纸。", { target });
  }
  if (message) {
    return t("{target}没能导入：{message}{code}", { target, message, code: code ? t("（错误码：{code}）", { code }) : "" });
  }
  return t("{target}没能导入：文件可能已损坏、不是支持的格式，或者磁盘剩余空间不足。请换一个文件或检查磁盘后再试。", { target });
}
