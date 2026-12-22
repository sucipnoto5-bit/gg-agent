import { useEffect, useState, type CSSProperties } from "react";
import { ArrowDown, ArrowUp, ImagePlus } from "lucide-react";
import { fixedPages, pages, type Page, type Preferences } from "./model";

const wallpaperKey = "gga.wallpaper.v1";
export function readWallpaper() {
  try {
    const cached = localStorage.getItem(wallpaperKey);
    return cached?.startsWith("data:image/webp;base64,") ? cached : "";
  } catch { return ""; }
}

// 只保留缩小后的本机图片，不保存路径、文件名和 EXIF。
async function resizeWallpaper(file: File) {
  if (!/^image\/(png|jpeg|webp)$/.test(file.type) || file.size > 16 * 1024 ** 2) throw new Error();
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, 1920 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error();
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/webp", 0.85);
  } finally { bitmap.close(); }
}

export function useWallpaper() {
  const [image, setImage] = useState(readWallpaper);
  useEffect(() => {
    const sync = (e: StorageEvent) => { if (e.key === wallpaperKey) setImage(readWallpaper()); };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  return [image, setImage] as const;
}

export function AmbientBackground({ tone }: { tone: string | null }) {
  return <div className="ambient" aria-hidden="true">
    <div className="wallpaper" />
    <div className="glow" style={{ backgroundColor: tone ? `rgb(${tone})` : "rgb(var(--accent))" }} />
  </div>;
}

export function wallStyle(p: Preferences, image: string): CSSProperties {
  const art = p.wallpaper === "local" && image ? `url(${image})` : 'url("/dusk.svg")';
  return {
    "--art": p.privacy ? "none" : p.wallpaper === "flow"
      ? "linear-gradient(120deg,#12294b,#687eb8 40%,#a084ae 68%,#285995)" : art,
    "--bg-dim": p.privacy ? 1 : p.dim / 100,
    "--bg-blur": `${p.power ? 0 : p.blur}px`,
  } as CSSProperties;
}

export function Appearance({ prefs, change, image, setImage }: {
  prefs: Preferences; change: (patch: Partial<Preferences>) => void;
  image: string; setImage: (url: string) => void;
}) {
  const [warning, setWarning] = useState("");
  async function choose(file: File) {
    try {
      const url = await resizeWallpaper(file);
      localStorage.setItem(wallpaperKey, url);
      setImage(url);
      change({ wallpaper: "local" });
      setWarning("");
    } catch { setWarning("请选用小于 16 MB 的 PNG、JPEG 或 WebP，并检查本地存储空间。"); }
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
    <fieldset><legend>背景</legend><div className="choices">
      <button aria-pressed={prefs.wallpaper === "art"} onClick={() => change({ wallpaper: "art" })}>海边车站</button>
      <button aria-pressed={prefs.wallpaper === "flow"} onClick={() => change({ wallpaper: "flow" })}>流光渐变</button>
      {image && <button aria-pressed={prefs.wallpaper === "local"} onClick={() => change({ wallpaper: "local" })}>我的壁纸</button>}
      <label className="file-picker"><ImagePlus size={17} />选择本地图片<input type="file" accept="image/jpeg,image/png,image/webp" onChange={event => {
        const file = event.currentTarget.files?.[0];
        if (file) void choose(file);
        event.currentTarget.value = "";
      }} /></label>
      {image && <button onClick={() => {
        localStorage.removeItem(wallpaperKey); setImage(""); change({ wallpaper: "art" });
      }}>移除壁纸</button>}
    </div></fieldset>
    {warning && <p role="alert">{warning}</p>}
    <div className="sliders">
      <label>亮度 · {100 - prefs.dim}%<input type="range" min="10" max="100" value={100 - prefs.dim} onChange={e => change({ dim: 100 - Number(e.target.value) })} /></label>
      <label>背景模糊 · {prefs.blur}px<input type="range" min="0" max="30" disabled={prefs.power} value={prefs.blur} onChange={e => change({ blur: Number(e.target.value) })} /></label>
    </div>
    <div className="choices switches">
      {([['motion','启用动态效果'],['power','省电模式'],['compact','紧凑侧栏'],['privacy','隐私模式']] as const).map(([key,label]) =>
        <label key={key}><input type="checkbox" checked={prefs[key]} onChange={e => change({ [key]: e.target.checked })} />{label}</label>)}
    </div>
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
