import { renderToStaticMarkup as render } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Flag } from "../src/i18n/Flag";
import { LanguageMenu } from "../src/i18n/LanguageMenu";
import {
  format, richSegments, tZh, translatorFor,
} from "../src/i18n";
import { catalogs } from "../src/i18n/catalogs";
import { LOCALES, detectLocale, isLocale, localeKey, readLocale, writeLocale } from "../src/i18n/locales";
import { fileURLToPath } from "node:url";
import { scan } from "../scripts/i18n-scan.mjs";

const SRC_ROOT = fileURLToPath(new URL("../src", import.meta.url));
const PLACEHOLDER = /\{(\w+)\}/g;
const placeholdersOf = (text: string) =>
  [...new Set([...text.matchAll(PLACEHOLDER)].map(m => m[1]))].sort();

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("语言清单与探测", () => {
  it("六种语言各有 id、名称与旗标，id 判定区分语言且不支持未知值", () => {
    expect(LOCALES.map(l => l.id)).toEqual(["zh", "en", "ja", "ko", "ru", "es"]);
    for (const locale of LOCALES) expect(isLocale(locale.id)).toBe(true);
    expect(isLocale("fr")).toBe(false);
    expect(isLocale("EN")).toBe(false);
  });
  it("按系统语言列表依次匹配；全不支持时回落英文", () => {
    expect(detectLocale(["zh-TW", "en"])).toBe("zh");
    expect(detectLocale(["ja-JP"])).toBe("ja");
    expect(detectLocale(["ko", "en"])).toBe("ko");
    expect(detectLocale(["ru_RU"])).toBe("ru");
    expect(detectLocale(["es-MX"])).toBe("es");
    expect(detectLocale(["en-US", "ja"])).toBe("en");
    expect(detectLocale(["fr-FR", "de-DE"])).toBe("en");
    expect(detectLocale([])).toBe("en");
  });
});

describe("语言的选择与保存", () => {
  it("已保存的语言优先，坏值忽略并按系统语言探测", () => {
    const store = (saved: string | null) => ({ getItem: () => saved }) as Storage;
    expect(readLocale(store("ja"))).toBe("ja");
    expect(readLocale(store("fr"), ["en"])).toBe("en");
    expect(readLocale(store(null), ["ru"])).toBe("ru");
    expect(readLocale(store(null), ["ja"])).toBe("ja");
  });
  it("存储不可用时按系统语言走，不抛错", () => {
    const broken = { getItem: () => { throw new Error("deny"); }, setItem: () => { throw new Error("deny"); } } as unknown as Storage;
    expect(readLocale(broken, ["ko"])).toBe("ko");
    expect(() => writeLocale("es", broken)).not.toThrow();
  });
  it("写回语言到存储；无存储时静默", () => {
    const set = vi.fn();
    writeLocale("ru", { setItem: set } as unknown as Storage);
    expect(set).toHaveBeenCalledWith(localeKey, "ru");
  });
});

describe("翻译与插值", () => {
  it("中文键原样返回；占位符替换，未传的原样保留", () => {
    expect(tZh("已清理 {count} 项", { count: 3 })).toBe("已清理 3 项");
    expect(tZh("重试 {name}", {})).toBe("重试 {name}");
    expect(tZh("纯文本")).toBe("纯文本");
    expect(format("{a}{b}", { a: 1 })).toBe("1{b}");
  });
  it("译文表命中键则翻译，查不到回落中文键", () => {
    const t = translatorFor("en");
    // 空表/缺键时回落中文原文，不出现空白
    expect(t("确定不存在的键")).toBe("确定不存在的键");
    for (const [id, dict] of Object.entries(catalogs)) {
      if (!Object.keys(dict).length) continue; // 文案表还没生成时不空跑
      expect(dict["游戏库"], `${id} 缺「游戏库」键`).toBeTruthy();
    }
  });
  it("已填的语言里键集合一致", () => {
    const filled = Object.entries(catalogs).filter(([, dict]) => Object.keys(dict).length > 0);
    if (!filled.length) return; // 文案表还没生成时不空跑
    const size = Object.keys(filled[0][1]).length;
    expect(size).toBeGreaterThan(0);
    for (const [id, dict] of filled) expect(Object.keys(dict).length, `${id} 键数不一致`).toBe(size);
  });
});

describe("富文本片段", () => {
  it("按 <b> 标签切段；未闭合的不当标签", () => {
    expect(richSegments("普通文本")).toEqual([{ text: "普通文本", bold: false }]);
    expect(richSegments("前<b>粗</b>后")).toEqual([
      { text: "前", bold: false }, { text: "粗", bold: true }, { text: "后", bold: false },
    ]);
    expect(richSegments("没有闭合 <b>标签")).toEqual([{ text: "没有闭合 <b>标签", bold: false }]);
  });
});

describe("旗标与切换菜单", () => {
  it("每面旗标都渲染 svg，且带 aria-hidden", () => {
    for (const locale of LOCALES) {
      const html = render(<Flag code={locale.flag} />);
      expect(html).toContain("<svg");
      expect(html).toContain('aria-hidden="true"');
    }
  });
  it("菜单按钮显示当前语言旗标；未包 Provider 时回落中文上下文", () => {
    const html = render(<LanguageMenu />);
    expect(html).toContain("<svg");
    expect(html).toContain("aria-haspopup");
  });
});

describe("多语言硬门禁", () => {
  const out = scan(SRC_ROOT);
  const dynamicKeyValues = [
    // t(page)/t(item)/t(key)/t(name) 的取值范围：页面 id、任务筛选项、内置壁纸名
    "Agent", "游戏库", "获取游戏", "解压", "翻译工坊", "存储与清理", "设置",
    "全部", "进行中", "需处理", "已结束",
    "海边车站", "极光夜幕", "星湖月夜", "樱雨黄昏", "林间晨光", "霓虹夜城", "素纸山岚",
  ];
  it("源码不再有未包 t() 的中文界面文案，也没有漏传 t 的调用", () => {
    expect(out.untranslated, out.untranslated.map(u => `${u.file}:${u.line} ${u.text}`).join("\n")).toEqual([]);
    expect(out.missingT).toEqual([]);
  });
  it("动态键取值在已填文案表里存在且不是中文原文（Agent 品牌词除外）", () => {
    for (const [id, dict] of Object.entries(catalogs)) {
      if (!Object.keys(dict).length) continue;
      for (const value of dynamicKeyValues) {
        if (value === "Agent") continue; // 品牌词各语言同形，回落即正确
        expect(dict[value], `${id} 缺动态键取值「${value}」`).toBeTruthy();
        expect(dict[value], `${id} 动态键未翻译：${value}`).not.toBe(value);
      }
    }
  });
  it("已填文案表覆盖全部扫描键且占位符一致", () => {
    const filled = Object.entries(catalogs).filter(([, dict]) => Object.keys(dict).length > 0);
    for (const [id, dict] of filled) {
      const missingKeys = out.keys.filter(k => !(k.key in dict));
      expect(missingKeys.map(k => k.key), `${id} 缺 ${missingKeys.length} 个键`).toEqual([]);
      const badPh = out.keys.filter(k => k.key in dict
        && placeholdersOf(dict[k.key]).join(",") !== k.placeholders.join(","));
      expect(badPh.map(k => `${k.key} → ${dict[k.key]}`), `${id} 占位符不一致`).toEqual([]);
      const emptyValue = out.keys.filter(k => k.key in dict && !dict[k.key].trim());
      expect(emptyValue.map(k => k.key), `${id} 有空译文`).toEqual([]);
    }
  });
  it("动态键取值在已填文案表里不是中文原文（页面名等已真实翻译）", () => {
    for (const [id, dict] of Object.entries(catalogs)) {
      if (!Object.keys(dict).length) continue;
      const untranslatedDynamic = dynamicKeyValues.filter(value => id !== "zh" && dict[value] === value);
      expect(untranslatedDynamic, `${id} 动态键未翻译：${untranslatedDynamic.join("、")}`).toEqual([]);
    }
  });
});
