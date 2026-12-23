import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Activity, Archive, ArrowDownToLine, Bot, ChevronRight, Eye, EyeOff, HardDrive,
  Languages, Library, PanelLeft, Plus, Search, Settings2, ShieldCheck, Sparkles,
} from "lucide-react";
import type { Game, Job, SidecarStatus } from "../types/api";
import { Appearance, AmbientBackground, useWallpaper, wallStyle } from "./Appearance";
import { Collection, GameDetails, Saves, useLibrary } from "./Collection";
import { AddGame, CommandSearch, Panel, Tasks, WorkspacePicker } from "./Panels";
import { AgentWorkspace, useAgentSession } from "./AgentWorkspace";
import { pages, preferenceKey, readPreferences, visiblePages, type Drawer, type Page, type Preferences } from "./model";
import "./shell.css";

const navigation = [Bot, Library, ArrowDownToLine, Archive, Languages, ShieldCheck, HardDrive, Settings2];

// 助手窗口和主窗口加载的是同一份页面，靠 #assistant 区分；同一文档内改 hash 也要跟着切。
function useStandalone() {
  const [value, setValue] = useState(window.location.hash === "#assistant");
  useEffect(() => {
    const sync = () => setValue(window.location.hash === "#assistant");
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);
  return value;
}

async function openAssistant() {
  if ("__TAURI_INTERNALS__" in window) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("open_assistant");
  } else {
    const popup = window.open("#assistant", "gga-assistant", "popup,width=500,height=730");
    if (!popup) throw new Error();
    popup.focus();
  }
}

interface ShellProps {
  status: SidecarStatus | null;
  connected: boolean;
  stream: string;
  jobs: Job[];
  jobTotal: number;
  updateJob: (job: Job) => void;
  refresh: number;
  connection: ReactNode;
  children: (page: Page, share: string) => ReactNode;
}

export function AppShell({ status, connected, stream, jobs, jobTotal, updateJob, refresh, connection, children }: ShellProps) {
  const [prefs, setPrefs] = useState(readPreferences);
  const [page, setPage] = useState<Page>(prefs.home);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [selected, setSelected] = useState<Game | null>(null);
  const [tone, setTone] = useState<string | null>(null);
  const [selectedTone, setSelectedTone] = useState<string | null>(null);
  const [warning, setWarning] = useState("");
  const [image, setImage] = useWallpaper();
  const standalone = useStandalone();
  const session = useAgentSession();
  const library = useLibrary(connected && !standalone, refresh);
  const content = useRef<HTMLElement>(null);
  const rail = visiblePages(prefs);
  const privacy = prefs.privacy;
  const active = jobs.filter(job => job.status === "running" || job.status === "queued").length;
  function close() { setDrawer(null); setSelected(null); }
  function navigate(next: Page, fromAgent = false) {
    close();
    if (!fromAgent || next !== "获取游戏") session.setShare("");
    setPage(next);
    setWarning("");
    content.current?.scrollTo(0, 0);
  }
  function showGame(game: Game) {
    if (privacy) return;
    setDrawer(null);
    setSelected(game);
  }
  function change(patch: Partial<Preferences>) {
    const next = { ...prefs, ...patch };
    setPrefs(next);
    if (next.privacy) close();
    try { localStorage.setItem(preferenceKey, JSON.stringify(next)); }
    catch { setWarning("本机存储不可用，设置仅在本次窗口有效。"); }
  }
  useEffect(() => {
    const sync = (e: StorageEvent) => {
      if (e.key === preferenceKey) { setPrefs(readPreferences()); close(); }
    };
    const key = (e: KeyboardEvent) => {
      if (!standalone && !privacy && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) {
        e.preventDefault(); setDrawer("search");
      }
    };
    window.addEventListener("storage", sync);
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("storage", sync); window.removeEventListener("keydown", key); };
  }, [privacy, standalone]);
  if (!connected && (drawer === "tasks" || drawer === "add" || drawer === "workspace" || selected)) close();
  function launchAssistant() {
    openAssistant().catch(() => setWarning("无法打开独立窗口，请允许此窗口弹出或在任务面板查看进度。"));
  }
  const showTools = connected && !privacy;
  return <div data-gga="" data-theme={prefs.theme} data-accent={prefs.accent}
    data-power={prefs.power ? "save" : "normal"} data-motion={prefs.motion ? "full" : "reduced"}
    data-privacy={privacy ? "on" : "off"} data-compact={prefs.compact} data-wall={prefs.wallpaper}
    className="workbench" style={wallStyle(prefs, image)}>
    <AmbientBackground tone={privacy ? null : tone ?? selectedTone} />
    {standalone ? <main className="standalone" aria-label="独立助手窗口">
      {!connected ? connection : privacy ? <p>隐私模式已开启，当前对话和任务已隐藏。</p> :
        <AgentWorkspace session={session} jobs={jobs} onJob={updateJob} visible />}
    </main> : <>
      <nav className="rail" aria-label="工作区导航">
        <div className="logo"><img src="/mark.svg" alt="GGA" width="40" height="40" /></div>
        <div className="rail-items">
          {rail.includes(page) && <span className="rail-pill" aria-hidden="true" style={{ transform: `translateY(${rail.indexOf(page) * 100}%)` }} />}
          {rail.map(name => {
            const i = pages.indexOf(name);
            const Icon = navigation[i];
            return <button key={name} aria-label={name} title={name} aria-current={page === name ? "page" : undefined}
              onClick={() => navigate(name)}><Icon size={21} strokeWidth={1.7} /><span>{["Agent", "游戏库", "获取", "解压", "翻译", "存档", "存储", "设置"][i]}</span></button>;
          })}
        </div>
        <button className="icon rail-toggle" title="切换紧凑侧栏" aria-label="切换紧凑侧栏" aria-pressed={prefs.compact} onClick={() => change({ compact: !prefs.compact })}><PanelLeft size={17} /></button>
      </nav>
      <header className="bar">
        <strong className="wordmark">GGA</strong>
        <span className="location"><ChevronRight size={15} />{privacy ? "隐私模式" : page}</span>
        <button className="location" title="切换工作区" aria-label="切换工作区" disabled={privacy} onClick={() => setDrawer("workspace")}><ChevronRight size={15} />{privacy ? "本地空间" : workspace ?? "工作区"}</button>
        <button className="search-bar" aria-label="全局搜索" disabled={privacy} onClick={() => setDrawer("search")}>
          <Search size={17} /><span>搜索游戏或交给 Agent</span><kbd>{navigator.platform.includes("Mac") ? "⌘ K" : "Ctrl K"}</kbd>
        </button>
        <button className="icon" title="添加游戏" aria-label="快速添加" disabled={!showTools} onClick={() => setDrawer("add")}><Plus size={20} /></button>
        <button className="icon" title="隐私模式" aria-label="隐私模式" aria-pressed={privacy} onClick={() => change({ privacy: !privacy })}>{privacy ? <EyeOff size={18} /> : <Eye size={18} />}</button>
        <button className="icon" title="任务与审批" aria-label="任务与审批" disabled={!connected} onClick={() => setDrawer("tasks")}><Activity size={19} />{active > 0 && <b>{active}</b>}</button>
      </header>
      <main className="stage" ref={content} aria-label={page}>
        <div className={page === "Agent" ? "stage-inner agent-stage" : "stage-inner"}>
          {warning && <p role="alert">{warning}</p>}
          {page !== "游戏库" && page !== "Agent" && <h1>{page}</h1>}
          {showTools && <AgentWorkspace session={session} visible={page === "Agent"} jobs={jobs} onJob={updateJob} popOut={launchAssistant} navigate={next => navigate(next, true)} />}
          {page === "设置" && <Appearance prefs={prefs} change={change} image={image} setImage={setImage} />}
          {!connected && connection}
          {connected && privacy && page !== "游戏库" && <section className="card"><h2>隐私模式已开启</h2>
            <p>游戏名称、路径和操作详情已隐藏。</p><button onClick={() => change({ privacy: false })}>退出隐私模式</button></section>}
          {connected && page === "游戏库" && <Collection {...library} privacy={privacy} grid={prefs.grid}
            setGrid={grid => change({ grid })} changePage={navigate} add={() => setDrawer("add")}
            setTone={setTone} setSelectionTone={setSelectedTone} showGame={showGame} />}
          {showTools && page === "存档" && <Saves games={library.games} />}
          {showTools && children(page, session.share)}
        </div>
      </main>
      <footer className="status-line"><span><i data-online={connected} />{connected ? "本地服务已连接" : "本地服务未连接"}</span>
        {connected && <button onClick={() => setDrawer("tasks")}>{active ? `${active} 个任务进行中` : "任务中心"}</button>}
        <span>{connected && stream !== "connected" ? "事件流未连接 · 定时刷新" : ""}</span>
        <span>{status ? `${status.platform === "darwin" ? "macOS" : status.platform === "win32" ? "Windows" : status.platform} · v${status.version}` : "GG-Agent"}</span></footer>
      {drawer === "tasks" && <Panel title="任务与审批" onClose={close}>
        <Tasks jobs={jobs} total={jobTotal} privacy={privacy} onChange={updateJob} />
        <p className="muted">清理与卸载请到存储页核对范围。通用审批尚未接入。</p>
        <button onClick={launchAssistant}><Sparkles size={16} />打开独立助手</button>
      </Panel>}
      {drawer === "search" && !privacy && <Panel center title="搜索与命令" onClose={close}>
        <CommandSearch games={connected ? library.games : []} navigate={navigate} showGame={showGame}
          ask={showTools && !session.busy ? query => { navigate("Agent"); session.send(query); } : undefined} />
      </Panel>}
      {drawer === "add" && showTools && <Panel center title="添加游戏" onClose={close}><AddGame navigate={navigate} scan={library.scan} /></Panel>}
      {drawer === "workspace" && !privacy && <Panel title="切换工作区" onClose={close}>
        <WorkspacePicker current={status?.workspace ?? ""} />
      </Panel>}
      {selected && showTools && <Panel title="游戏详情" onClose={close}>
        {/* 按路径重建：换一款游戏时不带上一次的体检结论。 */}
        <GameDetails key={selected.path} game={selected} onManage={() => navigate("存储与清理")}
          onUpdated={result => {
            setSelected(prev => prev && prev.path === result.path ? { ...prev, ...result.meta, cover: result.cover } : prev);
            library.reload();
          }} />
      </Panel>}
    </>}
  </div>;
}
