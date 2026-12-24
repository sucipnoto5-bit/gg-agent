import { describe, expect, it } from "vitest";
import {
  builtinWallpapers, classifyWallpaperFile, findWeFile, parseWeProject,
} from "../src/shell/wallpaper";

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
});
