import { useState } from "react";
import { useT } from "../i18n";

/** localStorage key 前缀（#140 实验功能折叠状态记忆） */
const PREFIX = "gga.experimental.";

function readOpen(key: string): boolean {
  try {
    return window.localStorage.getItem(PREFIX + key) === "open";
  } catch {
    return false;
  }
}

/** 实验功能折叠区（#140）：默认折叠、状态记忆到 localStorage，带「可能不稳定」说明。 */
export function ExperimentalSection({ storageKey, title, children }: {
  storageKey: string;
  title: string;
  children: React.ReactNode;
}) {
  const t = useT();
  const [open, setOpen] = useState(() => readOpen(storageKey));
  function toggle(next: boolean) {
    setOpen(next);
    try {
      window.localStorage.setItem(PREFIX + storageKey, next ? "open" : "closed");
    } catch { /* 无痕模式等存不进去就只用本次会话内状态 */ }
  }
  return (
    <details className="experimental card" open={open} onToggle={(e) => toggle((e.target as HTMLDetailsElement).open)}>
      <summary>
        <span className="experimental-badge">{t("实验功能")}</span>
        {" "}{title}
        <span className="muted small">{t("（可能不稳定，折叠着不代表不能用）")}</span>
      </summary>
      {children}
    </details>
  );
}
