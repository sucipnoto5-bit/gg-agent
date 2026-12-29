import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Activity, ArrowRight, Bot, Download, FileArchive, FolderSearch, RotateCcw, Search, Square, X } from "lucide-react";
import { FriendlyEmptyState, SecretField, TaskStatusBadge, ToolCallLine } from "../components";
import type { Game, Job, WorkspacesInfo, RecentWorkspace } from "../types/api";
import { api, errorText, SidecarError } from "../api";
import { tZh, useT, type T } from "../i18n";
import { pwdLibraryFlags, usePwdLibrary } from "./pwdLibrary";
import {
  historyNote, pages, taskActions, taskDetail, taskDisplay, taskFilterMatches, taskFilters, taskKindLabel,
  type Page, type TaskFilter,
} from "./model";

export function Panel({ title, onClose, children, center = false, wide = false }: {
  title: string; onClose: () => void; children: ReactNode; center?: boolean; wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  const t = useT();
  useEffect(() => {
    const dialog = ref.current!;
    const previous = document.activeElement;
    dialog.showModal();
    dialog.querySelector("input")?.focus();
    return () => {
      dialog.close();
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);
  return <dialog ref={ref} className={`gga-panel ${center ? "center-panel" : "drawer"}${wide ? " wide-panel" : ""}`} aria-labelledby={id}
    onCancel={e => { e.preventDefault(); onClose(); }}
    onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="panel-content">
      <header><h2 id={id}>{title}</h2><button className="icon" aria-label={t("关闭面板")} onClick={onClose}><X size={19} /></button></header>
      {children}
    </div>
  </dialog>;
}

export function CommandSearch({ navigate, games, showGame, ask }: {
  navigate: (page: Page) => void; games: Game[]; showGame: (game: Game) => void; ask?: (query: string) => void;
}) {
  const [query, setQuery] = useState("");
  const t = useT();
  const matches = (s: string) => s.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
  const filtered = games.filter(g => matches(g.name)).slice(0, 24);
  const commands = pages.filter(matches);
  return <div className="command-list">
    <label className="query"><Search size={17} /><input aria-label={t("搜索游戏或输入指令")} placeholder={t("搜索游戏、页面，或输入指令")} value={query} onChange={e => setQuery(e.target.value)}
      onKeyDown={e => {
        if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
        e.preventDefault(); // 关闭弹窗会归还焦点，避免回车再触发原来的导航按钮。
        if (filtered.length) showGame(filtered[0]); else if (commands.length) navigate(commands[0]);
        else if (query.trim()) ask?.(query);
      }} /></label>
    {ask && query.trim() && <button onClick={() => ask(query)}><Bot size={17} />{t("交给 Agent")}<ArrowRight size={15} /></button>}
    {filtered.length > 0 && <h3>{t("本地游戏")}</h3>}
    {filtered.map(game => <button key={game.path} onClick={() => showGame(game)}>{game.name}<ArrowRight size={15} /></button>)}
    {commands.length > 0 && <h3>{t("前往")}</h3>}
    {commands.map(item => <button key={item} onClick={() => navigate(item)}>{t(item)}<ArrowRight size={15} /></button>)}
    {!filtered.length && !commands.length && !ask && <p>{t("没有找到匹配的游戏或页面。")}</p>}
  </div>;
}

export function AddGame({ navigate, scan }: { navigate: (page: Page) => void; scan: () => Promise<void> }) {
  const t = useT();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  return <div className="add-options">
    <button onClick={() => navigate("获取游戏") /* i18n:ignore 页面 id */}><Download /><span><strong>{t("粘贴下载链接")}</strong>{t("从直链或网盘分享文案开始")}</span><ArrowRight /></button>
    <button onClick={() => navigate("解压") /* i18n:ignore 页面 id */}><FileArchive /><span><strong>{t("从压缩包添加")}</strong>{t("选择工作区内的文件，预览后解压")}</span><ArrowRight /></button>
    <button disabled={busy} onClick={async () => {
      setBusy(true);
      try { await scan(); navigate("游戏库" /* i18n:ignore 页面 id */); }
      catch { setNotice(t("扫描失败，请检查工作区。")); }
      finally { setBusy(false); }
    }}><FolderSearch /><span><strong>{t("扫描游戏区")}</strong>{t("识别已放入 games 目录的游戏")}</span><ArrowRight /></button>
    {notice && <p role="alert">{notice}</p>}
  </div>;
}

// 取消与重试的失败只给受控说明，不回显后端原文；其余沿用统一错误文本。
function actionFailure(e: unknown, t: T = tZh): string {
  if (e instanceof SidecarError) {
    const known: Record<string, string> = {
      job_not_cancellable: t("任务已经结束，不需要取消。"),
      job_not_retryable: t("只有失败或已取消的任务可以重试。"),
      retry_unsupported: t("这个任务没有保存重试所需的参数，请到对应页面重新发起。"),
      password_required: t("密码仍然不对，请确认后再试，或到解压页处理。"),
      workspace_switching: t("正在切换工作区，稍后再试。"),
    };
    if (known[e.code]) return known[e.code];
  }
  return errorText(e);
}

export function TaskActions({ job, onChange }: { job: Job; onChange: (job: Job) => void }) {
  const t = useT();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [password, setPassword] = useState("");
  const { cancel, retry } = taskActions(job);
  // 社区密码库跟着本机开关走：没开就不带标记，侧车不联网（隐私模式下整个 TaskActions 不渲染）。
  const library = usePwdLibrary();
  // 密码不落库：password_required 失败的解压任务，重试时在这里补，只进请求体。
  const needsPassword = retry && job.kind === "extract" && job.error?.code === "password_required";
  async function run(action: "cancel" | "retry") {
    setBusy(true);
    setFailure("");
    setConfirming(false);
    try {
      const result = action === "cancel" ? await api.cancelJob(job.id)
        : await api.retryJob(job.id, { ...(password ? { password } : {}), ...pwdLibraryFlags(library) });
      onChange(result.job);
      setPassword("");
    } catch (e) {
      setFailure(actionFailure(e, t));
    } finally {
      setBusy(false);
    }
  }
  if (!cancel && !retry) return null;
  return <div className="task-actions">
    {needsPassword && <SecretField label={t("解压密码")} value={password} onChange={setPassword} placeholder={t("重试时使用的密码")} disabled={busy} />}
    {cancel && (confirming ?
      <><button className="primary" disabled={busy} onClick={() => run("cancel")}><Square size={15} />{t("确认取消")}</button>
        <button disabled={busy} onClick={() => setConfirming(false)}>{t("继续运行")}</button></> :
      <button disabled={busy} onClick={() => setConfirming(true)}><Square size={15} />{t("取消任务")}</button>)}
    {retry && <button disabled={busy} onClick={() => run("retry")}><RotateCcw size={15} />{t("重试")}</button>}
    {failure && <p role="alert">{failure}</p>}
  </div>;
}

export function Tasks({ jobs, total, privacy, onChange }: {
  jobs: Job[]; total?: number; privacy: boolean; onChange: (job: Job) => void;
}) {
  const t = useT();
  const [filter, setFilter] = useState<TaskFilter>("全部" /* i18n:ignore 筛选数据标识 */);
  const filtered = jobs.filter(job => taskFilterMatches(job, filter));
  return <section className="task-feed">
    <div className="choices">{taskFilters.map(key =>
      <button key={key} aria-pressed={key === filter} onClick={() => setFilter(key)}>{t(key)}</button>)}</div>
    {filtered.length === 0 && <FriendlyEmptyState icon={<Activity />}
      title={filter === "全部" /* i18n:ignore 筛选数据标识 */ ? t("暂无后台任务") : t("没有符合条件的任务")}
      description={t("下载和解压进度会显示在这里。")} />}
    {filtered.map(job => {
      // 隐私模式下看不清是哪个任务，取消和重试要求先退出隐私模式。
      const actionable = taskActions(job).cancel || taskActions(job).retry;
      return <article key={job.id}>
        <div className="task-row"><strong>{privacy ? t("本地任务") : job.label}</strong><TaskStatusBadge {...taskDisplay(job, t)} /></div>
        {job.status === "running" && job.progress !== null && <progress max={1} value={job.progress} aria-label={t("任务进度")} />}
        <ToolCallLine summary={privacy ? t("本地后台任务") : taskDetail(job, t)}
          details={`${taskKindLabel(job.kind, t)} · ${new Date(job.created_at * 1000).toLocaleString()}${job.retry_of ? ` · ${t("重试自早前任务")}` : ""}`} />
        {actionable && !privacy && <TaskActions job={job} onChange={onChange} />}
      </article>;
    })}
    <p className="muted">{historyNote(total, jobs.length, t)}</p>
  </section>;
}

function workspaceError(e: unknown, t: T = tZh): string {
  if (e instanceof SidecarError) {
    if (e.code === "workspace_busy") {
      const raw = (e.details as { running_jobs?: unknown }).running_jobs;
      const jobs = Array.isArray(raw) ? raw as { label?: string }[] : [];
      const names = jobs.map(j => j.label).filter((s): s is string => !!s).slice(0, 3).join(t("、"));
      const running = names ? t("进行中：{names}", { names }) : "";
      return `${t("还有任务在跑，先等它结束或在任务中心取消再切换。")}${running}`;
    }
    const known: Record<string, string> = {
      workspace_not_found: t("这个目录不存在。切换只打开已有目录，不会替你新建。"),
      workspace_not_directory: t("这个路径不是目录。"),
      workspace_not_writable: t("这个目录不可写，换一个位置或检查权限。"),
      workspace_zone_conflict: t("目标目录里被文件占用了 downloads/extracted/games/backups 或 gg_agent.db。"),
      invalid_workspace_path: t("请填写工作区目录的绝对路径。"),
      workspace_init_failed: t("初始化新工作区失败，仍停在原工作区。"),
    };
    if (known[e.code]) return known[e.code];
  }
  return errorText(e);
}

// 切换工作区（issue #60）：只列已有目录，不创建；有任务在跑时后端 409，不打断任务。
export function WorkspacePicker({ current }: { current: string }) {
  const t = useT();
  const [info, setInfo] = useState<WorkspacesInfo | null>(null);
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  useEffect(() => {
    let active = true;
    api.workspaces().then((d) => { if (active) setInfo(d); })
      .catch((e) => { if (active) setError(errorText(e)); });
    return () => { active = false; };
  }, []);
  async function open(target: string) {
    const wanted = target.trim();
    if (!wanted) return;
    setBusy(wanted);
    setError("");
    setNotice("");
    try {
      const result = await api.openWorkspace(wanted);
      if (!result.switched) {
        setInfo(result);
        setNotice(t("已经在这个工作区，未切换。"));
      } else {
        setNotice(t("已切换到 {name}，正在刷新…", { name: result.current }));
        window.location.reload();
      }
    } catch (e) {
      setError(workspaceError(e, t));
    } finally {
      setBusy("");
    }
  }
  const recent: RecentWorkspace[] = info?.recent ?? [];
  return <div className="workspace-picker">
    <p className="muted">{t("当前工作区：")}<span className="mono">{info?.current ?? current}</span></p>
    <p className="muted">{t("切换只打开已有目录；有任务在跑时不会切换，也不会打断任务。")}</p>
    <div className="row">
      <input aria-label={t("工作区路径")} placeholder={t("工作区绝对路径")} value={path} onChange={e => setPath(e.target.value)} />
      <button disabled={!path.trim() || !!busy} onClick={() => void open(path)}>{t("切换到此目录")}</button>
    </div>
    <h3>{t("最近打开")}</h3>
    {recent.length === 0 ? <p className="muted">{t("还没有可切换的工作区记录。")}</p> :
      <ul className="workspace-list">{recent.map(w => <li key={w.path}>
        <div><strong>{w.name}</strong> <span className="muted mono">{w.path}</span></div>
        <div className="muted">
          {w.is_current ? t("当前工作区") : w.exists ? t("可用") : t("目录不存在")}
          {w.last_opened_at ? ` · ${t("上次 {date}", { date: new Date(w.last_opened_at * 1000).toLocaleDateString() })}` : ""}
        </div>
        {w.warnings.map(item => <p key={item.id} className="muted">{item.message}{item.suggestion ? ` ${item.suggestion}` : ""}</p>)}
        <button disabled={w.is_current || !w.exists || !!busy} onClick={() => void open(w.path)}>
          {busy === w.path ? t("切换中…") : w.is_current ? t("当前") : t("切换")}
        </button>
      </li>)}
    </ul>}
    {info?.warnings.map(item => <p key={item.id} className="muted">{item.message}{item.suggestion ? ` ${item.suggestion}` : ""}</p>)}
    {notice && <p className="ok">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </div>;
}
