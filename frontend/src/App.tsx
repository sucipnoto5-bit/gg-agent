import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  errorText,
  formatBytes,
  getBase,
  getToken,
  initSidecar,
  passwordGuidance,
  setToken,
  SidecarError,
  SidecarUnreachable,
  subscribeEvents,
  type Job,
  type PasswordEntry,
  type SidecarEvent,
  type StreamState,
  type VaultState,
} from "./api";
import "./App.css";

const TABS = ["资源", "解压", "翻译", "游戏库", "设置"] as const;
type Tab = (typeof TABS)[number];
type Conn = "checking" | "connected" | "unauthorized" | "unreachable" | "not_configured";

function ErrorBox({ error }: { error: string }) {
  return error ? <p className="error">{error}</p> : null;
}

function JobList({ jobs, kind }: { jobs: Job[]; kind?: string }) {
  const shown = kind ? jobs.filter((j) => j.kind === kind) : jobs;
  if (!shown.length) return <p className="muted">还没有任务。</p>;
  return (
    <ul className="jobs">
      {shown.map((j) => (
        <li key={j.id}>
          <div>
            <strong>{j.label}</strong> <span className={`badge ${j.status}`}>{j.status}</span>
            <span className="muted"> {j.kind} · {j.id}</span>
          </div>
          {j.progress !== null && j.status === "running" && (
            <progress value={j.progress} max={1} />
          )}
          {j.message && <div className="muted">{j.message}</div>}
          {j.error && <div className="error">[{j.error.code}] {j.error.message}</div>}
          {j.status === "done" && j.result && (
            <div className="muted mono">{summarizeResult(j)}</div>
          )}
        </li>
      ))}
    </ul>
  );
}

function summarizeResult(j: Job): string {
  const r = j.result ?? {};
  if (j.kind === "extract") {
    const dep = r.deployed as { path?: string } | null;
    return `→ ${r.dest}（${(r.files as unknown[])?.length ?? 0} 个文件，${r.layers} 层）${
      dep ? ` · 已部署 ${dep.path}` : ""
    }${(r.reports as string[])?.length ? ` · ${(r.reports as string[]).join("；")}` : ""}`;
  }
  if (r.route === "pan-engine") return `已提交 pan-engine（任务 ${r.engine_task}），文件还没到`;
  if (r.path) return `→ ${r.path}（${formatBytes(r.size as number)}）`;
  return JSON.stringify(r);
}

/** 计划 → 勾选确认 → 执行。清理和卸载共用，红线流程只写一遍。 */
function ConfirmGate({
  label,
  disabledReason,
  onExecute,
}: {
  label: string;
  disabledReason?: string;
  onExecute: () => Promise<void>;
}) {
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  if (disabledReason) return <p className="error">{disabledReason}</p>;
  return (
    <div className="confirm">
      <label>
        <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
        我看过上面的计划，确认移入隔离区（可复原，不是真删）
      </label>
      <button
        disabled={!checked || busy}
        onClick={async () => {
          setBusy(true);
          try {
            await onExecute();
          } finally {
            setBusy(false);
            setChecked(false);
          }
        }}
      >
        {busy ? "执行中…" : label}
      </button>
    </div>
  );
}

export default function App() {
  const [tab, setTab] = useState<Tab>("资源");
  const [conn, setConn] = useState<Conn>("checking");
  const [connDetail, setConnDetail] = useState("");
  const [status, setStatus] = useState<Record<string, any> | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [events, setEvents] = useState<SidecarEvent[]>([]);
  const [stream, setStream] = useState<StreamState | "off">("off");
  const [runtime, setRuntime] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);
  const stopStream = useRef<(() => void) | null>(null);

  const connect = useCallback(async () => {
    setConn("checking");
    stopStream.current?.();
    try {
      const s = await api.status();
      setStatus(s);
      setConn("connected");
      setConnDetail("");
      setJobs((await api.jobs()).jobs);
    } catch (e) {
      setStatus(null);
      if (e instanceof SidecarUnreachable) setConn("unreachable");
      else if (e instanceof SidecarError && e.status === 401) setConn("unauthorized");
      else if (e instanceof SidecarError && e.status === 503) setConn("not_configured");
      else setConn("unreachable");
      setConnDetail(errorText(e));
      return;
    }
    stopStream.current = subscribeEvents(
      (evt) => {
        setEvents((prev) => [evt, ...prev].slice(0, 80));
        if (evt.kind === "job") {
          const job = evt.data as unknown as Job;
          setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
          if (job.status === "done" || job.status === "failed") {
            setRefreshKey((k) => k + 1); // 任务落地后各页列表重新拉
          }
        }
        if (["cleanup", "uninstall", "library", "passwords"].includes(evt.kind)) {
          setRefreshKey((k) => k + 1);
        }
      },
      setStream,
    );
  }, []);

  useEffect(() => {
    initSidecar()
      .then((r) => {
        setRuntime(r);
        connect();
      })
      .catch((e) => {
        // Rust 那边 spawn 失败的原因最有用，别让后面的连接错误把它盖掉
        setRuntime("tauri");
        setConn("unreachable");
        setConnDetail(`Tauri 侧车没起来：${errorText(e)}`);
      });
    return () => stopStream.current?.();
  }, [connect]);

  return (
    <main className="container">
      <h1>GG-Agent</h1>
      <p className="subtitle">
        GalGame Agent ·{" "}
        {conn === "connected"
          ? `侧车已连接 v${status?.version}（${status?.workspace}）· 事件流 ${stream}`
          : conn === "checking"
            ? "正在连侧车…"
            : "侧车未连接"}
      </p>

      {conn !== "connected" && conn !== "checking" && (
        <section className="card warn">
          <h2>
            {conn === "unauthorized"
              ? "token 不对"
              : conn === "not_configured"
                ? "侧车没配置工作区"
                : "侧车没响应"}
          </h2>
          <p>{connDetail}</p>
          {conn === "unreachable" && (
            <pre className="mono">{`GG_AGENT_WORKSPACE=~/GG-Agent GG_AGENT_PORT=8765 GG_AGENT_TOKEN=<自己定一个> \\
  python -m gg_agent.server`}</pre>
          )}
          <TokenForm onSaved={connect} />
        </section>
      )}

      <nav className="tabs">
        {TABS.map((t) => (
          <button key={t} className={tab === t ? "tab active" : "tab"} onClick={() => setTab(t)}>
            {t}
          </button>
        ))}
      </nav>

      {conn === "connected" && tab === "资源" && (
        <DownloadPage jobs={jobs} refreshKey={refreshKey} status={status} />
      )}
      {conn === "connected" && tab === "解压" && <ExtractPage jobs={jobs} refreshKey={refreshKey} />}
      {conn === "connected" && tab === "翻译" && <TranslatePage refreshKey={refreshKey} />}
      {conn === "connected" && tab === "游戏库" && <LibraryPage refreshKey={refreshKey} />}
      {tab === "设置" && (
        <SettingsPage
          status={status}
          jobs={jobs}
          events={events}
          runtime={runtime}
          stream={stream}
          onReconnect={connect}
        />
      )}
      {conn !== "connected" && tab !== "设置" && (
        <section className="card">
          <p className="muted">先把侧车连上，这一页才有真数据——不拿静态占位冒充功能。</p>
        </section>
      )}
      <footer className="footer">红线：软删除进隔离区 · 写前备份 · 凭证零上传</footer>
    </main>
  );
}

function TokenForm({ onSaved }: { onSaved: () => void }) {
  const [value, setValue] = useState(getToken());
  return (
    <div className="row">
      <input
        type="password"
        placeholder="侧车 token（GG_AGENT_TOKEN）"
        value={value}
        onChange={(e) => setValue(e.target.value)}
      />
      <button
        onClick={() => {
          setToken(value.trim());
          onSaved();
        }}
      >
        保存并重连
      </button>
    </div>
  );
}

function DownloadPage({ jobs, refreshKey, status }: any) {
  const [text, setText] = useState("");
  const [sha, setSha] = useState("");
  const [found, setFound] = useState<any>(null);
  const [tasks, setTasks] = useState<any[]>([]);
  const [error, setError] = useState("");
  const pan = status?.capabilities?.pan_engine;

  useEffect(() => {
    api.downloads().then((d) => setTasks(d.tasks)).catch((e) => setError(errorText(e)));
  }, [refreshKey]);

  return (
    <>
      <section className="card">
        <h2>M1 下载</h2>
        <p className="muted">{status?.user_notice}</p>
        {!pan?.configured && <p className="warn-text">网盘：{pan?.detail}。直链下载是通的。</p>}
        <textarea
          rows={4}
          placeholder="粘贴直链，或整段分享文案（链接+提取码）"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <div className="row">
          <input placeholder="期望 SHA256（可选）" value={sha} onChange={(e) => setSha(e.target.value)} />
          <button
            onClick={() =>
              api.detect(text).then(setFound).catch((e) => setError(errorText(e)))
            }
          >
            识别链接
          </button>
          <button
            onClick={async () => {
              setError("");
              try {
                await api.download(text, sha.trim() || undefined);
              } catch (e) {
                setError(errorText(e));
              }
            }}
          >
            开始下载
          </button>
        </div>
        <ErrorBox error={error} />
        {found && (
          <div className="mono">
            {found.direct.map((u: string) => (
              <div key={u}>直链：{u}</div>
            ))}
            {found.pan.map((p: any) => (
              <div key={p.url}>
                网盘：{p.url} {p.pwd && `（提取码 ${p.pwd}）`}
                {!found.pan_engine_configured && " — 引擎未配置，下不了"}
              </div>
            ))}
            {!found.direct.length && !found.pan.length && <div>没识别到链接。</div>}
          </div>
        )}
      </section>
      <section className="card">
        <h2>任务</h2>
        <JobList jobs={jobs} kind="download" />
        {tasks.length > 0 && (
          <table>
            <thead><tr><th>状态</th><th>目标</th><th>来源</th><th>详情</th></tr></thead>
            <tbody>
              {tasks.map((t) => (
                <tr key={t.id}>
                  <td>{t.status}</td><td className="mono">{t.dest}</td>
                  <td className="mono trunc">{t.source}</td><td>{t.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

function ExtractPage({ jobs, refreshKey }: any) {
  const [files, setFiles] = useState<any[]>([]);
  const [archive, setArchive] = useState("");
  const [password, setPassword] = useState("");
  const [deployAs, setDeployAs] = useState("");
  const [plan, setPlan] = useState<any>(null);
  const [error, setError] = useState("");
  // 「加密了且库里没有」的失败单独记：它有明确的下一步（加密码），
  // 不该和别的错误一样只剩一行红字。
  const [needPassword, setNeedPassword] = useState<{ archive: string; unreadable: number } | null>(null);

  useEffect(() => {
    Promise.all([api.files("downloads"), api.files("extracted")])
      .then(([d, e]) => setFiles([...d.files, ...e.files]))
      .catch((e) => setError(errorText(e)));
  }, [refreshKey]);

  const run = async (fn: () => Promise<void>) => {
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const goAddPassword = (forArchive: string, unreadable = 0) => {
    setNeedPassword({ archive: forArchive, unreadable });
    document.getElementById("password-vault")?.scrollIntoView({ behavior: "smooth" });
    // 等滚动起步再聚焦，不然浏览器会把焦点又拽回去
    setTimeout(() => document.getElementById("vault-site-pattern")?.focus(), 350);
  };

  const startExtract = async () => {
    setError("");
    setNeedPassword(null);
    try {
      await api.extractJob(archive, password || undefined, deployAs.trim() || undefined);
      setPassword(""); // 提交完就忘掉，不在页面状态里久留
    } catch (e) {
      setError(errorText(e));
      const guidance = passwordGuidance(e);
      if (guidance) setNeedPassword({ archive, unreadable: guidance.unreadable });
    }
  };

  // 内层包要密码是任务跑起来之后才知道的，那种失败也要有下一步
  const failedForPassword = jobs.find(
    (j: Job) => j.kind === "extract" && j.status === "failed" && j.error?.code === "password_required",
  );

  return (
    <>
      <section className="card">
        <h2>M2 解压</h2>
        <p className="muted">魔数识别不信任后缀；计划先把加密/缺卷/安全拦截说清楚，再点执行。</p>
        <div className="row">
          <select value={archive} onChange={(e) => { setArchive(e.target.value); setPlan(null); }}>
            <option value="">选 downloads/extracted 区里的包…</option>
            {files.map((f) => (
              <option key={f.path} value={f.path}>
                {f.path}（{formatBytes(f.size)}）
              </option>
            ))}
          </select>
          <button
            disabled={!archive}
            onClick={() => run(async () => setPlan(await api.extractPlan(archive, password || undefined)))}
          >
            看计划
          </button>
        </div>
        <div className="row">
          <input
            type="password"
            placeholder="解压密码（没密码或密码库里有就留空）"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <input
            placeholder="解完部署为游戏名（可选）"
            value={deployAs}
            onChange={(e) => setDeployAs(e.target.value)}
          />
          <button disabled={!archive} onClick={startExtract}>
            开始解压
          </button>
        </div>
        <ErrorBox error={error} />
        {needPassword && (
          <div className="plan">
            <p>
              <code>{needPassword.archive}</code> 需要密码。把密码加进下面的密码库，
              以后同站的包会自动试，不用每个包填一次。
              {needPassword.unreadable > 0 &&
                `另外库里有 ${needPassword.unreadable} 条记录根本读不了（钥匙串条目没了或不是这台机器存的），在密码库里点「检查可读性」能找出来删掉。`}
            </p>
            <button onClick={() => goAddPassword(needPassword.archive, needPassword.unreadable)}>
              去密码库添加
            </button>
          </div>
        )}
        {plan && (
          <div>
            <p>
              格式 <code>{plan.format}</code> · 后端 <code>{plan.backend ?? "无"}</code> · 目标{" "}
              <code>{plan.dest}</code> · 解压后 {formatBytes(plan.total_bytes)}
            </p>
            {plan.degraded && <p className="error">{plan.degraded}</p>}
            {plan.safety_error && <p className="error">安全拦截：{plan.safety_error}</p>}
            {plan.password_rejected && <p className="error">密码错误，清单都读不了（头部加密）。</p>}
            {plan.needs_password && !plan.password_rejected && (
              <p className="warn-text">
                这个包加密了。直接点开始解压会先让密码库试；知道密码的话先{" "}
                <button className="linklike" onClick={() => goAddPassword(plan.archive)}>
                  加进密码库
                </button>{" "}
                更省事，以后同站的包不用再填。
              </p>
            )}
            {plan.volumes?.missing?.length > 0 && (
              <p className="error">分卷不完整：缺 {plan.volumes.missing.join(", ")}</p>
            )}
            {plan.dest_exists && <p className="warn-text">目标目录已有内容，执行会被拒绝，先清理或部署。</p>}
            {plan.entries.length > 0 && (
              <table>
                <thead><tr><th>条目</th><th>大小</th><th></th></tr></thead>
                <tbody>
                  {plan.entries.slice(0, 200).map((e: any, i: number) => (
                    <tr key={i}>
                      <td className="mono">{e.name}</td>
                      <td>{e.is_dir ? "目录" : formatBytes(e.size)}</td>
                      <td>{e.encrypted ? "加密" : e.is_link ? "链接" : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {plan.entries.length > 200 && <p className="muted">只显示前 200 条，共 {plan.entries.length} 条。</p>}
          </div>
        )}
      </section>
      <PasswordVaultCard
        refreshKey={refreshKey}
        forArchive={needPassword?.archive ?? ""}
        onAdded={() => setNeedPassword(null)}
      />
      <section className="card">
        <h2>解压任务</h2>
        {failedForPassword && (
          <p className="warn-text">
            有个解压任务卡在密码上（{failedForPassword.label}，可能是内层包用了另一个密码）。
            <button className="linklike" onClick={() => goAddPassword(failedForPassword.label)}>
              把密码加进密码库
            </button>
            再重新解压。
          </p>
        )}
        <JobList jobs={jobs} kind="extract" />
      </section>
    </>
  );
}

const REVEAL_SECONDS = 20;

/**
 * 密码库。列表拿不到明文（后端就不解密），明文只在你点「显示」那一次
 * 进这个组件的状态，20 秒后自己藏起来，切页/卸载也随状态一起没了。
 * 密码不进 localStorage、不打日志、不提供复制按钮——剪贴板会被别的应用
 * 读到、还可能同步到别的设备，真要复制你自己选中复制，那是你的决定。
 */
function PasswordVaultCard({ refreshKey, forArchive, onAdded }: any) {
  const [vault, setVault] = useState<VaultState | null>(null);
  const [sitePattern, setSitePattern] = useState("");
  const [password, setPassword] = useState("");
  const [note, setNote] = useState("");
  const [revealed, setRevealed] = useState<{ id: number; value: string; left: number } | null>(null);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [unreadable, setUnreadable] = useState<number[] | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [localRefresh, setLocalRefresh] = useState(0);

  useEffect(() => {
    api.passwords().then(setVault).catch((e) => setError(errorText(e)));
  }, [refreshKey, localRefresh]);

  // 自动隐藏：每秒数一格，数完清掉明文。依赖里只放 id，
  // 不然每次 setRevealed 都会重起定时器。
  const revealedId = revealed?.id ?? null;
  useEffect(() => {
    if (revealedId === null) return;
    const timer = setInterval(
      () => setRevealed((r) => (r && r.left > 1 ? { ...r, left: r.left - 1 } : null)),
      1000,
    );
    return () => clearInterval(timer);
  }, [revealedId]);

  const run = async (fn: () => Promise<void>) => {
    setError("");
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const reload = () => setLocalRefresh((k) => k + 1);
  const backend = vault?.backend;
  const builtin = vault?.builtin;

  return (
    <section className="card" id="password-vault">
      <h2>密码库</h2>
      <p className="muted">
        解压没填密码时，侧车会按文件名匹配站点模式自动试这里的密码（命中的先试）。
        {backend && `凭证后端：${backend.name ?? "无"} — ${backend.detail}。`}
      </p>
      {backend && !backend.available && (
        <p className="error">
          这台机器存不了凭证：{backend.detail}。我们不会退而求其次存明文，
          装好钥匙串之前，密码只能每次填在上面的解压表单里。
        </p>
      )}
      {builtin && (
        <p className={builtin.error ? "error" : "muted"}>
          内置字典：{builtin.patterns} 个站点 / {builtin.entries} 条。{builtin.detail}
          {builtin.error && `（${builtin.error}）`}
        </p>
      )}
      {forArchive && (
        <p className="warn-text">
          正在给 <code>{forArchive}</code> 加密码：站点模式填资源站名字（比如 vikacg.com），
          文件名里带这个词的包以后都会优先试它。
        </p>
      )}
      <div className="row">
        <input
          id="vault-site-pattern"
          placeholder="站点/来源模式（如 vikacg.com）"
          value={sitePattern}
          onChange={(e) => setSitePattern(e.target.value)}
        />
        <input
          type="password"
          autoComplete="off"
          placeholder="解压密码"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <input placeholder="备注（可选，给自己认的）" value={note} onChange={(e) => setNote(e.target.value)} />
        <button
          disabled={busy || !sitePattern.trim() || !password || backend?.available === false}
          onClick={() =>
            run(async () => {
              const { entry } = await api.addPassword(sitePattern.trim(), password, note.trim() || undefined);
              setPassword(""); // 存进去了就忘掉
              setNote("");
              setUnreadable(null);
              setNotice(`已保存 ${entry.site_pattern} 的密码（#${entry.id}）。回到上面重新点开始解压就行，不用再填密码。`);
              onAdded();
              reload();
            })
          }
        >
          保存密码
        </button>
      </div>
      <ErrorBox error={error} />
      {notice && <p className="ok">{notice}</p>}

      {vault && vault.entries.length === 0 && (
        <p className="muted">库还是空的。加密包解不开时，把密码加到这里，下次就不用找了。</p>
      )}
      {vault && vault.entries.length > 0 && (
        <>
          <div className="row">
            <button
              className="ghost"
              disabled={busy}
              onClick={() =>
                run(async () => {
                  const r = await api.checkPasswords();
                  setUnreadable(r.unreadable_ids);
                  setNotice(
                    r.unreadable_ids.length
                      ? `${r.total} 条里有 ${r.unreadable_ids.length} 条读不了（已标出来）。解压时它们会被跳过，不影响其它条目；删掉重新添加最干净。`
                      : `${r.total} 条全都读得出来。`,
                  );
                })
              }
            >
              检查可读性
            </button>
            <span className="muted">打开页面不会偷偷解密整库；检查和显示都得你点。</span>
          </div>
          <table>
            <thead>
              <tr><th>站点模式</th><th>备注</th><th>来源</th><th>保存于</th><th>密码</th><th></th></tr>
            </thead>
            <tbody>
              {vault.entries.map((entry: PasswordEntry) => (
                <tr key={entry.id}>
                  <td className="mono">
                    {entry.site_pattern}
                    {unreadable?.includes(entry.id) && <span className="error">（读不了）</span>}
                  </td>
                  <td>{entry.note || "—"}</td>
                  <td>{entry.source === "user" ? "你存的" : entry.source}</td>
                  <td className="muted">{entry.created_at}</td>
                  <td>
                    {revealed?.id === entry.id ? (
                      <span>
                        <code>{revealed.value}</code>{" "}
                        <span className="muted">{revealed.left} 秒后自动隐藏</span>{" "}
                        <button className="ghost" onClick={() => setRevealed(null)}>现在隐藏</button>
                      </span>
                    ) : (
                      <button
                        className="ghost"
                        disabled={busy}
                        onClick={() =>
                          run(async () => {
                            const r = await api.revealPassword(entry.id);
                            setRevealed({ id: entry.id, value: r.password, left: REVEAL_SECONDS });
                          })
                        }
                      >
                        显示
                      </button>
                    )}
                  </td>
                  <td>
                    {confirming === entry.id ? (
                      <span>
                        真删这条？删了找不回来。{" "}
                        <button
                          disabled={busy}
                          onClick={() =>
                            run(async () => {
                              const r = await api.deletePassword(entry.id);
                              setConfirming(null);
                              if (revealed?.id === entry.id) setRevealed(null);
                              setUnreadable((u) => (u ? u.filter((i) => i !== entry.id) : u));
                              setNotice(r.detail);
                              reload();
                            })
                          }
                        >
                          确认删除
                        </button>{" "}
                        <button className="ghost" onClick={() => setConfirming(null)}>取消</button>
                      </span>
                    ) : (
                      <button className="ghost" onClick={() => setConfirming(entry.id)}>删除…</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </section>
  );
}

function TranslatePage({ refreshKey }: any) {
  const [games, setGames] = useState<any[]>([]);
  const [game, setGame] = useState("");
  const [engine, setEngine] = useState<any>(null);
  const [text, setText] = useState("");
  const [version, setVersion] = useState("");
  const [parsed, setParsed] = useState<any>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api.games().then((d) => setGames(d.games.filter((g: any) => g.exists))).catch((e) => setError(errorText(e)));
  }, [refreshKey]);

  return (
    <>
      <section className="card">
        <h2>路线A：现成中文文案解析</h2>
        <p className="warn-text">
          在线搜资源站还没有源，没接——把你在资源站看到的文案贴进来，链接和提取码的解析是真的。
        </p>
        <textarea rows={4} placeholder="汉化补丁 https://pan.quark.cn/s/… 提取码：xxxx" value={text} onChange={(e) => setText(e.target.value)} />
        <div className="row">
          <input placeholder="本体版本（可选，如 v1.0）" value={version} onChange={(e) => setVersion(e.target.value)} />
          <button onClick={() => api.parseShare(text, version || undefined).then(setParsed).catch((e) => setError(errorText(e)))}>
            解析
          </button>
        </div>
        {parsed && (
          <div className="mono">
            {parsed.urls.length ? parsed.urls.map((u: string) => <div key={u}>{u}</div>) : <div>没找到网盘链接。</div>}
            {parsed.pwd && <div>提取码：{parsed.pwd}</div>}
            <div className="muted">{parsed.detail}</div>
          </div>
        )}
      </section>
      <section className="card">
        <h2>路线C：引擎检测</h2>
        <div className="row">
          <select value={game} onChange={(e) => setGame(e.target.value)}>
            <option value="">选游戏库里的游戏…</option>
            {games.map((g) => (
              <option key={g.path} value={g.path}>{g.name}</option>
            ))}
          </select>
          <button disabled={!game} onClick={() => api.engine(game).then(setEngine).catch((e) => setError(errorText(e)))}>
            检测引擎
          </button>
        </div>
        {!games.length && <p className="muted">游戏库是空的。先解压并部署一个游戏，或去游戏库页扫描。</p>}
        {engine && (
          <div>
            <p>
              引擎：<code>{engine.engine}</code>
              {engine.engine === "unknown" && "（认不出就不硬猜，Luna 走自动 HOOK）"}
            </p>
            <p className="warn-text">{engine.detail}</p>
            <pre className="mono">{JSON.stringify(engine.luna_config_preview, null, 2)}</pre>
          </div>
        )}
        <ErrorBox error={error} />
      </section>
    </>
  );
}

const SEVERITY_LABEL: Record<string, string> = {
  error: "硬伤",
  warning: "警告",
  info: "提示",
  ok: "没事",
};

function PrelaunchPanel({ report, onClose }: any) {
  // 硬伤和警告排前面，没事的折起来——体检是来找问题的，不是来表扬的。
  const order = ["error", "warning", "info"];
  const shown = report.checks.filter((c: any) => c.severity !== "ok");
  shown.sort((a: any, b: any) => order.indexOf(a.severity) - order.indexOf(b.severity));
  const fine = report.checks.filter((c: any) => c.severity === "ok");
  return (
    <div className="plan">
      <h3>
        启动前体检：{report.game}
        {report.main_exe && (
          <span className="muted">
            {" "}· {report.main_exe}
            {report.bits ? ` · ${report.bits} 位` : ""} · {report.engine}
          </span>
        )}
      </h3>
      <p className={report.blockers.length ? "error" : report.counts.warning ? "warn-text" : "ok"}>
        {report.summary}
      </p>
      <p className="muted mono">{report.checked_path}（只读检查，没动任何文件）</p>
      {shown.length > 0 && (
        <ul className="jobs">
          {shown.map((c: any) => (
            <li key={c.id}>
              <span className={`badge ${c.severity === "error" ? "failed" : c.severity === "warning" ? "running" : ""}`}>
                {SEVERITY_LABEL[c.severity]}
              </span>{" "}
              <strong>{c.title}</strong>
              {!c.verified && <span className="muted">（这台机器上查不了）</span>}
              <div>{c.message}</div>
              {c.suggestion && <div className="muted">怎么办：{c.suggestion}</div>}
            </li>
          ))}
        </ul>
      )}
      {fine.length > 0 && (
        <details>
          <summary>没事的 {fine.length} 项</summary>
          <ul className="jobs">
            {fine.map((c: any) => (
              <li key={c.id}>
                <span className="ok">✓</span> <strong>{c.title}</strong>
                <div className="muted">{c.message}</div>
              </li>
            ))}
          </ul>
        </details>
      )}
      <details>
        <summary>体检看不到、要真机确认的 {report.manual_checks.length} 项</summary>
        <ul className="jobs">
          {report.manual_checks.map((m: any) => (
            <li key={m.title}>
              <strong>{m.title}</strong>
              <div className="muted">{m.detail}</div>
            </li>
          ))}
        </ul>
      </details>
      <button className="ghost" onClick={onClose}>关闭体检</button>
    </div>
  );
}

function LibraryPage({ refreshKey }: any) {
  const [games, setGames] = useState<any[]>([]);
  const [storage, setStorage] = useState<any>(null);
  const [junk, setJunk] = useState<any[]>([]);
  const [extracted, setExtracted] = useState<string[]>([]);
  const [deploySrc, setDeploySrc] = useState("");
  const [deployName, setDeployName] = useState("");
  const [cleanup, setCleanup] = useState<any>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [uninstall, setUninstall] = useState<any>(null);
  const [prelaunch, setPrelaunch] = useState<any>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [localRefresh, setLocalRefresh] = useState(0);

  useEffect(() => {
    Promise.all([api.games(), api.storage(), api.junk(), api.files("extracted")])
      .then(([g, s, j, e]) => {
        setGames(g.games);
        setStorage(s);
        setJunk(j.junk);
        setExtracted([...new Set(e.files.map((f: any) => f.path.split("/").slice(0, 2).join("/")))]);
      })
      .catch((e) => setError(errorText(e)));
  }, [refreshKey, localRefresh]);

  const run = async (fn: () => Promise<void>) => {
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
    }
  };
  const reload = () => setLocalRefresh((k) => k + 1);

  return (
    <>
      <section className="card">
        <h2>M5 游戏库</h2>
        <div className="row">
          <button onClick={() => run(async () => { await api.scan(); reload(); })}>扫描游戏区</button>
          {storage && <span className="muted">四区共 {formatBytes(storage.total_bytes)}</span>}
        </div>
        {storage && (
          <div className="zones">
            {Object.entries(storage.zones).map(([name, size]: any) => (
              <div key={name}>
                <span>{name}</span>
                <progress value={storage.total_bytes ? size / storage.total_bytes : 0} max={1} />
                <span>{formatBytes(size)}</span>
              </div>
            ))}
          </div>
        )}
        {games.length ? (
          <table>
            <thead><tr><th>游戏</th><th>大小</th><th>存档</th><th></th></tr></thead>
            <tbody>
              {games.map((g) => (
                <tr key={g.path}>
                  <td>{g.name}{!g.exists && <span className="error">（目录已不在）</span>}</td>
                  <td>{formatBytes(g.size_bytes)}</td>
                  <td className="mono">{g.save_path ?? "—"}</td>
                  <td>
                    <button disabled={!g.exists} onClick={() => run(async () => setPrelaunch(await api.prelaunch(g.path)))}>
                      启动前体检
                    </button>{" "}
                    <button disabled={!g.exists} onClick={() => run(async () => setUninstall(await api.uninstallPlan(g.path)))}>
                      卸载…
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">还没登记游戏。解压时填「部署为游戏名」，或把游戏放进 games 区后扫描。</p>
        )}
        {prelaunch && <PrelaunchPanel report={prelaunch} onClose={() => setPrelaunch(null)} />}
        {uninstall && (
          <div className="plan">
            <h3>卸载计划：{uninstall.game}</h3>
            <p>
              {uninstall.file_count} 个文件 · {formatBytes(uninstall.size_bytes)} ·{" "}
              <code>{uninstall.path}</code>
            </p>
            <p className={uninstall.blocked_by_saves.length ? "error" : "muted"}>{uninstall.detail}</p>
            {uninstall.saves_kept.length > 0 && (
              <p className="mono">存档：{uninstall.saves_kept.join("、")}</p>
            )}
            <ConfirmGate
              label="确认卸载"
              disabledReason={
                uninstall.blocked_by_saves.length
                  ? `存档还在删除面内（${uninstall.blocked_by_saves.join("、")}），后端会拒绝执行。先把存档挪出来再重新计划。`
                  : undefined
              }
              onExecute={() =>
                run(async () => {
                  const { confirmation_token } = await api.uninstallConfirm(uninstall.plan_id);
                  const done = await api.uninstallExecute(uninstall.plan_id, confirmation_token);
                  setNotice(`已卸载 ${done.game}，隔离区位置 ${done.quarantined_to}（可复原）`);
                  setUninstall(null);
                  reload();
                })
              }
            />
            <button className="ghost" onClick={() => setUninstall(null)}>取消</button>
          </div>
        )}
      </section>

      <section className="card">
        <h2>部署解压产物</h2>
        <div className="row">
          <select value={deploySrc} onChange={(e) => setDeploySrc(e.target.value)}>
            <option value="">选 extracted 区目录…</option>
            {extracted.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
          <input placeholder="游戏名" value={deployName} onChange={(e) => setDeployName(e.target.value)} />
          <button
            disabled={!deploySrc || !deployName.trim()}
            onClick={() => run(async () => {
              const r = await api.deploy(deploySrc, deployName.trim());
              setNotice(`已部署到 ${r.path}`);
              reload();
            })}
          >
            部署
          </button>
        </div>
        {junk.length > 0 && (
          <details>
            <summary>垃圾候选 {junk.length} 个（只列不删）</summary>
            <ul className="mono">{junk.map((j) => <li key={j.path}>{j.path}（{formatBytes(j.size)}）</li>)}</ul>
          </details>
        )}
      </section>

      <section className="card">
        <h2>清理中间文件</h2>
        <p className="muted">清理面只有 downloads/extracted 区；游戏和存档碰不到。执行是进隔离区。</p>
        <button
          onClick={() => run(async () => {
            const plan = await api.cleanupPlan();
            setCleanup(plan);
            setPicked(new Set(plan.items.map((i: any) => i.path)));
          })}
        >
          生成清理计划
        </button>
        {cleanup && (
          <div className="plan">
            {cleanup.items.length === 0 ? (
              <p>没有可清理的中间文件。</p>
            ) : (
              <>
                <ul className="pick">
                  {cleanup.items.map((i: any) => (
                    <li key={i.path}>
                      <label>
                        <input
                          type="checkbox"
                          checked={picked.has(i.path)}
                          onChange={(e) => {
                            const next = new Set(picked);
                            if (e.target.checked) next.add(i.path); else next.delete(i.path);
                            setPicked(next);
                          }}
                        />
                        <span className="mono">{i.path}</span>（{formatBytes(i.size)}）
                      </label>
                    </li>
                  ))}
                </ul>
                <p>
                  已勾 {picked.size} 个，共{" "}
                  {formatBytes(cleanup.items.filter((i: any) => picked.has(i.path)).reduce((a: number, i: any) => a + i.size, 0))}
                  。勾选变了会先按勾选重新生成计划，再确认——确认绑的是最终那份计划。
                </p>
                <ConfirmGate
                  label="确认清理"
                  disabledReason={picked.size === 0 ? "一个都没勾，没什么可清理的。" : undefined}
                  onExecute={() =>
                    run(async () => {
                      const final = await api.cleanupPlan([...picked]);
                      const { confirmation_token } = await api.cleanupConfirm(final.plan_id);
                      const done = await api.cleanupExecute(final.plan_id, confirmation_token);
                      setNotice(`已把 ${done.quarantined.length} 个文件移入隔离区（可复原）`);
                      setCleanup(null);
                      reload();
                    })
                  }
                />
              </>
            )}
          </div>
        )}
        {notice && <p className="ok">{notice}</p>}
        <ErrorBox error={error} />
      </section>
    </>
  );
}

function SettingsPage({ status, jobs, events, runtime, stream, onReconnect }: any) {
  return (
    <>
      <section className="card">
        <h2>侧车</h2>
        {status ? (
          <>
            <p>
              版本 <code>{status.version}</code> · 平台 <code>{status.platform}</code> · 运行方式{" "}
              <code>{runtime || "?"}</code> · 事件流 <code>{stream}</code>
            </p>
            <p className="mono">工作区：{status.workspace}{getBase() && ` · 地址：${getBase()}`}</p>
            <h3>能力（没接的就说没接）</h3>
            <ul>
              <li>
                解压后端：
                {Object.entries(status.capabilities.extract_backends)
                  .map(([k, v]: any) => `${k}${v ? "✓" : "✗"}`)
                  .join(" · ")}
              </li>
              <li>网盘引擎：{status.capabilities.pan_engine.configured ? "已配置" : "未配置"} — {status.capabilities.pan_engine.detail}</li>
              <li>LunaTranslator：{status.capabilities.luna_translator.detail}</li>
              <li>在线搜汉化：{status.capabilities.localization_search.detail}</li>
              <li>M4 数据修改：后端还没有实现，这一轮没接，也没放假页面。</li>
            </ul>
          </>
        ) : (
          <p className="muted">侧车未连接。</p>
        )}
        <TokenForm onSaved={onReconnect} />
        <p className="muted">
          开发模式：先起侧车（GG_AGENT_PORT=8765），再 npm run dev，Vite 会把 /api 和 /events
          代理过去；token 填你给侧车定的那个，或用 VITE_GG_TOKEN。Tauri 里不用填，Rust spawn 时会给。
        </p>
      </section>
      <section className="card">
        <h2>全部任务</h2>
        <JobList jobs={jobs} />
      </section>
      <section className="card">
        <h2>事件流（SSE）</h2>
        {events.length ? (
          <ul className="mono events">
            {events.slice(0, 30).map((e: SidecarEvent, i: number) => (
              <li key={i}>{new Date(e.ts * 1000).toLocaleTimeString()} {e.kind} {JSON.stringify(e.data).slice(0, 160)}</li>
            ))}
          </ul>
        ) : (
          <p className="muted">还没有事件。跑一个下载或解压任务，这里会实时滚。</p>
        )}
      </section>
    </>
  );
}
