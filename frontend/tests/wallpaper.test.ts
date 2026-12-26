import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { describe, expect, it } from "vitest";
import {
  builtinWallpapers, classifyWallpaperFile, collectSiteAssets, findWeFile,
  isSiteAssetPath, parseWeProject, resolveActiveWall, siteRelFromPicker,
  wallpaperAfterRemoval, wallpaperImportErrorDetail, wallpaperUploadPercent,
} from "../src/shell/wallpaper";
import { wallpaperSiteUrl } from "../src/api";
import { AmbientBackground, WallpaperImportErrorDialog, WallpaperUploadTile, wallStyle } from "../src/shell/Appearance";
import { isJobActive, jobHeadline, latestJobByWallpaper, nextPollDelay, progressPercent } from "../src/shell/wallpaperUninstallModel";
import { normalizeWallZenDelayMs, parseWallZenDelayInput } from "../src/shell/model";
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

  it("Wallpaper Engine 视频/图片类走主文件，网页类整站运行，场景/程序类改用预览图", () => {
    const video = parseWeProject(JSON.stringify(
      { title: "雨夜", type: "video", file: "rain.mp4", preview: "preview.jpg" }));
    expect(video).toMatchObject({ supported: true, mode: "media", title: "雨夜", file: "rain.mp4" });
    const scene = parseWeProject(JSON.stringify(
      { title: "场景", type: "scene", file: "scene.pkg", preview: "preview.gif" }));
    expect(scene?.supported).toBe(false);
    expect(scene?.mode).toBe("preview");
    expect(scene?.reason).toContain("场景");
    expect(scene?.preview).toBe("preview.gif");
    const web = parseWeProject(JSON.stringify({ title: "完美壁纸", type: "web", file: "index.html", preview: "preview.jpg" }));
    expect(web).toMatchObject({ supported: true, mode: "web", file: "index.html", reason: "" });
    // 网页类入口必须是合法 .html 路径，路径穿越/非 html 只能退回预览图
    expect(parseWeProject(JSON.stringify({ type: "web", file: "../evil.html" }))?.mode).toBe("preview");
    expect(parseWeProject(JSON.stringify({ type: "web", file: "run.exe" }))?.mode).toBe("preview");
    expect(parseWeProject(JSON.stringify({ type: "web" }))?.file).toBe("index.html");
    expect(parseWeProject(JSON.stringify({ type: "application", file: "a.exe" }))?.mode)
      .toBe("preview");
    expect(parseWeProject("不是 json")).toBeNull();
    expect(parseWeProject("{}")).toBeNull();
  });

  it("网页壁纸站点资源收集：去根目录、跳过隐藏目录/可执行扩展/空文件，保留 project.json 与预览图", () => {
    const f = (rel: string, size: number) => ({ name: rel.split("/").pop()!, size, webkitRelativePath: `884307090/${rel}` });
    const files = [
      f("project.json", 68846),
      f("index.html", 10493),
      f("preview.jpg", 490885),
      f("video/1-test.webm", 1000),
      f("video.webm", 0),
      f("map/1 拷贝.png", 120),
      f("js/lib/jquery-3.2.1.min.js", 9000),
      f(".idea/workspace.xml", 460),
      f("source/error.jpg", 416),
      f("js/jquery.audiovisualizer.js.test", 100),
      f("tool.exe", 10),
      f("js/a.old", 10),
      f("../escape.js", 10),
    ];
    const picked = collectSiteAssets(files, "index.html");
    expect(picked.entryRel).toBe("index.html");
    expect(picked.included.map(a => a.rel)).toEqual([
      "index.html", "js/lib/jquery-3.2.1.min.js", "map/1 拷贝.png",
      "preview.jpg", "project.json", "source/error.jpg", "video/1-test.webm",
    ]);
    expect(picked.totalBytes).toBe(10493 + 9000 + 120 + 490885 + 68846 + 416 + 1000);
    expect(picked.skipped).toBe(6);
    // 入口缺失要能被识别（前端据此弹详细报错框）
    expect(collectSiteAssets([f("main.js", 10)], "index.html").entryRel).toBeNull();
    expect(isSiteAssetPath("js\\main.js")).toBe(false);
    expect(isSiteAssetPath("index.html")).toBe(true);
    expect(isSiteAssetPath("a.exe")).toBe(false);
    expect(isSiteAssetPath(".hidden/a.js")).toBe(false);
    expect(siteRelFromPicker("884307090/sub/index.html", "index.html")).toBe("sub/index.html");
  });

  it("网页壁纸用独立源沙箱 iframe 运行：允许脚本与同源资源（壁纸要 ajax 读 project.json），无顶层跳转/弹窗权限", () => {
    const web = {
      id: "0123456789abcdef", kind: "web" as const, url: "http://127.0.0.1:8765/file",
      siteUrl: wallpaperSiteUrl({ id: "0123456789abcdef", site_key: "a".repeat(32), entry: "index.html" }),
      poster: "data:image/webp;base64,AAA", name: "完美壁纸",
    };
    expect(web.siteUrl).toContain("/api/wallpapers/0123456789abcdef/site/" + "a".repeat(32) + "/index.html");
    expect(web.siteUrl).toMatch(/^https?:\/\//);
    const html = renderToStaticMarkup(createElement(AmbientBackground, { tone: null, prefs: { ...defaults, wallpaper: "local" as const }, wall: web }));
    expect(html).toContain("<iframe");
    expect(html).toContain(`src="${web.siteUrl}"`);
    expect(html).toContain(`sandbox="allow-scripts allow-same-origin"`);
    expect(html).not.toContain("allow-top-navigation");
    expect(html).not.toContain("allow-popups");
    expect(html).toContain("allow=\"autoplay\"");
    // 省电、关闭动态、隐私模式：不加载 iframe（停在预览海报/隐藏），避免后台跑脚本
    for (const patch of [{ power: true }, { motion: false }, { privacy: true }]) {
      const off = renderToStaticMarkup(createElement(AmbientBackground, {
        tone: null, prefs: { ...defaults, wallpaper: "local" as const, ...patch }, wall: web,
      }));
      expect(off).not.toContain("<iframe");
    }
    // 省电时显示预览海报
    const still = renderToStaticMarkup(createElement(AmbientBackground, {
      tone: null, prefs: { ...defaults, wallpaper: "local" as const, power: true }, wall: web,
    }));
    expect(still).toContain("data:image/webp;base64,AAA");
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

  it("导入失败弹框说明：带文件名与具体原因，磁盘不足/超过 16GB/不认识的原因都有详细说明", () => {
    const withCode = (code: string, message: string) => Object.assign(new Error(message), { code });
    expect(wallpaperImportErrorDetail(withCode("disk_full", "磁盘剩余空间不足，放不下这个壁纸文件"), "大视频.mp4"))
      .toContain("「大视频.mp4」没能保存：磁盘剩余空间不足，放不下这个壁纸文件");
    expect(wallpaperImportErrorDetail(withCode("disk_full", "磁盘剩余空间不足，放不下这个壁纸文件"), "大视频.mp4"))
      .toContain("清理工作区所在磁盘");
    expect(wallpaperImportErrorDetail(withCode("body_too_large", "单个壁纸文件不能超过 16 GB"), "超大.mp4"))
      .toBe("「超大.mp4」没能导入：单个壁纸文件不能超过 16 GB。");
    expect(wallpaperImportErrorDetail(withCode("workspace_not_configured", "侧车没配置工作区"), "a.png"))
      .toContain("请重新打开应用");
    expect(wallpaperImportErrorDetail(new Error("不支持这个文件类型。支持 PNG、JPEG"), "a.exe"))
      .toBe("「a.exe」没能导入：不支持这个文件类型。支持 PNG、JPEG");
    expect(wallpaperImportErrorDetail(withCode("internal_error", "炸了"), "a.png"))
      .toContain("错误码：internal_error");
    expect(wallpaperImportErrorDetail(null, "")).toContain("这个文件没能导入");
    expect(wallpaperImportErrorDetail({}, "b.png")).toContain("文件可能已损坏");
  });

  it("导入失败用居中报错弹框（alertdialog）展示，壁纸区底部不再塞状态文字", () => {
    const dialogHtml = renderToStaticMarkup(createElement(WallpaperImportErrorDialog, {
      detail: "「a.exe」没能导入：不支持这个文件类型。", onClose: () => {},
    }));
    expect(dialogHtml).toContain("<dialog");
    expect(dialogHtml).toContain(`role="alertdialog"`);
    expect(dialogHtml).toContain("导入壁纸失败");
    expect(dialogHtml).toContain("不支持这个文件类型");
    expect(dialogHtml).toContain("知道了");
    const src = readFileSync(new URL("../src/shell/Appearance.tsx", import.meta.url), "utf8");
    expect(src).not.toContain("已设为背景");
    expect(src).not.toContain("只保存在这台电脑上");
    expect(src).not.toContain("setWarning");
    expect(src).not.toContain("setNote");
    expect(src).toContain("wallpaperImportErrorDetail(error, label, t)");
    expect(src).toContain("showImportError(e, file.name)");
    const css = readFileSync(new URL("../src/shell/shell.css", import.meta.url), "utf8");
    expect(css).toContain("dialog.wall-import-error");
    expect(css).toContain("@keyframes wall-error-pop");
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

  it("完整显示 contain 不放大外扩：带模糊也是 scale=1，覆盖 cover 才按需 1.08 遮柔焦边", () => {
    const style = (p: Record<string, unknown>) =>
      wallStyle({ ...defaults, ...p }, null) as Record<string, string>;
    expect(defaults.bgFit).toBe("cover");
    expect(style({ bgFit: "contain", blur: 8, power: false })["--bg-scale"]).toBe("1");
    expect(style({ bgFit: "contain", blur: 30, power: false })["--bg-scale"]).toBe("1");
    expect(style({ bgFit: "contain", blur: 0, power: false })["--bg-scale"]).toBe("1");
    expect(style({ bgFit: "cover", blur: 8, power: false })["--bg-scale"]).toBe("1.08");
    expect(style({ bgFit: "cover", blur: 0, power: false })["--bg-scale"]).toBe("1");
    expect(style({ bgFit: "cover", blur: 8, power: true })["--bg-scale"]).toBe("1");
    const shellCss = readFileSync(new URL("../src/shell/shell.css", import.meta.url), "utf8");
    // 极光夜幕的 drift 自带 scale(1.3)，只在 cover 时启用，contain 绝不能套上放大动画
    expect(shellCss).toContain("[data-wall=flow][data-fit=cover] .wallpaper { animation: drift");
    expect(shellCss).not.toMatch(/\[data-wall=flow\]\s+\.wallpaper\s*\{/);
    const shellTsx = readFileSync(new URL("../src/shell/AppShell.tsx", import.meta.url), "utf8");
    expect(shellTsx).toContain("data-fit={prefs.bgFit}");
  });

  it("上传占位格：选完立刻占住画廊位置显示圈圈/阶段/进度条，未完成不可点击，上传用 XHR 报真实字节进度", () => {
    expect(wallpaperUploadPercent(0, 100)).toBe(0);
    expect(wallpaperUploadPercent(50, 100)).toBe(50);
    expect(wallpaperUploadPercent(999, 1000)).toBe(99);
    expect(wallpaperUploadPercent(1000, 1000)).toBe(99);
    expect(wallpaperUploadPercent(2000, 1000)).toBe(99);
    expect(wallpaperUploadPercent(0, 0)).toBeNull();
    expect(wallpaperUploadPercent(Number.NaN, 100)).toBeNull();

    const preparing = renderToStaticMarkup(createElement(WallpaperUploadTile, {
      upload: { key: "u1", name: "大视频.mp4", kind: "video", stage: "正在读取视频信息…", percent: null, poster: "" },
    }));
    expect(preparing).not.toContain("<button");
    expect(preparing).toContain("wall-thumb-uploading");
    expect(preparing).toContain("wall-spin");
    expect(preparing).toContain("is-indeterminate");
    expect(preparing).toContain("正在读取视频信息…");
    expect(preparing).toContain('role="progressbar"');
    expect(preparing).toContain('aria-busy="true"');

    const uploading = renderToStaticMarkup(createElement(WallpaperUploadTile, {
      upload: { key: "u2", name: "大视频.mp4", kind: "video", stage: "正在上传", percent: 42, poster: "data:image/webp;base64,AA" },
    }));
    expect(uploading).toContain("正在上传 42%");
    expect(uploading).toContain('aria-valuenow="42"');
    expect(uploading).toContain("width:42%");
    expect(uploading).toContain('src="data:image/webp;base64,AA"');

    const src = readFileSync(new URL("../src/shell/Appearance.tsx", import.meta.url), "utf8");
    expect(src).toContain("uploads.map(upload => <WallpaperUploadTile");
    expect(src).toContain("beginUpload(file.name");
    expect(src).toContain("setWalls(prev => [...prev, nextWall])");
    expect(src).toContain("endUpload(key)");
    const apiSrc = readFileSync(new URL("../src/api.ts", import.meta.url), "utf8");
    expect(apiSrc).toContain("new XMLHttpRequest()");
    expect(apiSrc).toContain("xhr.upload.onprogress");
    const appShell = readFileSync(new URL("../src/shell/AppShell.tsx", import.meta.url), "utf8");
    expect(appShell).toContain("const [walls, setWalls, uploads, setUploads] = useWallpapers();");
    const css = readFileSync(new URL("../src/shell/shell.css", import.meta.url), "utf8");
    expect(css).toContain(".wall-thumb-uploading");
    expect(css).toContain("@keyframes wall-upload-slide");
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

describe("外部壁纸仓库与删除按钮边界", () => {
  const walls = [{ id: "a1" }, { id: "b2" }];

  it("只有选中外部导入壁纸时 resolveActiveWall 才返回对象，内置壁纸返回 null", () => {
    expect(resolveActiveWall({ wallpaper: "art", customWallpaperId: "a1" }, walls)).toBeNull();
    expect(resolveActiveWall({ wallpaper: "local", customWallpaperId: "b2" }, walls)).toBe(walls[1]);
    expect(resolveActiveWall({ wallpaper: "local", customWallpaperId: "" }, walls)).toBe(walls[0]);
    expect(resolveActiveWall({ wallpaper: "local", customWallpaperId: "missing" }, walls)).toBe(walls[0]);
    expect(resolveActiveWall({ wallpaper: "local", customWallpaperId: "a1" }, [])).toBeNull();
  });

  it("删除当前外部壁纸后回退到剩余外部壁纸，删光回内置海边车站；删内置目标不变", () => {
    expect(wallpaperAfterRemoval({ wallpaper: "local", customWallpaperId: "a1" }, [walls[1]]))
      .toEqual({ wallpaper: "local", customWallpaperId: "b2" });
    expect(wallpaperAfterRemoval({ wallpaper: "local", customWallpaperId: "b2" }, []))
      .toEqual({ wallpaper: "art", customWallpaperId: "" });
    expect(wallpaperAfterRemoval({ wallpaper: "flow", customWallpaperId: "a1" }, walls))
      .toEqual({ wallpaper: "flow", customWallpaperId: "a1" });
  });

  it("源码契约：删除按钮只在 selectedCustom 非空时渲染，导入不再按 16/32/96MB 拒绝", () => {
    const src = readFileSync(new URL("../src/shell/Appearance.tsx", import.meta.url), "utf8");
    expect(src).toContain("{selectedCustom && <button className=\"wall-remove-btn\"");
    expect(src).not.toContain("移除我的壁纸");
    expect(src).not.toContain("customLimits");
    expect(src).not.toContain("customLimitLine");
    const wpSrc = readFileSync(new URL("../src/shell/wallpaper.ts", import.meta.url), "utf8");
    expect(wpSrc).not.toContain("customLimits");
  });

  it("静置赏壁纸秒数输入支持 0.1 秒精度与手动任意小数", () => {
    expect(parseWallZenDelayInput("0.1")).toBe(100);
    expect(parseWallZenDelayInput("0.3")).toBe(300);
    expect(parseWallZenDelayInput("1.5")).toBe(1500);
    expect(parseWallZenDelayInput("0.15")).toBe(150);
    expect(parseWallZenDelayInput("0")).toBeNull();
    expect(parseWallZenDelayInput("")).toBeNull();
    expect(parseWallZenDelayInput("abc")).toBeNull();
    expect(parseWallZenDelayInput("99")).toBe(60000);
    expect(normalizeWallZenDelayMs(50)).toBe(100);
    expect(normalizeWallZenDelayMs(0.1 as unknown as number, 1600)).toBe(100);
  });
});

describe("壁纸后台卸载进度与防连点契约", () => {
  const wid = "a".repeat(16);
  const baseJob = { id: "j1", wallpaper_id: wid, name: "大视频.mp4", progress: 0, stage: "准备中", error: null, error_code: null, created_at: 1, updated_at: 1 };

  it("进行中的任务才算活跃，百分比被夹在 0–100", () => {
    expect(isJobActive({ status: "queued" })).toBe(true);
    expect(isJobActive({ status: "running" })).toBe(true);
    expect(isJobActive({ status: "done" })).toBe(false);
    expect(isJobActive({ status: "error" })).toBe(false);
    expect(isJobActive(undefined)).toBe(false);
    expect(progressPercent({ progress: 42.6 })).toBe(43);
    expect(progressPercent({ progress: 140 })).toBe(100);
    expect(progressPercent({ progress: -3 })).toBe(0);
  });

  it("同一壁纸优先展示进行中的最新任务，网络抖动轮询退避有上限", () => {
    const done = { ...baseJob, id: "old", status: "done" as const, progress: 100, updated_at: 5 };
    const running = { ...baseJob, id: "cur", status: "running" as const, progress: 40, updated_at: 3 };
    const byWall = latestJobByWallpaper({ old: done, cur: running });
    expect(byWall[wid].id).toBe("cur");
    expect(jobHeadline(byWall[wid])).toBe("正在卸载壁纸");
    expect(jobHeadline({ ...done })).toBe("壁纸已卸载完成");
    expect(nextPollDelay(0)).toBe(280);
    expect(nextPollDelay(5)).toBeGreaterThan(nextPollDelay(1));
    expect(nextPollDelay(100)).toBe(2000);
  });

  it("UI 契约：缩略图进度条、同步引用锁防连点、可关闭后台继续弹窗与底部进度卡片齐全", () => {
    const hookSrc = readFileSync(new URL("../src/shell/WallpaperUninstall.tsx", import.meta.url), "utf8");
    const viewSrc = readFileSync(new URL("../src/shell/Appearance.tsx", import.meta.url), "utf8");
    expect(hookSrc).toContain("inFlightWalls.current.has(wid)");
    expect(hookSrc).toContain("转到后台继续（关闭窗口）");
    expect(hookSrc).toContain('className="wall-uninstall-dock"');
    expect(viewSrc).toContain('removeAttribute("src")');
    expect(viewSrc).toContain("wall-thumb-uninstall");
    expect(viewSrc).toContain("disabled={removingSelected}");
    expect(viewSrc).not.toContain("deleteWallpaper(");
  });
});
