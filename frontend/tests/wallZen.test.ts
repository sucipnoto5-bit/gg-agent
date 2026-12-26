import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { defaults, readPreferences } from "../src/shell/model";
import { isSignificantMove, isZenRestTarget, ZEN_BLOCK_SELECTOR } from "../src/shell/wallZen";

function fakeTarget(tag: string, classes: string[] = []) {
  return {
    closest: (selector: string) => {
      const groups = selector.split(", ");
      for (const sel of groups) {
        if (sel === tag) return { tag, classes };
        if (sel.startsWith(".") && classes.includes(sel.slice(1))) return { tag, classes };
      }
      return null;
    },
  };
}

describe("静置赏壁纸（wallZen）", () => {
  it("鼠标在卡片/按钮/侧栏/顶栏上不触发，在布局留白与间隙容器上触发", () => {
    expect(isZenRestTarget(fakeTarget("button"), 300, 1440)).toBe(false);
    expect(isZenRestTarget(fakeTarget("div", ["card"]), 300, 1440)).toBe(false);
    expect(isZenRestTarget(fakeTarget("nav", ["rail"]), 300, 1440)).toBe(false);
    expect(isZenRestTarget(fakeTarget("header", ["bar"]), 300, 1440)).toBe(false);
    expect(isZenRestTarget(fakeTarget("input"), 300, 1440)).toBe(false);
    // 卡片之间的 margin 间隙、stage / stage-inner 留白：命中容器本身，不在排除清单里
    expect(isZenRestTarget(fakeTarget("main", ["stage"]), 700, 1440)).toBe(true);
    expect(isZenRestTarget(fakeTarget("div", ["stage-inner"]), 700, 1440)).toBe(true);
    expect(isZenRestTarget(null, 700, 1440)).toBe(false);
    expect(ZEN_BLOCK_SELECTOR).toContain(".agent-composer");
  });

  it("右侧滚动条带内不触发", () => {
    expect(isZenRestTarget(fakeTarget("main", ["stage"]), 1435, 1440)).toBe(false);
    expect(isZenRestTarget(fakeTarget("main", ["stage"]), 1420, 1440)).toBe(true);
  });

  it("抗鼠标微抖：位移小于 4px 不算活动，正常移动立即算活动", () => {
    expect(isSignificantMove(1, -1)).toBe(false);
    expect(isSignificantMove(2, 2)).toBe(false);
    expect(isSignificantMove(4, 0)).toBe(true);
    expect(isSignificantMove(3, 4)).toBe(true);
  });

  it("偏好默认开启 1.6 秒，支持关闭与延迟范围夹取", () => {
    expect(defaults.wallZen).toBe(true);
    expect(defaults.wallZenDelay).toBe(1600);
    const prev = (globalThis as Record<string, unknown>).localStorage;
    const stub = (v: unknown) => ({
      getItem: (k: string) => (k === "gga.wallpaper.opacityV2" ? "1" : JSON.stringify(v)),
      setItem: () => {},
    });
    try {
      (globalThis as Record<string, unknown>).localStorage = stub({ wallZen: false, wallZenDelay: 2500 });
      expect(readPreferences().wallZen).toBe(false);
      expect(readPreferences().wallZenDelay).toBe(2500);
      (globalThis as Record<string, unknown>).localStorage = stub({ wallZenDelay: 50 });
      expect(readPreferences().wallZenDelay).toBe(100);
      (globalThis as Record<string, unknown>).localStorage = stub({ wallZenDelay: 100 });
      expect(readPreferences().wallZenDelay).toBe(100); // 0.1 秒
      (globalThis as Record<string, unknown>).localStorage = stub({ wallZenDelay: 99999 });
      expect(readPreferences().wallZenDelay).toBe(60000);
    } finally {
      if (prev === undefined) delete (globalThis as Record<string, unknown>).localStorage;
      else (globalThis as Record<string, unknown>).localStorage = prev;
    }
  });

  it("CSS 契约：zen 态前景虚化淡出、壁纸去模糊且压暗减轻、reduced-motion 降级", () => {
    const css = readFileSync(new URL("../src/shell/shell.css", import.meta.url), "utf8");
    expect(css).toContain(".workbench[data-zen=on] .stage-inner");
    expect(css).toContain(".workbench[data-zen=on] .wallpaper");
    expect(css).toContain("filter: blur(0px)");
    expect(css).toContain("calc(var(--bg-dim) * .18)");
    expect(css).toContain("[data-motion=reduced] .workbench[data-zen=on]");
  });
});

describe("低调隐私模式（伪装为日常界面）", () => {
  it("不再渲染大字宣告卡片与顶栏「隐私模式」字样，且保留毛玻璃变量", () => {
    const shell = readFileSync(new URL("../src/shell/AppShell.tsx", import.meta.url), "utf8");
    const collection = readFileSync(new URL("../src/shell/Collection.tsx", import.meta.url), "utf8");
    const tokens = readFileSync(new URL("../src/styles/tokens.css", import.meta.url), "utf8");
    expect(shell).not.toContain("隐私模式已开启");
    expect(shell).not.toContain('privacy ? "隐私模式" : page');
    expect(collection).not.toContain("隐私模式已开启");
    expect(tokens).not.toMatch(/data-privacy="on"[^}]*--glass-alpha:\s*1/);
  });
});
