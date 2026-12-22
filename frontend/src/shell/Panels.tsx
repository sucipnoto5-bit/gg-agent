import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Activity, ArrowRight, Bot, Download, FileArchive, FolderSearch, Search, X } from "lucide-react";
import { FriendlyEmptyState, TaskStatusBadge, ToolCallLine } from "../components";
import type { Game, Job } from "../types/api";
import { pages, taskDetail, taskDisplay, type Page } from "./model";

export function Panel({ title, onClose, children, center = false }: {
  title: string; onClose: () => void; children: ReactNode; center?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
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
  return <dialog ref={ref} className={`gga-panel ${center ? "center-panel" : "drawer"}`} aria-labelledby={id}
    onCancel={e => { e.preventDefault(); onClose(); }}
    onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    <div className="panel-content">
      <header><h2 id={id}>{title}</h2><button className="icon" aria-label="关闭面板" onClick={onClose}><X size={19} /></button></header>
      {children}
    </div>
  </dialog>;
}

export function CommandSearch({ navigate, games, showGame, ask }: {
  navigate: (page: Page) => void; games: Game[]; showGame: (game: Game) => void; ask?: (query: string) => void;
}) {
  const [query, setQuery] = useState("");
  const matches = (s: string) => s.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
  const filtered = games.filter(g => matches(g.name)).slice(0, 24);
  const commands = pages.filter(matches);
  return <div className="command-list">
    <label className="query"><Search size={17} /><input aria-label="搜索游戏或输入指令" placeholder="搜索游戏、页面，或输入指令" value={query} onChange={e => setQuery(e.target.value)}
      onKeyDown={e => {
        if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
        e.preventDefault(); // 关闭弹窗会归还焦点，避免回车再触发原来的导航按钮。
        if (filtered.length) showGame(filtered[0]); else if (commands.length) navigate(commands[0]);
        else if (query.trim()) ask?.(query);
      }} /></label>
    {ask && query.trim() && <button onClick={() => ask(query)}><Bot size={17} />交给 Agent<ArrowRight size={15} /></button>}
    {filtered.length > 0 && <h3>本地游戏</h3>}
    {filtered.map(game => <button key={game.path} onClick={() => showGame(game)}>{game.name}<ArrowRight size={15} /></button>)}
    {commands.length > 0 && <h3>前往</h3>}
    {commands.map(item => <button key={item} onClick={() => navigate(item)}>{item}<ArrowRight size={15} /></button>)}
    {!filtered.length && !commands.length && !ask && <p>没有找到匹配的游戏或页面。</p>}
  </div>;
}

export function AddGame({ navigate, scan }: { navigate: (page: Page) => void; scan: () => Promise<void> }) {
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  return <div className="add-options">
    <button onClick={() => navigate("获取游戏")}><Download /><span><strong>粘贴下载链接</strong>从直链或网盘分享文案开始</span><ArrowRight /></button>
    <button onClick={() => navigate("解压")}><FileArchive /><span><strong>从压缩包添加</strong>选择工作区内的文件，预览后解压</span><ArrowRight /></button>
    <button disabled={busy} onClick={async () => {
      setBusy(true);
      try { await scan(); navigate("游戏库"); }
      catch { setNotice("扫描失败，请检查工作区。"); }
      finally { setBusy(false); }
    }}><FolderSearch /><span><strong>扫描游戏区</strong>识别已放入 games 目录的游戏</span><ArrowRight /></button>
    {notice && <p role="alert">{notice}</p>}
  </div>;
}

export function Tasks({ jobs, privacy }: { jobs: Job[]; privacy: boolean }) {
  const [filter, setFilter] = useState<"全部" | "进行中" | "需处理">("全部");
  const filtered = jobs.filter(job => {
    const { state } = taskDisplay(job);
    return filter === "全部" || (filter === "进行中" ? state === "working" || state === "idle" : state === "blocked" || state === "needs_you");
  });
  return <section className="task-feed">
    <div className="choices">{(["全部", "进行中", "需处理"] as const).map(key =>
      <button key={key} aria-pressed={key === filter} onClick={() => setFilter(key)}>{key}</button>)}</div>
    {filtered.length === 0 && <FriendlyEmptyState icon={<Activity />} title={filter === "全部" ? "暂无后台任务" : "没有符合条件的任务"} description="下载和解压进度会显示在这里。" />}
    {filtered.map(job => <article key={job.id}>
      <div className="task-row"><strong>{privacy ? "本地任务" : job.label}</strong><TaskStatusBadge {...taskDisplay(job)} /></div>
      {job.status === "running" && job.progress !== null && <progress max={1} value={job.progress} aria-label="任务进度" />}
      <ToolCallLine summary={taskDetail(job)} details={`${job.kind === 'extract' ? '解压' : '下载'} · ${new Date(job.created_at * 1000).toLocaleTimeString()}`} />
    </article>)}
    <p className="muted">仅显示本次服务运行期间最近的 100 个任务。</p>
  </section>;
}
