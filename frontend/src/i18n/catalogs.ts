import type { Locale } from "./locales";
import { en } from "./messages/en";
import { es } from "./messages/es";
import { ja } from "./messages/ja";
import { ko } from "./messages/ko";
import { ru } from "./messages/ru";

/** 文案表：键是界面上的中文原文。 */
export type Messages = Record<string, string>;

/** 各语言文案表。中文不列——键本身就是中文，查不到的键原样回落。 */
export const catalogs: Partial<Record<Locale, Messages>> = { en, ja, ko, ru, es };
