import { useState, useEffect } from "react";
import { invoke } from "@tauri-apps/api/core";
import "./App.css";

const TABS = ["资源", "解压", "翻译", "游戏库", "设置"] as const;
type Tab = (typeof TABS)[number];

function App() {
  const [tab, setTab] = useState<Tab>("资源");
  const [backendVer, setBackendVer] = useState("");

  // Day1 交付：GUI 窗口显示后端版本号（侧车通信验证）
  useEffect(() => {
    invoke<string>("backend_version")
      .then(setBackendVer)
      .catch((e) => setBackendVer(`侧车未连接: ${e}`));
  }, []);

  return (
    <main className="container">
      <h1>GG-Agent</h1>
      <p className="subtitle">GalGame Agent · AI 一站式工作台</p>

      <nav className="tabs">
        {TABS.map((t) => (
          <button key={t} className={tab === t ? "tab active" : "tab"} onClick={() => setTab(t)}>
            {t}
          </button>
        ))}
      </nav>

      {tab === "资源" && (
        <section className="card">
          <h2>M1 资源库 + 下载</h2>
          <p>粘贴网盘分享文案 → 自动识别（夸克/百度/直链）→ 三路降级下载。</p>
          <p className="muted">进度实时推送到「设置」页事件流。</p>
        </section>
      )}
      {tab === "解压" && (
        <section className="card">
          <h2>M2 智能解压</h2>
          <p>魔数识别（不信任后缀）→ 密码库匹配 → 嵌套解压 → CP932 修复。</p>
          <p className="muted">安全护栏：路径穿越/zip bomb/链接条目全拦截。</p>
        </section>
      )}
      {tab === "翻译" && (
        <section className="card">
          <h2>M3 AI 翻译</h2>
          <p>路线A 找现成中文（质量排序）· 路线C 实时翻译（LunaTranslator + Ollama 本地）。</p>
        </section>
      )}
      {tab === "游戏库" && (
        <section className="card">
          <h2>M5 游戏库</h2>
          <p>四区目录扫描 · 存储占用统计 · 卸载走二次确认 + 回收站软删除。</p>
        </section>
      )}
      {tab === "设置" && (
        <section className="card">
          <h2>设置</h2>
          <p>
            Python 后端版本：<code>{backendVer || "探测中…"}</code>
          </p>
          <p className="muted">进度事件流（SSE）：下载/解压/翻译进度将在此页实时显示。</p>
        </section>
      )}

      <footer className="footer">
        v0.1.0 · 红线：软删除进回收站 · 写前备份 · 凭证零上传
      </footer>
    </main>
  );
}

export default App;
