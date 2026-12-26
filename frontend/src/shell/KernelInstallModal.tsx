import { useEffect, useRef, useState } from "react";
import { api, subscribeEvents } from "../api";
import { useT } from "../i18n";
import type { AgentKernel, KernelSetupEvent } from "../types/api";

type Phase = "confirm" | "installing" | "login" | "done" | "failed";

/** 未安装内核的一键安装弹窗：确认 → 进度与安装日志 → 需要时引导登录 → 连接成功。 */
export function KernelInstallModal({ kernel, onClose, onConnected }: {
  kernel: AgentKernel;
  onClose: () => void;
  onConnected: (kernelId: string) => void | Promise<void>;
}) {
  const t = useT();
  const [phase, setPhase] = useState<Phase>("confirm");
  const [stage, setStage] = useState("");
  const [lines, setLines] = useState<string[]>([]);
  const [message, setMessage] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const logRef = useRef<HTMLDivElement>(null);
  // 事件订阅按内核建（语言切换随 t 重挂）；完成/重试经 ref 取本次渲染的最新函数（与 GameCoverCard 同一写法）。
  const latest = useRef({ finishOk: () => {}, retest: async () => {} });
  useEffect(() => { latest.current = { finishOk, retest }; });

  const canInstall = (kernel.install?.length ?? 0) > 0;
  const login = kernel.login;
  // 安装阶段码是数据标识，界面文字现取当前语言的版本。
  const stageLabel = (code: string) => ({
    install: t("安装内核"),
    test: t("连接测试"),
    login: t("登录"),
    done: t("完成"),
  } as Record<string, string>)[code] ?? "";

  function finishOk() {
    setPhase("done");
    setStage("done");
    setMessage(t("已安装并连接"));
    void onConnected(kernel.id);
  }

  async function retest() {
    setTesting(true);
    try {
      const r = await api.agentKernelTest(kernel.id);
      if (r.ok) { finishOk(); return; }
      if (r.login_required) {
        setPhase("login");
        setStage("login");
        setMessage(r.message || login?.hint || t("需要登录后继续"));
        return;
      }
      setPhase("failed");
      setMessage(r.message || t("连接测试失败"));
    } catch (error) {
      setPhase("failed");
      setMessage(String(error));
    } finally {
      setTesting(false);
    }
  }

  useEffect(() => {
    const stop = subscribeEvents((evt) => {
      if (evt.kind !== "agent_kernel" || evt.data.kernel !== kernel.id) return;
      const e: KernelSetupEvent = evt.data;
      if (e.stage === "install" || e.stage === "test" || e.stage === "login") setStage(e.stage);
      if (e.line) setLines(old => [...old.slice(-199), e.line as string]);
      if (e.message && e.stage !== "done") setMessage(e.message);
      if (e.stage === "done") {
        if (e.ok) {
          latest.current.finishOk();
        } else if (e.login_required) {
          setPhase("login");
          setStage("login");
          setMessage(e.message || kernel.login?.hint || t("需要登录后继续"));
        } else {
          setPhase("failed");
          setMessage(e.message || t("安装失败"));
        }
      } else if (e.stage === "login" && e.status === "done") {
        setLoginBusy(false);
        void latest.current.retest();
      } else if (e.stage === "login" && e.status === "failed") {
        setLoginBusy(false);
        setMessage(e.message || t("登录没有完成，请重试"));
      }
    }, () => undefined);
    return stop;
  }, [kernel.id, kernel.login?.hint, t]);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines]);

  async function startInstall() {
    setPhase("installing");
    setStage("install");
    setLines([]);
    setMessage("");
    try {
      const r = await api.agentKernelInstall(kernel.id);
      if (!r.started && r.running) setMessage(t("该内核正在处理中，等待进度…"));
    } catch (error) {
      setPhase("failed");
      setMessage(String(error));
    }
  }

  async function startLogin() {
    setLoginBusy(true);
    setMessage(login?.hint || "");
    try {
      const r = await api.agentKernelLogin(kernel.id);
      if (r.manual) {
        setLoginBusy(false);
        setMessage(r.hint || login?.hint || t("请按说明登录后重试"));
      }
    } catch (error) {
      setLoginBusy(false);
      setMessage(String(error));
    }
  }

  const busy = phase === "installing";
  return <div className="kernel-modal-mask" onClick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}>
    <div className="kernel-modal" role="dialog" aria-modal="true"
      aria-label={t("安装并连接 {title}", { title: kernel.title })}>
      <div className="kernel-modal-head">
        <strong>{t("安装并连接 {title}", { title: kernel.title })}</strong>
        <button aria-label={t("关闭")} disabled={busy} onClick={onClose}>×</button>
      </div>
      {phase === "confirm" && <div className="kernel-modal-body">
        <p>{t("是否自动安装并连接 {title}？", { title: kernel.title })}</p>
        {canInstall
          ? <ul className="kernel-modal-cmds">{kernel.install.map((argv, i) => <li key={i}><code>{argv.join(" ")}</code></li>)}</ul>
          : <p className="muted">{kernel.install_hint || t("这个内核没有一键安装命令，需要手动安装。")}</p>}
        {login?.hint && <p className="muted">{t("登录方式：{hint}", { hint: login.hint })}</p>}
        <div className="kernel-modal-actions">
          <button onClick={onClose}>{t("取消")}</button>
          {canInstall
            ? <button className="primary" onClick={() => void startInstall()}>{t("自动安装并连接")}</button>
            : <button className="primary" disabled={testing} onClick={() => void retest()}>{testing ? t("测试中…") : t("检查连接")}</button>}
        </div>
      </div>}
      {phase !== "confirm" && <div className="kernel-modal-body">
        <div className="kernel-modal-stage" role="status">
          {phase === "done" ? t("完成") : phase === "login" ? t("等待登录") : phase === "failed"
            ? t("未完成")
            : t("阶段：{stage}", { stage: stageLabel(stage) || t("准备中") })}
        </div>
        <progress aria-label={t("安装进度")} max={1} value={phase === "done" ? 1 : undefined} />
        {message && <p className="kernel-modal-msg" role="status">{message}</p>}
        {phase === "login" && <div className="kernel-modal-login">
          {login?.hint && <p>{login.hint}</p>}
          <div className="kernel-modal-actions">
            {login?.command?.length ? <button className="primary" disabled={loginBusy} onClick={() => void startLogin()}>
              {loginBusy ? t("等待登录完成…") : t("打开登录")}
            </button> : null}
            <button disabled={testing || loginBusy} onClick={() => void retest()}>
              {testing ? t("测试中…") : t("我已登录，重试连接")}
            </button>
          </div>
        </div>}
        {phase === "failed" && <div className="kernel-modal-actions">
          <button onClick={onClose}>{t("关闭")}</button>
          {canInstall && <button className="primary" onClick={() => void startInstall()}>{t("重试")}</button>}
        </div>}
        {phase === "done" && <div className="kernel-modal-actions">
          <button className="primary" onClick={onClose}>{t("开始使用")}</button>
        </div>}
        <div className="kernel-modal-log" ref={logRef} aria-label={t("安装日志")}>
          {lines.length ? lines.map((line, i) => <div key={i}>{line}</div>) : <span className="muted">{t("（暂无日志）")}</span>}
        </div>
      </div>}
    </div>
  </div>;
}
