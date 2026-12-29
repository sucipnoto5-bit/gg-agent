import { useEffect, useState } from "react";
import { useT } from "../i18n";
import type { SidecarStatus } from "../types/api";

/** #186 启动 Splash：三阶段进度（连接侧车→环境就绪→进入主界面）。
 * 连上后自动淡出；未连上时只盖住画面，不挡重试操作。 */
export function SplashOverlay({ connected, booted, status }: {
  connected: boolean;
  booted: boolean;
  status: SidecarStatus | null;
}) {
  const t = useT();
  const [fading, setFading] = useState(false);
  const [gone, setGone] = useState(false);

  useEffect(() => {
    if (!connected || !booted) return;
    const fade = window.setTimeout(() => setFading(true), 300);
    const done = window.setTimeout(() => setGone(true), 900);
    return () => { window.clearTimeout(fade); window.clearTimeout(done); };
  }, [connected, booted]);

  if (gone) return null;
  // 阶段：1 连接本地服务（checking）；2 环境就绪（booted+status 到）；3 进入主界面（connected）
  const stage = !booted ? 1 : status ? 2 : 1;
  const steps = [
    { label: t("正在连接本地服务…"), done: stage >= 2 },
    { label: t("环境自检…"), done: stage >= 3 || (stage === 2 && connected) },
    { label: t("准备就绪"), done: stage >= 3 && connected },
  ];
  return (
    <div className={`splash-overlay${fading ? " splash-fade" : ""}`} aria-live="polite">
      <div className="splash-mark"><img src="/mark.svg" alt="GGA" width="72" height="72" /></div>
      <strong className="splash-word">GGA</strong>
      <ol className="splash-steps">
        {steps.map((s, i) => (
          <li key={i} data-done={s.done ? "1" : "0"}>
            <span className="splash-dot" aria-hidden="true">{s.done ? "✓" : i + 1}</span>
            {s.label}
          </li>
        ))}
      </ol>
    </div>
  );
}

const FIRST_RUN_KEY = "gga.firstRunDone";

/** #186 首次三步引导：环境自检→选渠道→完成。完成或跳过都写 localStorage。 */
export function FirstRunGuide({ connected, onNavigate }: {
  connected: boolean;
  onNavigate: (page: string) => void;
}) {
  const t = useT();
  const [step, setStep] = useState(() => {
    try { return localStorage.getItem(FIRST_RUN_KEY) ? -1 : 0; } catch { return -1; }
  });
  if (step < 0) return null;
  const finish = (page?: string) => {
    try { localStorage.setItem(FIRST_RUN_KEY, "1"); } catch { /* 隐私模式写不进也不挡 */ }
    setStep(-1);
    if (page) onNavigate(page);
  };
  return (
    <div className="guide-overlay" role="dialog" aria-label={t("新手引导")}>
      <div className="guide-card">
        {step === 0 && <>
          <h2>{t("欢迎使用 GGA")}</h2>
          <p>{t("先看看环境准备好了没有：")}</p>
          <ul className="guide-checks">
            <li data-ok={connected ? "1" : "0"}>{connected ? t("本地服务已连接") : t("本地服务未连接（稍后会自动重连）")}</li>
          </ul>
          <div className="guide-actions">
            <button className="primary" onClick={() => setStep(1)}>{t("下一步")}</button>
            <button onClick={() => finish()}>{t("跳过引导")}</button>
          </div>
        </>}
        {step === 1 && <>
          <h2>{t("选一个渠道开始")}</h2>
          <p>{t("把网盘分享链接贴进「获取游戏」就能下载转存。")}</p>
          <div className="guide-actions">
            <button className="primary" onClick={() => { setStep(2); onNavigate("获取游戏"); /* i18n:ignore 页面 id */ }}>{t("去获取游戏")}</button>
            <button onClick={() => finish()}>{t("稍后再说")}</button>
          </div>
        </>}
        {step === 2 && <>
          <h2>{t("一切就绪")}</h2>
          <p>{t("解压、翻译、入库都在侧栏。有问题看「设置」里的诊断信息。")}</p>
          <div className="guide-actions">
            <button className="primary" onClick={() => finish()}>{t("开始使用")}</button>
          </div>
        </>}
      </div>
    </div>
  );
}
