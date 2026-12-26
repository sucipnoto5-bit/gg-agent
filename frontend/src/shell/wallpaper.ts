// 背景系统（issue #150）：内置原创背景清单、自定义文件分类、
// Wallpaper Engine 本地壁纸目录解析。纯函数层，方便单测钉住契约。

export const builtinWallpapers = [
  { id: "art", name: "海边车站", src: "/dusk.svg" },
  // 「流光渐变」重做为极光夜幕：旧版是平铺的紫蓝渐变块。
  { id: "flow", name: "极光夜幕", src: "/bg/aurora.svg" },
  { id: "starry", name: "星湖月夜", src: "/bg/starry.svg" },
  { id: "sakura", name: "樱雨黄昏", src: "/bg/sakura.svg" },
  { id: "forest", name: "林间晨光", src: "/bg/forest.svg" },
  { id: "neon", name: "霓虹夜城", src: "/bg/neon.svg" },
  { id: "paper", name: "素纸山岚", src: "/bg/paper.svg" },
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

export function parseWeProject(text: string): WeProject | null {
  let value: Record<string, unknown>;
  try { value = JSON.parse(text); } catch { return null; }
  if (!value || typeof value !== "object") return null;
  const type = typeof value.type === "string" ? value.type.toLowerCase() : "";
  const file = typeof value.file === "string" ? value.file : "";
  const preview = typeof value.preview === "string" ? value.preview : "";
  const title = typeof value.title === "string" && value.title ? value.title : "Wallpaper Engine 壁纸";
  if (!type && !file) return null;
  const kind = file ? classifyWallpaperFile(file, "") : null;
  if ((type === "video" || type === "image") && kind) {
    return { title, type, file, preview, supported: true, reason: "" };
  }
  const reason = type === "scene"
    ? "这是场景类壁纸（.pkg 场景包），GGA 不解包场景引擎；可以改用它的预览图做静态背景。"
    : type === "web"
      ? "这是网页类壁纸（HTML/JS），出于安全 GGA 不执行壁纸脚本；可以改用它的预览图做静态背景。"
      : type === "application"
        ? "这是程序类壁纸（exe），GGA 不运行外部程序做背景。"
        : "没认出这个壁纸的主文件类型。";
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

// 导入后的尺寸建议：桌面舞台基线 1920 宽；小图能用但会被放大发糊，
// 竖版会被裁。只提示不阻拦，人话一句。
export function wallSizeAdvice(kind: CustomKind, width: number, height: number): string {
  if (!width || !height) return "";
  const longSide = Math.max(width, height);
  const parts: string[] = [];
  if (kind === "video") {
    parts.push(longSide >= 1920
      ? "分辨率合适"
      : longSide >= 1280 ? "分辨率偏低，铺满时会略糊" : "分辨率偏低，建议 1920×1080 或更高");
    parts.push("建议 10–30 秒可循环短片、30fps");
  } else {
    parts.push(longSide >= 1920
      ? "分辨率合适"
      : longSide >= 1280 ? "分辨率偏低，铺满时略糊" : "分辨率偏低，建议 1920×1080 或更高");
    if (kind === "animated") parts.push("动图建议 1280×720 左右，更省电更顺");
  }
  if (height > width) parts.push("竖版图会被裁切两侧");
  return parts.join("；") + "。";
}
