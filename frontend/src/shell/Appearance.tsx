import { useEffect, useRef, useState, type CSSProperties } from "react";
import { ArrowDown, ArrowUp, FolderOpen, ImagePlus } from "lucide-react";
import { fixedPages, pages, type Page, type Preferences } from "./model";
import {
  builtinSrc, builtinWallpapers, classifyWallpaperFile, customLimitLine, customLimits,
  findWeFile, parseWeProject, wallSizeAdvice, type CustomKind,
} from "./wallpaper";

// 自定义背景（issue #150）：静态图压缩后存，GIF/动图 WebP/视频原文件
// 进 IndexedDB（localStorage 装不下）。只存本机，不保存路径与 EXIF。
export type CustomWallpaper = {
  kind: CustomKind;
  url: string;       // object URL 或旧版 data URL
  poster: string;    // 动图/视频的静态首帧，省电/减动效时显示
  name: string;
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

export function useWallpaper() {
  const [wall, setWall] = useState<CustomWallpaper | null>(null);
  useEffect(() => {
    let alive = true;
    idbGet().then(saved => {
      if (!alive) return;
      if (saved?.blob) {
        setWall({ kind: saved.kind, url: URL.createObjectURL(saved.blob), poster: saved.poster, name: saved.name });
        return;
      }
      // 旧版 localStorage 静态壁纸迁过来显示，不丢用户已选的图。
      try {
        const cached = localStorage.getItem(legacyKey);
        if (cached?.startsWith("data:image/")) setWall({ kind: "image", url: cached, poster: "", name: "我的壁纸" });
      } catch { /* 本机存储不可用就用内置背景 */ }
    }).catch(() => { /* IndexedDB 不可用就用内置背景 */ });
    return () => { alive = false; };
  }, []);
  return [wall, setWall] as const;
}

export function AmbientBackground({ tone, prefs, wall }: {
  tone: string | null; prefs: Preferences; wall: CustomWallpaper | null;
}) {
  const animated = prefs.motion && !prefs.power && !prefs.privacy;
  const showCustom = prefs.wallpaper === "local" && wall && !prefs.privacy;
  return <div className="ambient" aria-hidden="true">
    {showCustom && wall.kind === "video" && animated
      ? <video className="wallpaper-media" src={wall.url} autoPlay muted loop playsInline />
      : showCustom && wall.kind !== "image" && animated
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
    "--bg-dim": p.privacy ? 1 : p.dim / 100,
    "--bg-blur": `${p.power ? 0 : p.blur}px`,
    "--bg-opacity": p.bgOpacity / 100,
    "--bg-saturation": p.bgSaturation / 100,
    "--bg-fit": p.bgFit,
    // 柔焦外扩只在有模糊时开 1.08 遮边；0 模糊或完整显示（contain）不额外裁切画面边缘
    "--bg-scale": p.blur > 0 && !p.power ? "1.08" : "1",
    "--bg-position": p.bgPosition === "center" ? "50% center" : `50% ${p.bgPosition}`,
  } as CSSProperties;
}

export function Appearance({ prefs, change, wall, setWall }: {
  prefs: Preferences; change: (patch: Partial<Preferences>) => void;
  wall: CustomWallpaper | null; setWall: (wall: CustomWallpaper | null) => void;
}) {
  const [warning, setWarning] = useState("");
  const [note, setNote] = useState("");
  const dirRef = useRef<HTMLInputElement>(null);
  useEffect(() => { dirRef.current?.setAttribute("webkitdirectory", ""); }, []);

  async function applyFile(file: File, label: string): Promise<{ kind: CustomKind; width: number; height: number }> {
    const kind = classifyWallpaperFile(file.name, file.type);
    if (!kind) throw new Error("不支持这个文件类型。支持 PNG、JPEG、WebP、AVIF、GIF 动图和 MP4/WebM 视频。");
    if (file.size > customLimits[kind]) throw new Error(`${customLimitLine(kind)}，这个文件太大了。`);
    const size = await mediaSize(file, kind);
    const blob = kind === "image" ? await shrinkImage(file) : file;
    const poster = kind === "image" ? "" : await capturePoster(file, kind);
    await idbSet({ blob, kind, poster, name: label });
    try { localStorage.removeItem(legacyKey); } catch { /* 忽略 */ }
    setWall({ kind, url: URL.createObjectURL(blob), poster, name: label });
    change({ wallpaper: "local" });
    return { kind, width: size.width, height: size.height };
  }
  async function choose(file: File) {
    try {
      const result = await applyFile(file, file.name);
      const dims = result.width && result.height ? `（${result.width}×${result.height}）` : "";
      const advice = wallSizeAdvice(result.kind, result.width, result.height);
      setWarning("");
      setNote(`已设为背景${dims}。${advice}只保存在这台电脑上。`);
    } catch (e) {
      setWarning(e instanceof Error && e.message ? e.message : "没能读这个文件，请换一个试试，并检查本地存储空间。");
    }
  }
  // Wallpaper Engine 导入：选壁纸文件夹，读 project.json 找主文件。
  // 只导入用户本地已有的壁纸，不打包、不分发他人素材；素材版权归作者。
  async function chooseWeDir(files: File[]) {
    try {
      const projectFile = files.find(f => f.name.toLowerCase() === "project.json");
      if (!projectFile) throw new Error("这个文件夹里没有 project.json，不像 Wallpaper Engine 壁纸目录。Windows 上通常在 Steam\\steamapps\\workshop\\content\\431960\\<壁纸编号> 里。");
      const project = parseWeProject(await projectFile.text());
      if (!project) throw new Error("project.json 读不懂，换一个壁纸文件夹试试。");
      if (project.supported) {
        const main = findWeFile(files, project.file);
        if (!main) throw new Error(`壁纸主文件「${project.file}」不在这个文件夹里，可能没下载完整。`);
        await applyFile(main, project.title);
        setWarning(""); setNote(`已导入 Wallpaper Engine 壁纸「${project.title}」，只保存在这台电脑上。`);
        return;
      }
      const preview = findWeFile(files, project.preview);
      if (preview && classifyWallpaperFile(preview.name, preview.type)) {
        await applyFile(preview, project.title);
        setWarning(""); setNote(`${project.reason}已改用预览图「${project.title}」做静态背景。`);
        return;
      }
      throw new Error(project.reason);
    } catch (e) {
      setWarning(e instanceof Error && e.message ? e.message : "导入失败，请换一个壁纸文件夹试试。");
    }
  }
  return <section className="card appearance">
    <h2>外观与偏好</h2>
    <fieldset><legend>界面主题</legend><div className="choices">
      {([['ocean','深海夜蓝','#14243c'],['mist','雾紫炭灰','#37304a'],['light','晴空白','#eef5ff'],['sakura','薄樱粉','#f8daef']] as const).map(([id, name, swatch]) =>
        <button key={id} aria-pressed={prefs.theme === id} onClick={() => change({ theme: id })}>
          <i style={{ background: swatch }} />{name}
        </button>)}
    </div></fieldset>
    <fieldset><legend>强调色</legend><div className="choices">
      {([['sky','天青'],['lilac','雾紫'],['sakura','樱粉']] as const).map(([id,name]) =>
        <button key={id} aria-pressed={prefs.accent === id} onClick={() => change({ accent: id })}>
          <i style={{ background: `rgb(var(--accent-${id}))` }} />{name}
        </button>)}
    </div></fieldset>
    <fieldset><legend>背景</legend>
      <div className="wall-gallery">
        {builtinWallpapers.map(item =>
          <button key={item.id} className="wall-thumb" aria-pressed={prefs.wallpaper === item.id}
            onClick={() => change({ wallpaper: item.id })}>
            <img src={item.src} alt="" loading="lazy" /><span>{item.name}</span>
          </button>)}
        {wall && <button className="wall-thumb" aria-pressed={prefs.wallpaper === "local"}
          onClick={() => change({ wallpaper: "local" })}>
          <img src={wall.kind === "image" ? wall.url : wall.poster || wall.url} alt="" />
          <span>{wall.name}{wall.kind === "video" ? "（视频）" : wall.kind === "animated" ? "（动图）" : ""}</span>
        </button>}
      </div>
      <div className="choices">
        <label className="file-picker"><ImagePlus size={17} />添加背景图片 / 动图 / 视频
          <input type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/avif,video/mp4,video/webm,video/quicktime"
            onChange={event => {
              const file = event.currentTarget.files?.[0];
              if (file) void choose(file);
              event.currentTarget.value = "";
            }} /></label>
        <label className="file-picker"><FolderOpen size={17} />导入 Wallpaper Engine 壁纸
          <input ref={dirRef} type="file" multiple onChange={event => {
            const files = [...(event.currentTarget.files ?? [])];
            if (files.length) void chooseWeDir(files);
            event.currentTarget.value = "";
          }} /></label>
        {wall && <button onClick={() => {
          void idbSet(null).catch(() => {});
          try { localStorage.removeItem(legacyKey); } catch { /* 忽略 */ }
          setWall(null); change({ wallpaper: "art" }); setNote("");
        }}>移除我的壁纸</button>}
      </div>
      <p className="muted">支持 PNG、JPEG、WebP、AVIF、GIF 动图和 MP4/WebM 视频；大图会自动缩小，动图和视频在省电模式或关闭动态效果时停在首帧。
        推荐尺寸：横版 1920×1080 或更高（16:9 / 16:10，竖版会被裁切两侧）；动图建议 1280×720 以内（小于 32 MB）；视频建议 1920×1080、30fps、10–30 秒循环（小于 96 MB）。
        Wallpaper Engine 只导入你本地已有的壁纸（图片/视频类），素材版权归原作者，GGA 不打包分发；场景和网页类会改用预览图。</p>
    </fieldset>
    {warning && <p role="alert">{warning}</p>}
    {note && <p className="muted">{note}</p>}
    <div className="sliders">
      <label>亮度 · {100 - prefs.dim}%<input type="range" min="10" max="100" value={100 - prefs.dim} onChange={e => change({ dim: 100 - Number(e.target.value) })} /></label>
      <label>背景模糊 · {prefs.blur}px<input type="range" min="0" max="30" disabled={prefs.power} value={prefs.blur} onChange={e => change({ blur: Number(e.target.value) })} /></label>
      <label>背景浓淡 · {prefs.bgOpacity}%<input type="range" min="5" max="100" value={prefs.bgOpacity} onChange={e => change({ bgOpacity: Number(e.target.value) })} /></label>
      <label>色彩饱和 · {prefs.bgSaturation}%<input type="range" min="0" max="160" value={prefs.bgSaturation} onChange={e => change({ bgSaturation: Number(e.target.value) })} /></label>
      <label>填充方式 <select value={prefs.bgFit} onChange={e => change({ bgFit: e.target.value as Preferences["bgFit"] })}>
        <option value="cover">铺满裁切</option><option value="contain">完整显示</option>
      </select></label>
      <label>对齐位置 <select value={prefs.bgPosition} onChange={e => change({ bgPosition: e.target.value as Preferences["bgPosition"] })}>
        <option value="center">居中</option><option value="top">靠上</option><option value="bottom">靠下</option>
      </select></label>
    </div>
    <div className="choices switches">
      {([['motion','启用动态效果'],['power','省电模式'],['compact','紧凑侧栏'],['privacy','隐私模式'],['wallZen','静置赏壁纸']] as const).map(([key,label]) =>
        <label key={key}><input type="checkbox" checked={prefs[key]} onChange={e => change({ [key]: e.target.checked })} />{label}</label>)}
    </div>
    {prefs.wallZen && <label>静置多久进入赏壁纸 <select value={prefs.wallZenDelay} disabled={prefs.privacy}
      onChange={e => change({ wallZenDelay: Number(e.target.value) })}>
      <option value={1200}>1.2 秒</option><option value={1600}>1.6 秒（默认）</option>
      <option value={2500}>2.5 秒</option><option value={4000}>4 秒</option>
    </select></label>}
    {prefs.wallZen && <p className="muted">鼠标停在卡片、按钮之外的透明留白处不动达到设定时间后，侧栏、顶栏与卡片会平滑虚化消失，壁纸同步去模糊变清晰；动一下鼠标（或点击、按键）立即还原。</p>}
    <label>启动页 <select value={prefs.home} onChange={e => {
      const home = e.target.value as Page;
      change({ home, hidden: prefs.hidden.filter(item => item !== home) });
    }}>{pages.map(page => <option key={page}>{page}</option>)}</select></label>
    <details className="nav-custom">
      <summary>自定义侧栏</summary>
      <p className="muted">Agent、游戏库、设置和启动页始终显示。隐藏的页面仍可通过搜索打开。</p>
      {prefs.order.map((page, i) => {
        function move(delta: number) {
          const order = [...prefs.order];
          order.splice(i, 1);
          order.splice(i + delta, 0, page);
          change({ order });
        }
        return <div key={page}>
          <label><input type="checkbox" checked={!prefs.hidden.includes(page)} disabled={fixedPages.includes(page) || prefs.home === page}
            onChange={e => change({ hidden: e.target.checked ? prefs.hidden.filter(item => item !== page) : [...prefs.hidden, page] })} />{page}</label>
          <button className="icon" title={`上移${page}`} disabled={i === 0} onClick={() => move(-1)}><ArrowUp size={16} /></button>
          <button className="icon" title={`下移${page}`} disabled={i === prefs.order.length - 1} onClick={() => move(1)}><ArrowDown size={16} /></button>
        </div>;
      })}
      <button onClick={() => change({ order: [...pages], hidden: [] })}>恢复默认侧栏</button>
    </details>
    <p className="muted">设置仅保存在本机。系统减弱动态效果或省电模式优先。</p>
  </section>;
}
