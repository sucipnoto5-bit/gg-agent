import { useEffect, useState } from "react";
import { errorText, request, subscribeEvents } from "../api";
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

const KIND_LABEL: Record<string, string> = {
  ollama: "Ollama 本地模型",
  openai_compatible: "OpenAI 兼容 API（自备 key）",
  microsoft_free: "微软免费（非官方）",
  google_free: "谷歌免费（非官方）",
};

/** 悬浮译文窗（#36 内置翻译层）：原文+译文、后端切换、字号/透明度、
 * 手动输入、剪贴板开关。SSE translate 事件实时更新（Luna/剪贴板来源）。
 * Tauri 置顶窗口待 Windows 真机，本组件先以页面悬浮层形态落地。 */
export function TranslateOverlay() {
  const [open, setOpen] = useState(false);
  const [backends, setBackends] = useState<Backend[]>([]);
  const [note, setNote] = useState("");
  const [current, setCurrent] = useState<TranslateOut | null>(null);
  const [manual, setManual] = useState("");
  const [error, setError] = useState("");
  const [fontSize, setFontSize] = useState(18);
  const [opacity, setOpacity] = useState(0.92);
  const [clipboardOn, setClipboardOn] = useState(false);
  const [apiKey, setApiKey] = useState("");

  async function loadBackends() {
    try {
      const data = await request<{ backends: Backend[]; note: string }>(
        "GET", "/api/translate/backends");
      setBackends(data.backends);
      setNote(data.note);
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
      const data = await request<{ backends: Backend[] }>("POST", "/api/translate/backends", {
        backends: next.map((b) => ({
          ...b,
          ...(withKey && b.kind === "openai_compatible" && apiKey ? { api_key: apiKey } : {}),
        })),
      });
      setBackends(data.backends);
      if (withKey) setApiKey("");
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
      setError(errorText(e));
    }
  }

  async function toggleClipboard() {
    try {
      const st = await request<{ running: boolean; detail: string }>(
        "POST", `/api/translate/clipboard/${clipboardOn ? "stop" : "start"}`);
      setClipboardOn(st.running);
      if (!st.running && !clipboardOn) setError(st.detail);
    } catch (e) {
      setError(errorText(e));
    }
  }

  if (!open) {
    return (
      <button type="button" className="gga-translate-fab"
        onClick={() => { setOpen(true); void loadBackends(); }}>
        译
      </button>
    );
  }
  return (
    <section className="gga-translate" style={{ opacity }} aria-label="内置翻译悬浮窗">
      <header>
        <strong>内置翻译</strong>
        <span className="muted">不依赖 Luna</span>
        <button type="button" onClick={() => setOpen(false)}>收起</button>
      </header>
      {current ? (
        <div style={{ fontSize }}>
          <p className="gga-translate-src">{current.text}</p>
          <p className="gga-translate-tgt">{current.translation}</p>
          <p className="muted">
            {KIND_LABEL[current.backend] ?? current.backend}
            {current.cached ? " · 缓存" : ""}{current.source ? ` · ${current.source}` : ""}
          </p>
        </div>
      ) : (
        <p className="muted">还没有译文。启用后端后，Luna 原文或剪贴板复制会自动翻到这里。</p>
      )}
      {error ? <p className="error">{error}</p> : null}
      <div className="gga-translate-row">
        <input value={manual} onChange={(e) => setManual(e.target.value)}
          placeholder="手动输入原文" aria-label="手动输入原文" />
        <button type="button" onClick={() => void translateManual()}>翻译</button>
        <button type="button" onClick={() => void toggleClipboard()}>
          剪贴板{clipboardOn ? "关" : "开"}
        </button>
      </div>
      <fieldset>
        <legend>翻译后端（按优先级降级）</legend>
        {backends.map((b) => (
          <label key={b.kind} className="gga-translate-backend">
            <input type="checkbox" checked={b.enabled}
              onChange={(e) => void save(backends.map((x) =>
                x.kind === b.kind ? { ...x, enabled: e.target.checked } : x))} />
            {KIND_LABEL[b.kind] ?? b.kind}
            {b.unofficial ? <em>非官方，默认关</em> : null}
            {b.kind !== "microsoft_free" && b.kind !== "google_free" ? (
              <>
                <input value={b.base_url} aria-label={`${b.kind} 端点`}
                  onChange={(e) => setBackends(backends.map((x) =>
                    x.kind === b.kind ? { ...x, base_url: e.target.value } : x))}
                  onBlur={() => void save(backends)} />
                <input value={b.model} aria-label={`${b.kind} 模型`} placeholder="模型名"
                  onChange={(e) => setBackends(backends.map((x) =>
                    x.kind === b.kind ? { ...x, model: e.target.value } : x))}
                  onBlur={() => void save(backends)} />
              </>
            ) : null}
            {b.has_key ? <span className="muted">key 已存</span> : null}
          </label>
        ))}
        <div className="gga-translate-row">
          <input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)}
            placeholder="OpenAI 兼容 API key（加密落库，只写不读）" aria-label="API key" />
          <button type="button" onClick={() => void save(backends, true)}>存 key</button>
        </div>
        <p className="muted">{note}</p>
      </fieldset>
      <div className="gga-translate-row">
        <label>字号
          <input type="range" min={12} max={32} value={fontSize}
            onChange={(e) => setFontSize(Number(e.target.value))} />
        </label>
        <label>透明度
          <input type="range" min={40} max={100} value={Math.round(opacity * 100)}
            onChange={(e) => setOpacity(Number(e.target.value) / 100)} />
        </label>
      </div>
    </section>
  );
}
