import { useState, useEffect } from "react";
import { invoke } from "@tauri-apps/api/core";
import "./App.css";

function App() {
  const [greetMsg, setGreetMsg] = useState("");
  const [backendVer, setBackendVer] = useState("");
  const [name, setName] = useState("玩家");

  // Day1 交付：GUI 窗口显示后端版本号（侧车通信验证）
  useEffect(() => {
    invoke<string>("backend_version")
      .then(setBackendVer)
      .catch((e) => setBackendVer(`侧车未连接: ${e}`));
  }, []);

  const doGreet = async () => {
    try {
      const msg = await invoke<string>("greet", { name });
      setGreetMsg(msg);
    } catch (e) {
      setGreetMsg(`错误: ${e}`);
    }
  };

  return (
    <main className="container">
      <h1>GG-Agent</h1>
      <p className="subtitle">GalGame Agent · AI 一站式工作台（MVP 脚手架）</p>

      <section className="card">
        <h2>侧车通信验证</h2>
        <p>
          Python 后端版本：<code>{backendVer || "探测中…"}</code>
        </p>
        <div className="row">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="输入名字"
          />
          <button onClick={doGreet}>Greet</button>
        </div>
        {greetMsg && <p className="greet">{greetMsg}</p>}
      </section>

      <section className="card muted">
        <h2>五大模块（开发中）</h2>
        <ul>
          <li>M1 资源库 + 多网盘下载</li>
<li>M2 智能解压 + 密码库</li>
          <li>M3 AI 翻译（三路线）</li>
          <li>M4 数据修改（安全护栏）</li>
          <li>M5 游戏库 + 软删除清理</li>
        </ul>
      </section>

      <footer className="footer">
        v0.1.0-dev · 红线：软删除进回收站 · 写前备份 · 凭证零上传
      </footer>
    </main>
  );
}

export default App;