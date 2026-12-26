/** 界面语言清单。id 写进本机存储（gga.locale.v1），flag 对应 Flag 组件里的旗标。 */
export const LOCALES = [
  { id: "zh", name: "简体中文", flag: "cn" },
  { id: "en", name: "English", flag: "us" },
  { id: "ja", name: "日本語", flag: "jp" },
  { id: "ko", name: "한국어", flag: "kr" },
  { id: "ru", name: "Русский", flag: "ru" },
  { id: "es", name: "Español", flag: "es" },
] as const;

export type Locale = typeof LOCALES[number]["id"];
export type FlagCode = typeof LOCALES[number]["flag"];

export const localeKey = "gga.locale.v1";

export function isLocale(value: unknown): value is Locale {
  return LOCALES.some(locale => locale.id === value);
}

/** 依次看系统语言列表；第一门在支持清单里的语言即界面语言，都不在清单里用英文。 */
export function detectLocale(languages: readonly string[] = []): Locale {
  for (const tag of languages) {
    const base = tag.toLowerCase().split(/[-_]/)[0];
    if (isLocale(base)) return base;
  }
  return "en";
}

type ReadStorage = Pick<Storage, "getItem">;
type WriteStorage = Pick<Storage, "setItem">;

export function readLocale(storage?: ReadStorage | null, languages?: readonly string[]): Locale {
  try {
    const saved = (storage ?? globalThis.localStorage)?.getItem(localeKey);
    if (isLocale(saved)) return saved;
  } catch { /* 本机存储不可用：按系统语言走，本次窗口内仍可切换 */ }
  const system = languages ?? (typeof navigator === "undefined" ? [] : navigator.languages ?? [navigator.language]);
  return detectLocale(system);
}

export function writeLocale(locale: Locale, storage?: WriteStorage | null) {
  try { (storage ?? globalThis.localStorage)?.setItem(localeKey, locale); }
  catch { /* 写不进去就只在本次窗口生效 */ }
}
