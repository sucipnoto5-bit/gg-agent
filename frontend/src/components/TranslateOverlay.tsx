import { useEffect, useState } from "react";
import { SidecarError, errorText, request, subscribeEvents } from "../api";
import { tZh, useT, type T } from "../i18n";
import { clipboardErrorText } from "../shell/model";
import "./TranslateOverlay.css";

interface Backend {
  kind: string;
  enabled: boolean;
  base_url: string;
  model: string;
  priority: number;
  has_key: boolean;
  unofficial: boolean;
}

interface TranslateOut {
  text: string;
  translation: string;
  backend: string;
  cached: boolean;
  source?: string;
}

/** 侧车 clipboard_status()/start()/stop() 的返回形状（server.py clipboard_status）。 */
interface ClipStatus {
  running: boolean;
  available: boolean;
  queued: number;
  skipped_total: number;
  dropped_total: number;
  last_skip_reason: string;
  backend_scope: string;
  detail: string;
}

function kindLabel(kind: string, t: T = tZh): string {
  return {
    ollama: t("Ollama 本地模型"),
    openai_compatible: t("OpenAI 兼容 API（自备 key）"),
    microsoft_free: t("微软免费（非官方）"),
    google_free: t("谷歌免费（非官方）"),
  }[kind] ?? kind;
}

/** 悬浮译文窗（#36 内置翻译层）：原文+译文、后端切换、字号/透明度、
 * 手动输入、剪贴板开关。SSE translate 事件实时更新（Luna/剪贴板来源）。
 * Tauri 置顶窗口待 Windows 真机，本组件先以页面悬浮层形态落地。 */
export function TranslateOverlay() {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [backends, setBackends] = useState<Backend[]>([]);
  const [note, setNote] = useState("");
  const [current, setCurrent] = useState<TranslateOut | null>(null);
  const [manual, setManual] = useState("");
  const [error, setError] = useState("");
  const [fontSize, setFontSize] = useState(18);
  const [opacity, setOpacity] = useState(0.92);
  const [clipboardOn, setClipboardOn] = useState(false);
  const [clipScope, setClipScope] = useState("");
  const [pendingCloud, setPendingCloud] = useState<string[] | null>(null);
  const [apiKey, setApiKey] = useState("");

  // 剪贴板错误：后端已是人话的直接显示（不叠 [code]），其余走 errorText。
  function clipboardError(e: unknown): string {
    if (e instanceof SidecarError) return clipboardErrorText(e.code, e.message) ?? errorText(e);
    return errorText(e);
  }

  async function loadBackends() {
    try {
      const data = await request<{
        backends: Backend[]; note: string; clipboard?: ClipStatus;
      }>("GET", "/api/translate/backends");
      setBackends(data.backends);
      setNote(data.note);
      if (data.clipboard) {
        // 监听本来就在跑时，重开悬浮窗要显示成「关」的真实状态
        setClipboardOn(data.clipboard.running);
        setClipScope(data.clipboard.backend_scope);
      }
    } catch (e) {
      setError(errorText(e));
    }
  }

  useEffect(() => subscribeEvents((e) => {
    const ev = e as unknown as { kind: string; data: TranslateOut };
    if (ev.kind === "translate") setCurrent(ev.data);
  }, () => {}), []);

  async function save(next: Backend[], withKey = false) {
    try {
      const data = await request<{ backends: Backend[]; clipboard?: ClipStatus }>(
        "POST", "/api/translate/backends", {
          backends: next.map((b) => ({
            ...b,
            ...(withKey && b.kind === "openai_compatible" && apiKey ? { api_key: apiKey } : {}),
          })),
        });
      setBackends(data.backends);
      if (withKey) setApiKey("");
      // 后端组合变了：按钮状态对齐真实监听，旧确认条作废（要开就重新确认）
      setPendingCloud(null);
      if (data.clipboard) {
        setClipboardOn(data.clipboard.running);
        setClipScope(data.clipboard.backend_scope);
      }
      setError("");
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function translateManual() {
    try {
      const out = await request<TranslateOut>("POST", "/api/translate", { text: manual });
      setCurrent(out);
      setError("");
    } catch (e) {
      setError(clipboardError(e));
    }
  }

  // 开剪贴板：链里有云后端时后端回 409 clipboard_cloud_confirm_required，
  // 这时亮出确认条（列出会外发的后端），只有点「确认并开启」才带 confirm=true 重发。
  // 不记住确认：每次从关到开都要重新确认。
  async function startClipboard(confirm = false) {
    try {
      const st = await request<ClipStatus>(
        "POST", "/api/translate/clipboard/start", confirm ? { confirm: true } : {});
      setClipboardOn(st.running);
      setClipScope(st.backend_scope || "");
      setPendingCloud(null);
      setError("");
      if (!st.running) setError(st.detail || t("剪贴板监听没起来"));
    } catch (e) {
      if (e instanceof SidecarError && e.code === "clipboard_cloud_confirm_required") {
        const kinds = e.details?.kinds;
        setError("");
        setPendingCloud(Array.isArray(kinds) ? kinds.map(String) : []);
        return;
      }
      setError(clipboardError(e));
    }
  }

  // 暂停 = stop：后端同时清掉去重记忆 _last 与还没翻的队列（在途的一条无法召回）。
  async function stopClipboard() {
    try {
      const st = await request<ClipStatus>("POST", "/api/translate/clipboard/stop");
      setClipboardOn(st.running);
      setClipScope(st.backend_scope || "");
      setPendingCloud(null);
      setError("");
    } catch (e) {
      setError(clipboardError(e));
    }
  }

  if (!open) {
    return (
      <button type="button" className="gga-translate-fab"
        onClick={() => { setOpen(true); void loadBackends(); }}>
        {t("译")}
      </button>
    );
  }
  return (
    <section className="gga-translate" style={{ opacity }} aria-label={t("内置翻译悬浮窗")}>
      <header>
        <strong>{t("内置翻译")}</strong>
        <span className="muted">{t("不依赖 Luna")}</span>
        <button type="button" onClick={() => { setOpen(false); setPendingCloud(null); }}>
          {t("收起")}
        </button>
      </header>
      {clipboardOn && clipScope === "cloud" ? (
        <div className="gga-translate-listening" role="status">
          <span>{t("云端剪贴板监听中：复制的内容会发往云端翻译")}</span>
          <button type="button" onClick={() => void stopClipboard()}>{t("暂停")}</button>
        </div>
      ) : null}
      {current ? (
        <div style={{ fontSize }}>
          <p className="gga-translate-src">{current.text}</p>
          <p className="gga-translate-tgt">{current.translation}</p>
          <p className="muted">
            {kindLabel(current.backend, t)}
            {current.cached ? t(" · 缓存") : ""}{current.source ? t(" · {source}", { source: current.source }) : ""}
          </p>
        </div>
      ) : (
        <p className="muted">{t("还没有译文。启用后端后，Luna 原文或剪贴板复制会自动翻到这里。")}</p>
      )}
      {error ? <p className="error">{error}</p> : null}
      <div className="gga-translate-row">
        <input value={manual} onChange={(e) => setManual(e.target.value)}
          placeholder={t("手动输入原文")} aria-label={t("手动输入原文")} />
        <button type="button" onClick={() => void translateManual()}>{t("翻译")}</button>
        <button type="button" disabled={pendingCloud !== null}
          onClick={() => void (clipboardOn ? stopClipboard() : startClipboard())}>
          {t("剪贴板")}{clipboardOn ? t("关") : t("开")}
        </button>
      </div>
      {pendingCloud ? (
        <div className="gga-translate-confirm" role="alertdialog" aria-label={t("开启云端剪贴板翻译？")}>
          <p>
            <strong>{t("开启云端剪贴板翻译？")}</strong>
            {t("开启后，你复制的文本会发送到当前配置的云端翻译服务{backends}，这些文字会离开这台电脑。默认不发送，点「确认并开启」后才开始监听，每次重新开启都需要再次确认。程序会自动跳过密码、验证码、密钥等常见敏感内容，但无法保证 100% 识别；开启期间请勿复制私密内容。只想本地翻译可取消，改用本地 Ollama。", {
              backends: pendingCloud.length
                ? t("（{names}）", { names: pendingCloud.map((k) => kindLabel(k, t)).join("、") })
                : "",
            })}
          </p>
          <div className="gga-translate-row">
            <button type="button" autoFocus onClick={() => setPendingCloud(null)}>{t("取消")}</button>
            <button type="button" onClick={() => void startClipboard(true)}>{t("确认并开启")}</button>
          </div>
        </div>
      ) : null}
      <fieldset>
        <legend>{t("翻译后端（按优先级降级）")}</legend>
        {backends.map((b) => (
          <label key={b.kind} className="gga-translate-backend">
            <input type="checkbox" checked={b.enabled}
              onChange={(e) => void save(backends.map((x) =>
                x.kind === b.kind ? { ...x, enabled: e.target.checked } : x))} />
            {kindLabel(b.kind, t)}
            {b.unofficial ? <em>{t("非官方，默认关")}</em> : null}
            {b.kind !== "microsoft_free" && b.kind !== "google_free" ? (
              <>
                <input value={b.base_url} aria-label={t("{kind} 端点", { kind: b.kind })}
                  onChange={(e) => setBackends(backends.map((x) =>
                    x.kind === b.kind ? { ...x, base_url: e.target.value } : x))}
                  onBlur={() => void save(backends)} />
                <input value={b.model} aria-label={t("{kind} 模型", { kind: b.kind })} placeholder={t("模型名")}
                  onChange={(e) => setBackends(backends.map((x) =>
                    x.kind === b.kind ? { ...x, model: e.target.value } : x))}
                  onBlur={() => void save(backends)} />
              </>
            ) : null}
            {b.has_key ? <span className="muted">{t("key 已存")}</span> : null}
          </label>
        ))}
        <div className="gga-translate-row">
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)}
            placeholder={t("OpenAI 兼容 API key（加密落库，只写不读）")} aria-label="API key" />
          <button type="button" onClick={() => void save(backends, true)}>{t("存 key")}</button>
        </div>
        <p className="muted">{note}</p>
      </fieldset>
      <div className="gga-translate-row">
        <label>{t("字号")}
          <input type="range" min={12} max={32} value={fontSize}
            onChange={(e) => setFontSize(Number(e.target.value))} />
        </label>
        <label>{t("透明度")}
          <input type="range" min={40} max={100} value={Math.round(opacity * 100)}
            onChange={(e) => setOpacity(Number(e.target.value) / 100)} />
        </label>
      </div>
    </section>
  );
}
