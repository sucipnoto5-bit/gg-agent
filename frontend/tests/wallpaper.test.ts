import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { describe, expect, it } from "vitest";
import {
  builtinWallpapers, classifyWallpaperFile, findWeFile, parseWeProject, wallSizeAdvice,
} from "../src/shell/wallpaper";
import { AmbientBackground, wallStyle } from "../src/shell/Appearance";
import { readPreferences } from "../src/shell/model";
import { defaults } from "../src/shell/model";
import type { CSSProperties } from "react";

describe("背景系统", () => {
  it("内置背景扩充且流光渐变重做为极光", () => {
    expect(builtinWallpapers.length).toBeGreaterThanOrEqual(7);
    expect(builtinWallpapers.find(w => w.id === "flow")?.src).toBe("/bg/aurora.svg");
    expect(new Set(builtinWallpapers.map(w => w.src)).size).toBe(builtinWallpapers.length);
  });

  it("GIF/动图 WebP/视频与静态图分类，空 MIME 靠扩展名", () => {
    expect(classifyWallpaperFile("a.gif", "image/gif")).toBe("animated");
    expect(classifyWallpaperFile("a.webp", "image/webp")).toBe("animated");
    expect(classifyWallpaperFile("a.mp4", "video/mp4")).toBe("video");
    expect(classifyWallpaperFile("a.webm", "")).toBe("video");
    expect(classifyWallpaperFile("a.png", "image/png")).toBe("image");
    expect(classifyWallpaperFile("a.avif", "")).toBe("image");
    expect(classifyWallpaperFile("a.exe", "")).toBeNull();
    expect(classifyWallpaperFile("a.html", "text/html")).toBeNull();
  });

  it("Wallpaper Engine 视频/图片类可导入，场景/网页/程序类明说不支持", () => {
    const video = parseWeProject(JSON.stringify(
      { title: "雨夜", type: "video", file: "rain.mp4", preview: "preview.jpg" }));
    expect(video).toMatchObject({ supported: true, title: "雨夜", file: "rain.mp4" });
    const scene = parseWeProject(JSON.stringify(
      { title: "场景", type: "scene", file: "scene.pkg", preview: "preview.gif" }));
    expect(scene?.supported).toBe(false);
    expect(scene?.reason).toContain("场景");
    expect(scene?.preview).toBe("preview.gif");
    expect(parseWeProject(JSON.stringify({ type: "web", file: "index.html" }))?.reason)
      .toContain("不执行");
    expect(parseWeProject(JSON.stringify({ type: "application", file: "a.exe" }))?.supported)
      .toBe(false);
    expect(parseWeProject("不是 json")).toBeNull();
    expect(parseWeProject("{}")).toBeNull();
  });

  it("在选中的壁纸目录里按相对路径和文件名找主文件", () => {
    const files = [
      { name: "project.json", webkitRelativePath: "123/project.json" },
      { name: "rain.mp4", webkitRelativePath: "123/media/rain.mp4" },
    ];
    expect(findWeFile(files, "media\\rain.mp4")?.name).toBe("rain.mp4");
    expect(findWeFile(files, "rain.mp4")?.name).toBe("rain.mp4");
    expect(findWeFile(files, "missing.mp4")).toBeNull();
  });

  it("本地视频/动图背景不把静态 --art 画到视频上面（否则切页后看着像冻住）", () => {
    const art = (style: CSSProperties) => (style as Record<string, string>)["--art"];
    const mk = (kind: "image" | "animated" | "video") => ({
      kind, url: "blob:media", poster: "blob:poster", name: "mine",
    });
    const local = { ...defaults, wallpaper: "local" as const };
    expect(art(wallStyle(local, mk("video")))).toBe("none");
    expect(art(wallStyle(local, mk("animated")))).toBe("none");
    expect(art(wallStyle(local, mk("image")))).toBe("url(blob:media)");
    expect(art(wallStyle({ ...local, privacy: true }, mk("image")))).toBe("none");
    expect(art(wallStyle({ ...defaults, wallpaper: "art" }, null))).toContain("dusk.svg");
    // 减动效/省电时画面走海报，--art 仍是 none（海报由 ambient 层显示）
    expect(art(wallStyle({ ...local, motion: false }, mk("video")))).toBe("none");
  });

  it("导入尺寸建议：分辨率够/偏低/太低与竖版裁切都给人话", () => {
    expect(wallSizeAdvice("image", 1920, 1080)).toContain("分辨率合适");
    expect(wallSizeAdvice("image", 800, 600)).toContain("1920×1080 或更高");
    expect(wallSizeAdvice("animated", 1280, 720)).toContain("动图建议 1280×720");
    const video = wallSizeAdvice("video", 1920, 1080);
    expect(video).toContain("分辨率合适");
    expect(video).toContain("10–30 秒");
    expect(wallSizeAdvice("image", 1080, 1920)).toContain("竖版");
    expect(wallSizeAdvice("image", 0, 0)).toBe("");
  });

  it("local 壁纸尚未从 IndexedDB 加载时不回退内置图（不闪海边车站）", () => {
    const local = { ...defaults, wallpaper: "local" as const };
    const vars = wallStyle(local, null) as Record<string, string>;
    expect(vars["--art"]).toBe("none");
    const html = renderToStaticMarkup(createElement(AmbientBackground, { tone: null, prefs: local, wall: null }));
    expect(html).not.toContain("wallpaper-media");
    expect(html).toContain("wall-dim");
  });

  it("对齐位置真居中（横向 50%），无模糊不外扩裁切，隐私模式独立压暗", () => {
    const pos = (bgPosition: "center" | "top" | "bottom", blur = 6, power = false) =>
      wallStyle({ ...defaults, bgPosition, blur, power }, null) as Record<string, string>;
    expect(pos("center")["--bg-position"]).toBe("50% center");
    expect(pos("top")["--bg-position"]).toBe("50% top");
    expect(pos("bottom")["--bg-position"]).toBe("50% bottom");
    expect(pos("center", 8)["--bg-scale"]).toBe("1.08");
    expect(pos("center", 0)["--bg-scale"]).toBe("1");
    expect(pos("center", 8, true)["--bg-scale"]).toBe("1");
    expect((wallStyle({ ...defaults, privacy: true }, null) as Record<string, string>)["--bg-dim"]).toBe(defaults.dim / 100);
  });

  it("CSS 契约：卡片不再私画第二份壁纸或只画 84% 高，浓淡与压暗不相乘", () => {
    const shellCss = readFileSync(new URL("../src/shell/shell.css", import.meta.url), "utf8");
    const agentCss = readFileSync(new URL("../src/shell/agent.css", import.meta.url), "utf8");
    expect(shellCss).not.toContain(".horizon::before");
    expect(shellCss).not.toContain("calc((1 - var(--bg-dim)) * var(--bg-opacity");
    expect(agentCss).not.toContain(".agent-start::before");
    expect(agentCss).not.toContain("height: 84%");
    expect(agentCss).toContain(".agent-body.agent-start");
    const dimRule = shellCss.match(/^\.wall-dim\s*\{[^}]+\}/m)?.[0] ?? "";
    expect(dimRule).toContain("background: rgb(var(--scrim))");
    expect(dimRule).toContain("opacity: var(--bg-dim)");
  });

  it("旧默认 56/40/8 只迁移一次，保留其它偏好且不覆盖用户迁移后的手调", async () => {
    const store = new Map<string, string>([["gga.appearance.v1", JSON.stringify({
      dim: 56, bgOpacity: 40, blur: 8, theme: "mist", wallpaper: "starry",
    })]]);
    const stub = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
    };
    const prev = (globalThis as Record<string, unknown>).localStorage;
    (globalThis as Record<string, unknown>).localStorage = stub;
    try {
      const first = readPreferences();
      // 模拟 StrictMode 第二次调用初始化器：结果必须一致保持迁移后的值
      const strictAgain = readPreferences();
      expect([strictAgain.dim, strictAgain.bgOpacity, strictAgain.blur]).toEqual([
        defaults.dim, defaults.bgOpacity, defaults.blur,
      ]);
      expect([first.dim, first.bgOpacity, first.blur]).toEqual([defaults.dim, defaults.bgOpacity, defaults.blur]);
      expect(first.theme).toBe("mist");
      expect(first.wallpaper).toBe("starry");
      store.set("gga.appearance.v1", JSON.stringify({ ...first, dim: 56, bgOpacity: 40 }));
      const second = readPreferences();
      expect(second.dim).toBe(56);
      expect(second.bgOpacity).toBe(40);
    } finally {
      if (prev === undefined) delete (globalThis as Record<string, unknown>).localStorage;
      else (globalThis as Record<string, unknown>).localStorage = prev;
    }
  });
});
