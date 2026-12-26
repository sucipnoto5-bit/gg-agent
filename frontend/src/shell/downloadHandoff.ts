import { tZh, type T } from "../i18n";

const sakugalOrigin = "https://game.sakugal.one";

/** This site's listing and confirmation pages are HTML, not archive URLs. */
export function downloadHandoffUrl(text: string): string | null {
  const input = text.trim();
  if (!input || /\s/.test(input)) return null;
  try {
    const url = new URL(input);
    if (url.origin !== sakugalOrigin || url.username || url.password) return null;
    if (/^\/game\/[0-9]+\/?$/.test(url.pathname)) {
      url.search = "?tab=download";
    } else if (url.pathname !== "/action/direct-download") {
      return null;
    }
    url.hash = "";
    return url.href;
  } catch {
    return null;
  }
}

export async function openDownloadHandoff(url: string, t: T = tZh): Promise<void> {
  const target = downloadHandoffUrl(url);
  if (!target) throw new Error(t("不是受支持的下载页面"));
  if ("__TAURI_INTERNALS__" in window) {
    const { open } = await import("@tauri-apps/plugin-shell");
    await open(target);
  } else {
    window.open(target, "_blank", "noopener,noreferrer");
  }
}
