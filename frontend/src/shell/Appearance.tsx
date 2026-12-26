import { useEffect, useId, useRef, useState, type CSSProperties, type Dispatch, type SetStateAction } from "react";
import { ArrowDown, ArrowUp, CircleAlert, FolderOpen, ImagePlus, LoaderCircle, Trash2 } from "lucide-react";
import { Flag } from "../i18n/Flag";
import { LOCALES, useI18n, useT } from "../i18n";
import {
  abortWallpaperSite, beginWallpaperSite, commitWallpaperSite, listWallpapers,
  saveWallpaperPoster, uploadWallpaperFile, uploadWallpaperSiteFile,
  wallpaperMediaUrl, wallpaperSiteUrl, type WallpaperItem,
} from "../api";
import { isJobActive, progressPercent, type WallpaperDeleteJob } from "./wallpaperUninstallModel";
import {
  fixedPages, normalizeWallZenDelayMs, pages, parseWallZenDelayInput, type Page, type Preferences,
} from "./model";
import {
  builtinSrc, builtinWallpapers, classifyWallpaperFile,
  collectSiteAssets, findWeFile, MAX_SITE_TOTAL_BYTES, parseWeProject, resolveActiveWall,
  wallpaperImportErrorDetail, wallpaperUploadPercent,
  type CustomKind, type WallpaperKind, type WallpaperUpload, type WeProject,
} from "./wallpaper";

// 自定义背景：存到工作区 .wallpapers 磁盘目录（侧车流式写入 + Range 播放），
// 支持 >1GB 大视频；IndexedDB 里的旧版壁纸会在首次加载时自动迁移到磁盘仓库。
export type CustomWallpaper = {
  id?: string;       // 磁盘仓库中的壁纸 id
  kind: WallpaperKind;
  url: string;       // 侧车媒体 URL 或 object URL / 旧版 data URL
  siteUrl?: string;  // 网页类壁纸（kind=web）：独立源沙箱 iframe 的入口地址（含能力密钥）
  poster: string;    // 动图/视频的静态首帧（网页类用 preview 图），省电/减动效时显示
  name: string;
  size?: number;
};
const legacyKey = "gga.wallpaper.v1";

function idb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("gga-wallpaper", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("wall");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}
async function idbSet(value: unknown) {
  const db = await idb();
  return new Promise<void>((resolve, reject) => {
    const tx = db.transaction("wall", "readwrite");
    if (value === null) tx.objectStore("wall").delete("custom");
    else tx.objectStore("wall").put(value, "custom");
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}
async function idbGet(): Promise<{ blob: Blob; kind: CustomKind; poster: string; name: string } | null> {
  const db = await idb();
  return new Promise((resolve, reject) => {
    const req = db.transaction("wall").objectStore("wall").get("custom");
    req.onsuccess = () => resolve(req.result ?? null);
    req.onerror = () => reject(req.error);
  });
}

function withTimeout<T>(work: Promise<T>, ms: number, fallback: T): Promise<T> {
  return new Promise(resolve => {
    const timer = setTimeout(() => resolve(fallback), ms);
    work.then(v => { clearTimeout(timer); resolve(v); }, () => { clearTimeout(timer); resolve(fallback); });
  });
}

function toCustomWallpaper(item: WallpaperItem): CustomWallpaper {
  return {
    id: item.id, kind: item.kind, url: wallpaperMediaUrl(item.id),
    siteUrl: item.kind === "web" ? wallpaperSiteUrl(item) : undefined,
    poster: item.poster, name: item.name, size: item.size,
  };
}

async function shrinkImage(file: Blob): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, 1920 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error();
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return await new Promise<Blob>((resolve, reject) =>
      canvas.toBlob(b => b ? resolve(b) : reject(new Error()), "image/webp", 0.85));
  } finally { bitmap.close(); }
}

// 动图/视频抽一帧做静态海报：省电模式、关闭动态效果、系统减动效时
// 显示海报而不是继续逐帧解码。抽不到就返回空，界面退回内置背景。
async function capturePoster(file: File, kind: CustomKind): Promise<string> {
  try {
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    if (!ctx) return "";
    if (kind === "video") {
      const url = URL.createObjectURL(file);
      try {
        const video = document.createElement("video");
        video.muted = true; video.playsInline = true; video.src = url;
        await new Promise<void>((resolve, reject) => {
          video.onloadeddata = () => resolve();
          video.onerror = () => reject(new Error());
        });
        video.currentTime = Math.min(0.5, (video.duration || 1) / 2);
        await new Promise<void>(resolve => { video.onseeked = () => resolve(); });
        const scale = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight, 1));
        canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
        canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      } finally { URL.revokeObjectURL(url); }
    } else {
      const bitmap = await createImageBitmap(file);
      try {
        const scale = Math.min(1, 1280 / Math.max(bitmap.width, bitmap.height));
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      } finally { bitmap.close(); }
    }
    return canvas.toDataURL("image/webp", 0.8);
  } catch { return ""; }
}

// 读导入媒体的原始尺寸，用于按建议尺寸给一句提示（不拦导入）。
async function mediaSize(file: Blob, kind: CustomKind): Promise<{ width: number; height: number }> {
  return withTimeout(_mediaSizeInner(file, kind), 6000, { width: 0, height: 0 });
}
async function _mediaSizeInner(file: Blob, kind: CustomKind): Promise<{ width: number; height: number }> {
  try {
    if (kind === "video") {
      const url = URL.createObjectURL(file);
      try {
        const video = document.createElement("video");
        video.muted = true; video.playsInline = true; video.src = url;
        await new Promise<void>((resolve, reject) => {
          video.onloadeddata = () => resolve();
          video.onerror = () => reject(new Error());
        });
        return { width: video.videoWidth, height: video.videoHeight };
      } finally { URL.revokeObjectURL(url); }
    }
    const bitmap = await createImageBitmap(file);
    try { return { width: bitmap.width, height: bitmap.height }; } finally { bitmap.close(); }
  } catch { return { width: 0, height: 0 }; }
}

const migrateFlagKey = "gga.wallpaper.diskMigrated.v1";

// 壁纸仓库列表 + 导入上传占位（占位跨页面保存在 AppShell 层）

export function useWallpapers() {
  const [walls, setWalls] = useState<CustomWallpaper[]>([]);
  // 上传占位放在 AppShell 层：切去别的页面再回来，正在传的大文件占位仍在画廊原位
  const [uploads, setUploads] = useState<WallpaperUpload[]>([]);
  useEffect(() => {
    let alive = true;
    (async () => {
      const migrateNeeded = (() => {
        try { return localStorage.getItem(migrateFlagKey) !== "1"; } catch { return false; }
      })();
      if (migrateNeeded) {
        try {
          const saved = await idbGet().catch(() => null);
          if (saved?.blob) {
            try {
              const { item } = await uploadWallpaperFile(saved.blob, saved.name, saved.kind);
              if (saved.poster) await saveWallpaperPoster(item.id, saved.poster).catch(() => {});
              await idbSet(null).catch(() => {});
            } catch {
              // 侧车暂时不可达：先用内存中的旧图顶着，下次启动再迁移，不打断显示
              if (alive) {
                setWalls([{
                  id: "legacy-idb", kind: saved.kind, url: URL.createObjectURL(saved.blob),
                  poster: saved.poster, name: saved.name,
                }]);
              }
              return;
            }
          }
          try {
            const cached = localStorage.getItem(legacyKey);
            if (cached?.startsWith("data:image/")) {
              const blob = await (await fetch(cached)).blob();
              // 旧版迁移的默认文件名，作为数据存进仓库，不随界面语言变
              await uploadWallpaperFile(blob, "我的壁纸.png", "image"); // i18n:ignore 数据文件名
            }
            localStorage.removeItem(legacyKey);
          } catch { /* 旧 localStorage 图迁移失败就丢弃标记，不影响磁盘壁纸 */ }
          try { localStorage.setItem(migrateFlagKey, "1"); } catch { /* 忽略 */ }
        } catch { /* 迁移失败不阻塞正常列表加载 */ }
      }
      try {
        const data = await listWallpapers();
        if (alive) setWalls(data.items.map(toCustomWallpaper));
      } catch { /* 侧车暂不可达时保持空列表 */ }
    })();
    return () => { alive = false; };
  }, []);
  return [walls, setWalls, uploads, setUploads] as const;
}

function AmbientVideo({ src }: { src: string }) {
  const ref = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // src 完全交给 effect 管理：StrictMode 二次挂载会重设，真实卸载时清理释放句柄
    el.src = src;
    return () => {
      // 卸载壁纸或切走背景时立即断开视频网络连接并释放解码器句柄（Windows 防 WinError 32）
      if (!el) return;
      try {
        el.pause();
        el.removeAttribute("src");
        el.load();
      } catch { /* 元素已分离时忽略 */ }
    };
  }, [src]);
  return <video ref={ref} className="wallpaper-media" autoPlay muted loop playsInline />;
}

export function AmbientBackground({ tone, prefs, wall }: {
  tone: string | null; prefs: Preferences; wall: CustomWallpaper | null;
}) {
  const animated = prefs.motion && !prefs.power && !prefs.privacy;
  const showCustom = prefs.wallpaper === "local" && wall && !prefs.privacy;
  return <div className="ambient" aria-hidden="true">
    {showCustom && wall.kind === "web" && animated && wall.siteUrl
      // 网页类壁纸：独立源 + 沙箱 iframe 运行壁纸自己的 HTML/JS/Canvas。
      // 与主应用不同源（侧车 8765 直连），脚本读不到父页/token；无 allow-top-navigation/popups。
      ? <iframe key={wall.siteUrl} className="wallpaper-media wallpaper-site"
          src={wall.siteUrl} title="" tabIndex={-1}
          sandbox="allow-scripts allow-same-origin" allow="autoplay"
          referrerPolicy="no-referrer" />
      : showCustom && wall.kind === "video" && animated
        ? <AmbientVideo src={wall.url} />
        : showCustom && wall.kind !== "image" && wall.kind !== "web" && animated
          ? <img className="wallpaper-media" src={wall.url} alt="" />
          : showCustom && wall.poster && wall.kind !== "image"
            ? <img className="wallpaper-media" src={wall.poster} alt="" />
            : <div className="wallpaper" />}
    <div className="wall-dim" />
    <div className="glow" style={{ backgroundColor: tone ? `rgb(${tone})` : "rgb(var(--accent))" }} />
  </div>;
}

export function wallStyle(p: Preferences, wall: CustomWallpaper | null): CSSProperties {
  // 全窗口共用 AmbientBackground 一层壁纸：静态图/内置背景用 --art，本地视频/动图
  // 由 ambient 媒体元素播放。卡片（agent-start / horizon）不再各自画一份 var(--art)，
  // 而是透出全局壁纸 + 文字 scrim 渐变，因此视频/动图在卡片内也可见、位置亮度完全一致。
  // local 壁纸尚未从 IndexedDB 读出时不回退到 dusk.svg，避免先闪一张内置图再跳变。
  const still = p.wallpaper === "local" && wall && wall.kind === "image" ? wall.url : "";
  const art = p.privacy || (p.wallpaper === "local" && !still)
    ? "none"
    : `url(${still || builtinSrc(p.wallpaper)})`;
  return {
    "--art": art,
    "--bg-dim": p.dim / 100,
    "--bg-blur": `${p.power ? 0 : p.blur}px`,
    "--bg-opacity": p.bgOpacity / 100,
    "--bg-saturation": p.bgSaturation / 100,
    "--bg-fit": p.bgFit,
    // 柔焦外扩（1.08）只为遮住 cover 铺满 + 模糊时边缘透出的虚化毛边；
    // 完整显示 contain 再放大就是把画面四周裁掉 4%，所以 contain / 0 模糊 / 省电一律不缩放。
    "--bg-scale": p.blur > 0 && !p.power && p.bgFit !== "contain" ? "1.08" : "1",
    "--bg-position": p.bgPosition === "center" ? "50% center" : `50% ${p.bgPosition}`,
  } as CSSProperties;
}

// 导入出错时直接弹居中报错框（弹性缩放出现）：写明哪个文件/文件夹失败、具体原因与错误码，
// 不再在壁纸区底部堆一行文字。Esc、点遮罩或「知道了」关闭，焦点退回触发处。
export function WallpaperImportErrorDialog({ detail, onClose }: { detail: string; onClose: () => void }) {
  const t = useT();
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const previous = document.activeElement;
    if (!dialog.open) dialog.showModal();
    return () => {
      if (dialog.open) dialog.close();
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);
  return <dialog ref={ref} className="wall-import-error" role="alertdialog"
    aria-labelledby={`${id}-title`} aria-describedby={`${id}-detail`}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="wall-import-error-head">
      <span className="wall-import-error-icon" aria-hidden="true"><CircleAlert size={22} /></span>
      <h2 id={`${id}-title`}>{t("导入壁纸失败")}</h2>
    </div>
    <p id={`${id}-detail`} className="wall-import-error-detail">{detail}</p>
    <div className="wall-import-error-actions">
      <button className="primary" autoFocus onClick={onClose}>{t("知道了")}</button>
    </div>
  </dialog>;
}

// 导入占位格：选中文件/文件夹的瞬间就占住画廊里的位置（不渲染成按钮，未完成前不可点击），
// 中间转圈 + 阶段文字 + 进度条；上传完成/失败后移除占位，换成真正的缩略图或弹报错框。
export function WallpaperUploadTile({ upload }: { upload: WallpaperUpload }) {
  const t = useT();
  const percent = upload.percent;
  const statusText = percent === null ? upload.stage : t("{stage} {percent}%", { stage: upload.stage, percent });
  return <div className="wall-thumb wall-thumb-uploading" role="group"
    aria-label={t("正在导入「{name}」：{status}", { name: upload.name, status: statusText })} aria-busy="true"
    title={t("正在导入「{name}」：{status}", { name: upload.name, status: statusText })}>
    <div className="wall-thumb-upload-media">
      {upload.poster && <img src={upload.poster} alt="" />}
      <span className="wall-thumb-upload-spin" aria-hidden="true">
        <LoaderCircle className="wall-spin" size={22} />
      </span>
    </div>
    <span className="wall-thumb-upload-name">{upload.name}</span>
    <div className="wall-thumb-upload-status">
      <i className={`wall-progress-track mini${percent === null ? " is-indeterminate" : ""}`}
        role="progressbar" aria-label={t("{name} 导入进度", { name: upload.name })}
        aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={percent ?? undefined} aria-valuetext={statusText}>
        <i className="wall-progress-fill" style={percent === null ? undefined : { width: `${percent}%` }} />
      </i>
      <b>{statusText}</b>
    </div>
  </div>;
}

export function Appearance({ prefs, change, walls, setWalls, uploads, setUploads, removals, onRemoveWallpaper, onOpenJobForWall }: {
  prefs: Preferences; change: (patch: Partial<Preferences>) => void;
  walls: CustomWallpaper[]; setWalls: Dispatch<SetStateAction<CustomWallpaper[]>>;
  uploads: WallpaperUpload[]; setUploads: Dispatch<SetStateAction<WallpaperUpload[]>>;
  removals: Record<string, WallpaperDeleteJob>;
  onRemoveWallpaper: (target: CustomWallpaper) => void;
  onOpenJobForWall: (wid: string) => void;
}) {
  const t = useT();
  const { locale, setLocale } = useI18n();
  const [importError, setImportError] = useState<{ detail: string; seq: number } | null>(null);
  const errorSeq = useRef(0);
  const uploadSeq = useRef(0);
  const dirRef = useRef<HTMLInputElement>(null);
  useEffect(() => { dirRef.current?.setAttribute("webkitdirectory", ""); }, []);
  const selectedCustom = resolveActiveWall(prefs, walls);
  const selectedJob = selectedCustom?.id ? removals[selectedCustom.id] : undefined;
  const removingSelected = isJobActive(selectedJob);

  function showImportError(error: unknown, label: string) {
    errorSeq.current += 1;
    setImportError({ detail: wallpaperImportErrorDetail(error, label, t), seq: errorSeq.current });
  }

  function beginUpload(name: string, kind: CustomKind | null): string {
    uploadSeq.current += 1;
    const key = `upload-${Date.now()}-${uploadSeq.current}`;
    const stage = kind === "video" ? t("正在读取视频信息…")
      : kind === "animated" ? t("正在读取动图信息…")
        : kind === "image" ? t("正在处理图片…") : t("正在准备导入…");
    setUploads(prev => [...prev, { key, name, kind, stage, percent: null, poster: "" }]);
    return key;
  }
  function patchUpload(key: string, patch: Partial<WallpaperUpload>) {
    setUploads(prev => prev.map(u => u.key === key ? { ...u, ...patch } : u));
  }
  function endUpload(key: string) {
    setUploads(prev => prev.filter(u => u.key !== key));
  }

  async function applyFile(file: File, label: string, uploadKey: string): Promise<void> {
    const kind = classifyWallpaperFile(file.name, file.type);
    if (!kind) throw new Error(t("不支持这个文件类型。支持 PNG、JPEG、WebP、AVIF、GIF 动图和 MP4/WebM 视频。"));
    patchUpload(uploadKey, { kind, stage: kind === "video" ? t("正在读取视频信息…") : kind === "animated" ? t("正在读取动图信息…") : t("正在处理图片…") });
    const size = await mediaSize(file, kind);
    // 静态图缩到 1920px WebP 省空间；动图/视频直接把磁盘原文件流式复制进工作区壁纸目录，不写 IndexedDB。
    let blob: Blob = file;
    let previewUrl = "";
    if (kind === "image") {
      try { blob = await shrinkImage(file); } catch { blob = file; }
      // 先用本地压缩结果当占位缩略图，上传完成后换成磁盘 URL
      previewUrl = URL.createObjectURL(blob);
      patchUpload(uploadKey, { poster: previewUrl, stage: t("正在准备上传…") });
    } else {
      patchUpload(uploadKey, { stage: t("正在生成预览帧…") });
    }
    const poster = kind === "image" ? "" : await withTimeout(capturePoster(file, kind), 8000, "");
    if (poster) patchUpload(uploadKey, { poster });
    patchUpload(uploadKey, { stage: t("正在上传"), percent: 0 });
    let lastPct = -1;
    let item: WallpaperItem;
    try {
      ({ item } = await uploadWallpaperFile(blob, label, kind, size.width, size.height, (loaded, total) => {
        const pct = wallpaperUploadPercent(loaded, total);
        if (pct === lastPct) return;
        lastPct = pct ?? -1;
        patchUpload(uploadKey, { stage: t("正在上传"), percent: pct });
      }));
    } catch (e) {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      throw e;
    }
    if (poster) {
      patchUpload(uploadKey, { stage: t("正在保存缩略图…"), percent: null });
      await saveWallpaperPoster(item.id, poster).catch(() => {});
    }
    const nextWall = toCustomWallpaper({ ...item, poster: poster || item.poster });
    // 用函数式更新：大文件上传期间用户可能删过壁纸或并行导入另一张，不能用旧闭包覆盖 walls
    setWalls(prev => [...prev, nextWall]);
    try { localStorage.setItem(migrateFlagKey, "1"); } catch { /* 忽略 */ }
    change({ wallpaper: "local", customWallpaperId: item.id });
    if (previewUrl) setTimeout(() => URL.revokeObjectURL(previewUrl), 1500);
  }

  async function choose(file: File) {
    const key = beginUpload(file.name, classifyWallpaperFile(file.name, file.type));
    try {
      await applyFile(file, file.name, key);
      // 成功静默：画廊选中态即反馈，底部的文字已去掉
      setImportError(null);
    } catch (e) {
      showImportError(e, file.name);
    } finally {
      endUpload(key);
    }
  }
  // 网页类 Wallpaper Engine 壁纸（type=web）：把整个壁纸目录按白名单流式上传到站点仓库，
  // 完成后由独立源沙箱 iframe 运行它自己的 index.html（Canvas/WebGL/音频/视频）。
  async function importWeSite(files: File[], project: WeProject, uploadKey: string) {
    const entry = project.file || "index.html";
    const picked = collectSiteAssets(files, entry);
    if (!picked.entryRel) {
      throw new Error(t("网页壁纸入口「{entry}」不在这个文件夹里，可能没下载完整。", { entry }));
    }
    if (!picked.included.length) throw new Error(t("这个文件夹里没有可导入的网页壁纸资源。"));
    if (picked.totalBytes > MAX_SITE_TOTAL_BYTES) {
      throw new Error(t("整个网页壁纸超过 16 GB 上限，无法导入。"));
    }
    patchUpload(uploadKey, { name: project.title, stage: t("正在生成预览图…"), percent: null });
    const previewFile = (project.preview ? findWeFile(files, project.preview) : null)
      ?? findWeFile(files, "preview.jpg") ?? findWeFile(files, "preview.png");
    const poster = previewFile ? await withTimeout(capturePoster(previewFile, "image"), 8000, "") : "";
    patchUpload(uploadKey, { poster, stage: t("正在创建网页壁纸…"), percent: 0 });
    const session = await beginWallpaperSite(project.title);
    const { id, site_key: siteKey } = session;
    const total = picked.totalBytes;
    let finished = 0;
    let lastPct = -1;
    const active = new Map<string, number>();
    function report(rel: string, sent: number, size: number) {
      active.set(rel, Math.min(sent, size));
      let current = finished;
      for (const value of active.values()) current += value;
      const pct = wallpaperUploadPercent(Math.min(current, total), total);
      if (pct === lastPct) return;
      lastPct = pct ?? -1;
      patchUpload(uploadKey, { stage: t("正在上传网页壁纸资源"), percent: pct });
    }
    const queue = [...picked.included];
    let failure: unknown = null;
    async function worker() {
      while (!failure) {
        const next = queue.shift();
        if (!next) return;
        try {
          await uploadWallpaperSiteFile(id, siteKey, next.rel, next.file, (sent) => {
            report(next.rel, sent, next.file.size);
          });
          finished += next.file.size;
          active.delete(next.rel);
        } catch (e) {
          failure = e;
          return;
        }
      }
    }
    try {
      await Promise.all([worker(), worker(), worker()]);
      if (failure) throw failure;
      patchUpload(uploadKey, { stage: t("正在写入壁纸仓库…"), percent: null });
      const { item } = await commitWallpaperSite(id, {
        key: siteKey, name: project.title, entry: picked.entryRel, poster,
      });
      const nextWall = toCustomWallpaper(item);
      setWalls(prev => [...prev, nextWall]);
      try { localStorage.setItem(migrateFlagKey, "1"); } catch { /* 忽略 */ }
      change({ wallpaper: "local", customWallpaperId: item.id });
    } catch (e) {
      // 失败回滚：把半截站点目录移进隔离区并结束会话，不留下不可用的半成品
      await abortWallpaperSite(id, siteKey).catch(() => {});
      throw e;
    }
  }

  // Wallpaper Engine 导入：选壁纸文件夹，读 project.json 找主文件。
  // 只导入用户本地已有的壁纸，不打包、不分发他人素材；素材版权归作者。
  async function chooseWeDir(files: File[]) {
    const folder = files.find(f => f.webkitRelativePath)?.webkitRelativePath.split("/")[0] ?? "";
    let label = folder || t("Wallpaper Engine 壁纸文件夹");
    const key = beginUpload(label, null);
    try {
      const projectFile = files.find(f => f.name.toLowerCase() === "project.json");
      if (!projectFile) throw new Error(t("这个文件夹里没有 project.json，不像 Wallpaper Engine 壁纸目录。Windows 上通常在 Steam\\steamapps\\workshop\\content\\431960\\<壁纸编号> 里。"));
      const project = parseWeProject(await projectFile.text(), t);
      if (!project) throw new Error(t("project.json 读不懂，换一个壁纸文件夹试试。"));
      label = project.title;
      patchUpload(key, { name: project.title, stage: t("正在查找壁纸主文件…") });
      if (project.mode === "web") {
        await importWeSite(files, project, key);
        setImportError(null);
        return;
      }
      if (project.mode === "media") {
        const main = findWeFile(files, project.file);
        if (!main) throw new Error(t("壁纸主文件「{file}」不在这个文件夹里，可能没下载完整。", { file: project.file }));
        await applyFile(main, project.title, key);
        setImportError(null);
        return;
      }
      const preview = findWeFile(files, project.preview);
      if (preview && classifyWallpaperFile(preview.name, preview.type)) {
        patchUpload(key, { stage: t("正在改用预览图导入…") });
        await applyFile(preview, project.title, key);
        setImportError(null);
        return;
      }
      throw new Error(project.reason);
    } catch (e) {
      showImportError(e, label);
    } finally {
      endUpload(key);
    }
  }
  return <>
  <section className="card appearance">
    <h2>{t("外观与偏好")}</h2>
    <fieldset><legend>{t("语言")}</legend>
      <div className="lang-choices">
        {LOCALES.map(item => (
          <button key={item.id} className="lang-choice" aria-pressed={locale === item.id}
            onClick={() => setLocale(item.id)}>
            <Flag code={item.flag} />{item.name}
          </button>
        ))}
      </div>
    </fieldset>
    <fieldset><legend>{t("界面主题")}</legend><div className="choices">
      {([['ocean', t('深海夜蓝'), '#14243c'], ['mist', t('雾紫炭灰'), '#37304a'], ['light', t('晴空白'), '#eef5ff'], ['sakura', t('薄樱粉'), '#f8daef']] as const).map(([id, name, swatch]) =>
        <button key={id} aria-pressed={prefs.theme === id} onClick={() => change({ theme: id })}>
          <i style={{ background: swatch }} />{name}
        </button>)}
    </div></fieldset>
    <fieldset><legend>{t("强调色")}</legend><div className="choices">
      {([['sky', t('天青')], ['lilac', t('雾紫')], ['sakura', t('樱粉')]] as const).map(([id, name]) =>
        <button key={id} aria-pressed={prefs.accent === id} onClick={() => change({ accent: id })}>
          <i style={{ background: `rgb(var(--accent-${id}))` }} />{name}
        </button>)}
    </div></fieldset>
    <fieldset><legend>{t("背景")}</legend>
      <div className="wall-gallery">
        {builtinWallpapers.map(item =>
          <button key={item.id} className="wall-thumb" aria-pressed={prefs.wallpaper === item.id}
            onClick={() => change({ wallpaper: item.id })}>
            <img src={item.src} alt="" loading="lazy" /><span>{t(item.name)}</span>
          </button>)}
        {walls.map((item, idx) => {
          const job = item.id ? removals[item.id] : undefined;
          const active = isJobActive(job);
          return <button key={item.id ?? `wall-${idx}`}
            className={`wall-thumb${active ? " is-uninstalling" : ""}${job?.status === "error" ? " has-error" : ""}`}
            title={active ? t("{name}（正在卸载 {percent}%）", { name: item.name, percent: progressPercent(job!) }) : item.name}
            aria-busy={active}
            aria-pressed={prefs.wallpaper === "local" && selectedCustom === item}
            onClick={() => {
              if (job && item.id) { onOpenJobForWall(item.id); return; }
              change({ wallpaper: "local", customWallpaperId: item.id ?? "" });
            }}>
            {item.kind === "image" || item.poster
              ? <img src={item.kind === "image" ? item.url : item.poster} alt="" />
              : <span className="wall-thumb-placeholder">{item.kind === "web" ? t("网页") : t("视频")}</span>}
            <span>{item.name}{item.kind === "video" ? t("（视频）") : item.kind === "animated" ? t("（动图）") : item.kind === "web" ? t("（网页）") : ""}</span>
            {job && (active || job.status === "error") && <span className="wall-thumb-uninstall">
              <LoaderCircle className="wall-spin" size={20} aria-hidden="true" />
              <b>{active ? t("正在卸载 {percent}%", { percent: progressPercent(job) }) : t("卸载失败")}</b>
              <i className={`wall-progress-track mini${job.status === "error" ? " is-error" : ""}`}>
                <i className="wall-progress-fill" style={{ width: `${progressPercent(job)}%` }} />
              </i>
            </span>}
          </button>;
        })}
        {uploads.map(upload => <WallpaperUploadTile key={upload.key} upload={upload} />)}
      </div>
      <div className="choices">
        <label className="file-picker"
          title={t("支持 PNG、JPEG、WebP、AVIF、GIF 动图和 MP4/WebM/MOV 视频；导入后复制到工作区磁盘目录保存，几 GB 的大视频也可以")}>
          <ImagePlus size={17} />{t("添加背景图片 / 动图 / 视频")}
          <input type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/avif,video/mp4,video/webm,video/quicktime"
            onChange={event => {
              const file = event.currentTarget.files?.[0];
              if (file) void choose(file);
              event.currentTarget.value = "";
            }} /></label>
        <label className="file-picker"
          title={t("选择包含 project.json 的 Wallpaper Engine 本地壁纸文件夹：图片/视频类直接作背景；网页类（index.html）整站导入后在独立沙箱 iframe 里运行它自己的网页动画；场景/程序类改用预览图")}>
          <FolderOpen size={17} />{t("导入 Wallpaper Engine 壁纸")}
          <input ref={dirRef} type="file" multiple onChange={event => {
            const files = [...(event.currentTarget.files ?? [])];
            if (files.length) void chooseWeDir(files);
            event.currentTarget.value = "";
          }} /></label>
        {selectedCustom && <button className="wall-remove-btn" disabled={removingSelected}
          onClick={() => onRemoveWallpaper(selectedCustom)}>
          {removingSelected ? <LoaderCircle className="wall-spin" size={15} /> : <Trash2 size={15} />}
          {removingSelected ? t("正在卸载（{percent}%）", { percent: progressPercent(selectedJob!) }) : t("删除这个壁纸")}
        </button>}
      </div>
    </fieldset>
    <div className="sliders">
      <label>{t("亮度 · {percent}%", { percent: 100 - prefs.dim })}<input type="range" min="10" max="100" value={100 - prefs.dim} onChange={e => change({ dim: 100 - Number(e.target.value) })} /></label>
      <label>{t("背景模糊 · {value}px", { value: prefs.blur })}<input type="range" min="0" max="30" disabled={prefs.power} value={prefs.blur} onChange={e => change({ blur: Number(e.target.value) })} /></label>
      <label>{t("背景浓淡 · {value}%", { value: prefs.bgOpacity })}<input type="range" min="5" max="100" value={prefs.bgOpacity} onChange={e => change({ bgOpacity: Number(e.target.value) })} /></label>
      <label>{t("色彩饱和 · {value}%", { value: prefs.bgSaturation })}<input type="range" min="0" max="160" value={prefs.bgSaturation} onChange={e => change({ bgSaturation: Number(e.target.value) })} /></label>
      <label>{t("填充方式")} <select value={prefs.bgFit} onChange={e => change({ bgFit: e.target.value as Preferences["bgFit"] })}>
        <option value="cover">{t("铺满裁切")}</option><option value="contain">{t("完整显示")}</option>
      </select></label>
      <label>{t("对齐位置")} <select value={prefs.bgPosition} onChange={e => change({ bgPosition: e.target.value as Preferences["bgPosition"] })}>
        <option value="center">{t("居中")}</option><option value="top">{t("靠上")}</option><option value="bottom">{t("靠下")}</option>
      </select></label>
    </div>
    <div className="choices switches">
      {([['motion', t('启用动态效果')], ['power', t('省电模式')], ['compact', t('紧凑侧栏')], ['privacy', t('隐私模式')], ['wallZen', t('静置赏壁纸')]] as const).map(([key, label]) =>
        <label key={key}><input type="checkbox" checked={prefs[key]} onChange={e => change({ [key]: e.target.checked })} />{label}</label>)}
    </div>
    {prefs.wallZen && <WallZenDelayInput valueMs={prefs.wallZenDelay} disabled={prefs.privacy}
      onChange={ms => change({ wallZenDelay: ms })} />}
    {prefs.wallZen && <p className="muted">{t("直接输入秒数，最小 0.1 秒（如 0.1、0.3、1.5），范围 0.1–60 秒。鼠标停在卡片、按钮之外的透明留白处不动达到设定时间后，侧栏、顶栏与卡片会平滑虚化消失，壁纸同步去模糊变清晰；动一下鼠标（或点击、按键）立即还原。")}</p>}
    <label>{t("启动页")} <select value={prefs.home} onChange={e => {
      const home = e.target.value as Page;
      change({ home, hidden: prefs.hidden.filter(item => item !== home) });
    }}>{pages.map(page => <option key={page}>{t(page)}</option>)}</select></label>
    <details className="nav-custom">
      <summary>{t("自定义侧栏")}</summary>
      <p className="muted">{t("Agent、游戏库、设置和启动页始终显示。隐藏的页面仍可通过搜索打开。")}</p>
      {prefs.order.map((page, i) => {
        function move(delta: number) {
          const order = [...prefs.order];
          order.splice(i, 1);
          order.splice(i + delta, 0, page);
          change({ order });
        }
        return <div key={page}>
          <label><input type="checkbox" checked={!prefs.hidden.includes(page)} disabled={fixedPages.includes(page) || prefs.home === page}
            onChange={e => change({ hidden: e.target.checked ? prefs.hidden.filter(item => item !== page) : [...prefs.hidden, page] })} />{t(page)}</label>
          <button className="icon" title={t("上移{page}", { page: t(page) })} disabled={i === 0} onClick={() => move(-1)}><ArrowUp size={16} /></button>
          <button className="icon" title={t("下移{page}", { page: t(page) })} disabled={i === prefs.order.length - 1} onClick={() => move(1)}><ArrowDown size={16} /></button>
        </div>;
      })}
      <button onClick={() => change({ order: [...pages], hidden: [] })}>{t("恢复默认侧栏")}</button>
    </details>
    <p className="muted">{t("设置仅保存在本机。系统减弱动态效果或省电模式优先。")}</p>
  </section>
  {importError && <WallpaperImportErrorDialog key={importError.seq} detail={importError.detail}
    onClose={() => setImportError(null)} />}
  </>;
}

export function WallZenDelayInput({ valueMs, disabled, onChange }: {
  valueMs: number; disabled?: boolean; onChange: (ms: number) => void;
}) {
  const t = useT();
  const [draft, setDraft] = useState<string | null>(null);
  const shown = draft ?? String(Number((valueMs / 1000).toFixed(2)));
  return <label className="wall-zen-field">{t("静置多久进入赏壁纸")}
    <span className="wall-zen-input">
      <input type="number" min="0.1" max="60" step="0.1" inputMode="decimal" disabled={disabled}
        aria-label={t("静置秒数")} value={shown}
        onChange={e => {
          const raw = e.target.value;
          setDraft(raw);
          const ms = parseWallZenDelayInput(raw);
          if (ms !== null) onChange(ms);
        }}
        onBlur={() => {
          const ms = parseWallZenDelayInput(shown) ?? normalizeWallZenDelayMs(valueMs);
          onChange(ms);
          setDraft(null);
        }} />
      {t("秒")}
    </span>
  </label>;
}
