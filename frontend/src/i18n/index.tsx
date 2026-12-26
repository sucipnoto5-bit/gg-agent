import {
  createContext, Fragment, useCallback, useContext, useEffect, useMemo, useState, type ReactNode,
} from "react";
import { setApiTranslator } from "../api";
import { catalogs } from "./catalogs";
import { localeKey, readLocale, writeLocale, type Locale } from "./locales";

export { LOCALES } from "./locales";
export type { Locale } from "./locales";

export type Params = Record<string, string | number | boolean | null | undefined>;

/** 翻译函数：键是中文原文，params 替换文案里的 {name} 占位符。 */
export type T = (key: string, params?: Params) => string;

/** 占位符替换。没传的占位符原样保留，界面上能直接看出哪里漏传了。 */
export function format(template: string, params?: Params): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (raw, name: string) => (
    name in params && params[name] !== undefined && params[name] !== null ? String(params[name]) : raw
  ));
}

/** 中文：键本身就是文案。纯函数模块用它当默认翻译器，组件里由 useT() 给出当前语言的版本。 */
export const tZh: T = (key, params) => format(key, params);

export function translatorFor(locale: Locale): T {
  const dict = catalogs[locale];
  return (key, params) => format(
    dict && Object.prototype.hasOwnProperty.call(dict, key) && dict[key] ? dict[key] : key,
    params,
  );
}

type I18nValue = { locale: Locale; t: T; setLocale: (locale: Locale) => void };

// 没有 Provider 时回落到中文：单测直接渲染组件、调用纯函数，拿到的仍是原文
const I18nContext = createContext<I18nValue>({ locale: "zh", t: tZh, setLocale: () => undefined });

/** 当前语言和切换函数；只要译文时用 useT。 */
export function useI18n(): I18nValue {
  return useContext(I18nContext);
}

export function useT(): T {
  return useContext(I18nContext).t;
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(readLocale);
  useEffect(() => {
    if (typeof document !== "undefined") document.documentElement.lang = locale === "zh" ? "zh-CN" : locale;
  }, [locale]);
  // api 层的错误消息在构造时定语言：语言一变就换注入的翻译器（含首挂载）
  useEffect(() => {
    setApiTranslator(translatorFor(locale));
    return () => setApiTranslator(key => key);
  }, [locale]);
  // 独立助手窗口等其它窗口里改了语言，这边跟着切
  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key === localeKey) setLocaleState(readLocale());
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  const setLocale = useCallback((next: Locale) => {
    setLocaleState(next);
    writeLocale(next);
  }, []);
  const value = useMemo<I18nValue>(
    () => ({ locale, t: translatorFor(locale), setLocale }),
    [locale, setLocale],
  );
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

/**
 * 译文里可以带 <b>…</b> 表示强调（一句话保持完整，不按标签拆成几条）。
 * 按标签切开渲染成 <strong>，不走 innerHTML；没闭合的标签不当标签处理。
 */
export function richSegments(text: string): Array<{ text: string; bold: boolean }> {
  const out: Array<{ text: string; bold: boolean }> = [];
  for (const part of text.split(/(<b>.*?<\/b>)/)) {
    if (!part) continue;
    const bold = part.startsWith("<b>") && part.endsWith("</b>");
    out.push(bold ? { text: part.slice(3, -4), bold: true } : { text: part, bold: false });
  }
  return out;
}

export function Rich({ t, k, params }: { t: T; k: string; params?: Params }) {
  return <>{richSegments(t(k, params)).map((segment, i) => (segment.bold
    ? <strong key={i}>{segment.text}</strong>
    : <Fragment key={i}>{segment.text}</Fragment>))}</>;
}
