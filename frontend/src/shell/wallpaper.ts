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
/** 外部壁纸种类：媒体三类 + 网页类（Wallpaper Engine type=web，整站沙箱 iframe 运行）。 */
export type WallpaperKind = CustomKind | "web";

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
// file 指向主文件。video/image 直接导入主文件；web（HTML/JS 网页壁纸）
// 把整个壁纸目录导入工作区站点仓库，再用独立源沙箱 iframe 运行 index.html；
// scene（.pkg 专有场景包）、application（exe）不执行/不解包，改用 preview 图。
// mode：media=主文件直读，web=网页站点整站导入，preview=只能用预览图。
export type WeProjectMode = "media" | "web" | "preview";
export type WeProject = {
  title: string;
  type: string;
  file: string;
  preview: string;
  supported: boolean;
  mode: WeProjectMode;
  reason: string;
};

export function parseWeProject(text: string, t: T = tZh): WeProject | null {
  let value: Record<string, unknown>;
  try { value = JSON.parse(text); } catch { return null; }
  if (!value || typeof value !== "object") return null;
  const type = typeof value.type === "string" ? value.type.toLowerCase() : "";
  const file = typeof value.file === "string" ? value.file.replace(/\\/g, "/") : "";
  const preview = typeof value.preview === "string" ? value.preview : "";
  const title = typeof value.title === "string" && value.title ? value.title : t("Wallpaper Engine 壁纸");
  if (!type && !file) return null;
  if (type === "web") {
    const entry = file || "index.html";
    if (!isSiteAssetPath(entry) || !/\.html?$/i.test(entry)) {
      return {
        title, type, file, preview, supported: false, mode: "preview",
        reason: t("这是网页类壁纸，但 project.json 里的入口不是合法的 .html 文件，只能改用它的预览图做静态背景。"),
      };
    }
    return { title, type, file: entry, preview, supported: true, mode: "web", reason: "" };
  }
  const kind = file ? classifyWallpaperFile(file, "") : null;
  if ((type === "video" || type === "image") && kind) {
    return { title, type, file, preview, supported: true, mode: "media", reason: "" };
  }
  const reason = type === "scene"
    ? t("这是场景类壁纸（.pkg 专有场景包），GGA 不解包场景引擎；可以改用它的预览图做静态背景。")
    : type === "application"
      ? t("这是程序类壁纸（exe），GGA 不运行外部程序做背景。")
      : t("没认出这个壁纸的主文件类型。");
  return { title, type, file, preview, supported: false, mode: "preview", reason };
}

// ── 网页类壁纸站点资源（与后端 wallpaper_store 的白名单/路径校验保持一致）──
export const MAX_SITE_TOTAL_BYTES = 16 * 1024**3;
const SITE_ASSET_EXTS = new Set([
  "html", "htm", "js", "mjs", "css", "json", "map", "txt", "xml", "svg",
  "png", "jpg", "jpeg", "webp", "avif", "gif", "bmp", "ico",
  "mp4", "webm", "mov", "m4v", "ogv",
  "mp3", "ogg", "oga", "wav", "m4a", "flac", "aac", "opus",
  "woff", "woff2", "ttf", "otf", "eot",
  "glsl", "vert", "frag", "vs", "fs", "fnt", "plist", "wasm",
]);
const SITE_SEG_RE = /^[\p{L}\p{N} ._\-()[\]()+@,~&#!$'%=]+$/u;

/** 校验并返回站点内相对路径（合法且是白名单静态资源）；否则 null。 */
export function isSiteAssetPath(rel: string): boolean {
  const p = isSafeSiteRel(rel);
  if (!p) return false;
  const base = p.split("/").pop() ?? "";
  const dot = base.lastIndexOf(".");
  const ext = dot > 0 ? base.slice(dot + 1).toLowerCase() : "";
  return SITE_ASSET_EXTS.has(ext);
}

function isSafeSiteRel(rel: string): string | null {
  if (typeof rel !== "string" || !rel || rel.length > 400) return null;
  if (rel.startsWith("/") || /^[a-zA-Z]:/.test(rel)) return null;
  const segs = rel.split("/");
  if (segs.length > 12) return null;
  for (const seg of segs) {
    if (!seg || seg.length > 128 || seg.startsWith(".") || seg.endsWith(".") || seg.endsWith(" ")) return null;
    for (const ch of seg) {
      const code = ch.codePointAt(0) ?? 0;
      if (code < 0x20 || code === 0x7f) return null;
    }
    if (!SITE_SEG_RE.test(seg)) return null;
  }
  return rel;
}

/** 从目录选择器给的文件列表取相对路径：去掉第一段（所选根文件夹名），统一 /。 */
export function siteRelFromPicker(webkitRelativePath: string | undefined, name: string): string | null {
  const raw = (webkitRelativePath || "").replace(/\\/g, "/");
  if (raw) {
    const parts = raw.split("/").filter(Boolean);
    if (parts.length < 2) return null;
    return parts.slice(1).join("/");
  }
  return name || null;
}

export type SiteAsset<T> = { rel: string; file: T };

/** 收集要上传到站点仓库的文件：跳过隐藏目录（.idea 等）、白名单外类型（.exe/.test 等）与 0 字节空文件。 */
export function collectSiteAssets<T extends { name: string; size: number; webkitRelativePath?: string }>(
  files: T[], entry: string,
): { included: SiteAsset<T>[]; skipped: number; totalBytes: number; entryRel: string | null } {
  const wanted = entry.replace(/\\/g, "/").replace(/^\.?\//, "").toLowerCase();
  const included: SiteAsset<T>[] = [];
  const seen = new Set<string>();
  let skipped = 0;
  let totalBytes = 0;
  let entryRel: string | null = null;
  for (const file of files) {
    const rel = siteRelFromPicker(file.webkitRelativePath, file.name);
    if (!rel || !isSiteAssetPath(rel)) { skipped++; continue; }
    const key = rel.toLowerCase();
    if (seen.has(key) || file.size <= 0) { skipped++; continue; }
    seen.add(key);
    included.push({ rel, file });
    totalBytes += file.size;
    if (key === wanted) entryRel = rel;
  }
  included.sort((a, b) => a.rel.localeCompare(b.rel));
  return { included, skipped, totalBytes, entryRel };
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

<<<<<<< HEAD
export function wallpaperImportErrorDetail(error: unknown, label: string, t: T = tZh): string {
  const target = label ? t("「{label}」", { label }) : t("这个文件");
=======
export function wallpaperImportErrorDetail(error: unknown, label: string): string {
  const target = label ? `「${label}」` : "这个文件";
>>>>>>> origin/feat/wallpaper-repo-large-files
  const info = (error && typeof error === "object" ? error : {}) as ImportErrorLike;
  const message = typeof info.message === "string" ? info.message.trim() : "";
  const code = typeof info.code === "string" ? info.code.trim() : "";
  if (code === "disk_full") {
<<<<<<< HEAD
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
=======
    return `${target}没能保存：${message || "磁盘剩余空间不足"}。请清理工作区所在磁盘（壁纸保存在工作区的 .wallpapers 目录）的剩余空间后再导入。`;
  }
  if (code === "body_too_large") {
    return `${target}没能导入：${message || "文件太大"}。`;
  }
  if (code === "workspace_not_configured") {
    return `${target}没能导入：${message || "侧车没配置工作区"}。请重新打开应用，或先在设置里确认工作区。`;
  }
  if (code === "wallpaper_deleting") {
    return `${target}正在卸载中，等卸载完成后再导入同名壁纸。`;
  }
  if (message) {
    return `${target}没能导入：${message}${code ? `（错误码：${code}）` : ""}`;
  }
  return `${target}没能导入：文件可能已损坏、不是支持的格式，或者磁盘剩余空间不足。请换一个文件或检查磁盘后再试。`;
>>>>>>> origin/feat/wallpaper-repo-large-files
}
