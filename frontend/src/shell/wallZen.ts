import { useEffect, useRef, useState } from "react";

// 「静置赏壁纸」：鼠标停在卡片、按钮之外的透明/留白区域达到设定时间后，
// 前景平滑虚化消失、壁纸恢复清晰；鼠标一动（或点击/按键/滚轮）立即还原。

// 命中这些元素说明鼠标在有内容或交互控件的上方，不算「透明区域」。
export const ZEN_BLOCK_SELECTOR = [
  "a", "button", "input", "textarea", "select", "summary", "label",
  "[role='button']", "[contenteditable='true']",
  ".card", ".horizon", ".agent-body", ".agent-composer",
  ".rail", ".bar", ".status-line",
  "dialog", ".panel-backdrop", ".file-picker", ".nav-custom",
  ".search-bar", ".workspace-list", ".gga-translate-fab", ".gga-translate", "[data-zen-block]",
].join(", ");

export interface ClosestTarget {
  closest: (selector: string) => unknown;
}

// 鼠标光学传感器静置时常有 1~3px 的微漂移；位移小于阈值不算活动，
// 否则鼠标根本静不下来，计时器会被无限重置。超过阈值才重置计时并退出 zen。
export const ZEN_MOVE_EPSILON = 4;
export const ZEN_SCROLLBAR_GUTTER = 14;

export function isSignificantMove(dx: number, dy: number): boolean {
  return Math.hypot(dx, dy) >= ZEN_MOVE_EPSILON;
}

export function isZenRestTarget(
  target: ClosestTarget | null | undefined,
  clientX: number,
  viewportWidth?: number,
): boolean {
  if (!target || typeof target.closest !== "function") return false;
  // 右侧 14px 留给滚动条：在滚动条上静置是想滚动或拖滚动条，不进入赏壁纸。
  if (viewportWidth !== undefined && clientX > viewportWidth - ZEN_SCROLLBAR_GUTTER) return false;
  return target.closest(ZEN_BLOCK_SELECTOR) === null;
}

export function useWallpaperZen(enabled: boolean, delayMs: number, blocked: boolean): boolean {
  const [zen, setZen] = useState(false);
  const zenRef = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const last = useRef<{ x: number; y: number } | null>(null);

  // 同步到 <html>：悬浮译文球/译文窗等挂在 .workbench 之外的浮层也能一起隐去。
  useEffect(() => {
    document.documentElement.dataset.zen = zen ? "on" : "off";
    return () => { delete document.documentElement.dataset.zen; };
  }, [zen]);

  useEffect(() => {
    const active = enabled && !blocked;
    const clearTimer = () => {
      if (timer.current !== null) { clearTimeout(timer.current); timer.current = null; }
    };
    const exit = () => {
      clearTimer();
      if (zenRef.current) { zenRef.current = false; setZen(false); }
    };
    const canEnterAt = (x: number, y: number, fallback?: EventTarget | null) => {
      if (!active || document.hidden || document.querySelector("dialog[open]")) return false;
      const hit = document.elementFromPoint(x, y) ?? (fallback as Element | null);
      return isZenRestTarget(hit as unknown as ClosestTarget | null, x, window.innerWidth);
    };
    const schedule = (x: number, y: number, fallback?: EventTarget | null) => {
      clearTimer();
      if (!canEnterAt(x, y, fallback)) return;
      timer.current = setTimeout(() => {
        timer.current = null;
        // 到点时二次确认：期间若弹出对话框或鼠标底下出现了卡片则不进入。
        if (canEnterAt(x, y)) { zenRef.current = true; setZen(true); }
      }, delayMs);
    };

    if (!active) { exit(); return; }

    const onMove = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      const prev = last.current;
      if (prev && !isSignificantMove(e.clientX - prev.x, e.clientY - prev.y)) return;
      last.current = { x: e.clientX, y: e.clientY };
      exit();
      schedule(e.clientX, e.clientY, e.target);
    };
    const onActivity = () => exit();
    const onVisibility = () => { if (document.hidden) exit(); };

    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerdown", onActivity, { passive: true });
    window.addEventListener("keydown", onActivity);
    window.addEventListener("wheel", onActivity, { passive: true });
    window.addEventListener("blur", onActivity);
    document.addEventListener("visibilitychange", onVisibility);
    document.documentElement.addEventListener("mouseleave", onActivity);
    return () => {
      clearTimer();
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerdown", onActivity);
      window.removeEventListener("keydown", onActivity);
      window.removeEventListener("wheel", onActivity);
      window.removeEventListener("blur", onActivity);
      document.removeEventListener("visibilitychange", onVisibility);
      document.documentElement.removeEventListener("mouseleave", onActivity);
    };
  }, [enabled, delayMs, blocked]);

  return zen;
}
