import { useEffect, useRef, useState, type ReactNode } from "react";
import { LanguageMenu } from "../i18n/LanguageMenu";
import { useT } from "../i18n";
import {
  Archive, ArrowDownToLine, Bot, ChevronRight, Eye, HardDrive,
  Languages, Library, PanelLeft, Plus, Search, Settings2,
} from "lucide-react";
import type { Game, Job, SidecarStatus } from "../types/api";
import { Appearance, AmbientBackground, useWallpapers, wallStyle } from "./Appearance";
import { Collection, GameDetails, useLibrary } from "./Collection";
import { AddGame, CommandSearch, Panel, Tasks, WorkspacePicker } from "./Panels";
import { AgentWorkspace, useAgentSession } from "./AgentWorkspace";
import { pageNavName, pages, preferenceKey, readPreferences, visiblePages, type Drawer, type Page, type Preferences } from "./model";
import { resolveActiveWall } from "./wallpaper";
import { useWallpaperZen } from "./wallZen";
import { useWallpaperUninstall, WallpaperUninstallLayer } from "./WallpaperUninstall";
import "./shell.css";

const navigation = [Bot, Library, ArrowDownToLine, Archive, Languages, HardDrive, Settings2];

interface ShellProps {
  status: SidecarStatus | null;
  connected: boolean;
  stream: string;
  jobs: Job[];
  jobTotal: number;
  updateJob: (job: Job) => void;
  refresh: number;
  connection: ReactNode;
  children: (page: Page, share: string, privacy: boolean) => ReactNode;
}

export function AppShell({ status, connected, stream, jobs, jobTotal, updateJob, refresh, connection, children }: ShellProps) {
  const t = useT();
  const [prefs, setPrefs] = useState(readPreferences);
  // 异步长任务（壁纸大文件上传等）完成后调用 change，必须基于最新偏好合并，不能拿旧闭包覆盖上传期间改的设置
  const prefsRef = useRef(prefs);
  useEffect(() => { prefsRef.current = prefs; });
  const [page, setPage] = useState<Page>(prefs.home);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [selected, setSelected] = useState<Game | null>(null);
  const [tone, setTone] = useState<string | null>(null);
  const [selectedTone, setSelectedTone] = useState<string | null>(null);
  const [warning, setWarning] = useState("");
  const [walls, setWalls, uploads, setUploads] = useWallpapers();
  const rawWall = resolveActiveWall(prefs, walls);
  const session = useAgentSession();
  const library = useLibrary(connected, refresh);
  const content = useRef<HTMLElement>(null);
  const rail = visiblePages(prefs);
  const privacy = prefs.privacy;
  const uninstall = useWallpaperUninstall({ walls, setWalls, prefs, change });
  const deletingSet = new Set(uninstall.deletingIds);
  const wall = rawWall?.id && deletingSet.has(rawWall.id) ? null : rawWall;
  const zen = useWallpaperZen(prefs.wallZen, prefs.wallZenDelay, privacy || prefs.wallpaper === "local" && !wall);
  const active = jobs.filter(job => job.status === "running" || job.status === "queued").length;
  function close() { setDrawer(null); setSelected(null); }
  function navigate(next: Page, fromAgent = false) {
    close();
    if (!fromAgent || next !== "获取游戏") session.setShare(""); // i18n:ignore 页面 id 比较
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
    const next = { ...prefsRef.current, ...patch };
    prefsRef.current = next;
    setPrefs(next);
    if (next.privacy) close();
    try { localStorage.setItem(preferenceKey, JSON.stringify(next)); }
      catch { setWarning(t("本机存储不可用，设置仅在本次窗口有效。")); }
  }
  useEffect(() => {
    const sync = (e: StorageEvent) => {
      if (e.key === preferenceKey) {
        const fresh = readPreferences();
        prefsRef.current = fresh;
        setPrefs(fresh);
        close();
      }
    };
    const key = (e: KeyboardEvent) => {
      if (!privacy && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) {
        e.preventDefault(); setDrawer("search");
      }
    };
    window.addEventListener("storage", sync);
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("storage", sync); window.removeEventListener("keydown", key); };
  }, [privacy]);
  if (!connected && (drawer === "tasks" || drawer === "add" || drawer === "workspace" || selected)) close();
  const showTools = connected && !privacy;
  return <div data-gga="" data-theme={prefs.theme} data-accent={prefs.accent}
    data-power={prefs.power ? "save" : "normal"} data-motion={prefs.motion ? "full" : "reduced"}
    data-privacy={privacy ? "on" : "off"} data-compact={prefs.compact} data-wall={prefs.wallpaper}
    data-fit={prefs.bgFit}
    data-zen={zen ? "on" : "off"}
    className="workbench" style={wallStyle(prefs, wall)}>
    <AmbientBackground tone={privacy ? null : tone ?? selectedTone} prefs={prefs} wall={wall} />
    <>
      <nav className="rail" aria-label={t("工作区导航")}>
        <div className="logo"><img src="/mark.svg" alt="GGA" width="40" height="40" /></div>
        <div className="rail-items">
          {rail.includes(page) && <span className="rail-pill" aria-hidden="true" style={{ transform: `translateY(${rail.indexOf(page) * 100}%)` }} />}
          {rail.map(name => {
            const i = pages.indexOf(name);
            const Icon = navigation[i];
            return <button key={name} aria-label={t(name)} title={t(name)} aria-current={page === name ? "page" : undefined}
              onClick={() => navigate(name)}><Icon size={21} strokeWidth={1.7} /><span>{pageNavName(name, t)}</span></button>;
          })}
        </div>
        <button className="icon rail-toggle" title={t("切换紧凑侧栏")} aria-label={t("切换紧凑侧栏")} aria-pressed={prefs.compact} onClick={() => change({ compact: !prefs.compact })}><PanelLeft size={17} /></button>
      </nav>
      <header className="bar">
        <strong className="wordmark">GGA</strong>
        <span className="location"><ChevronRight size={15} />{t(page)}</span>
        <button className="search-bar" aria-label={t("全局搜索")} onClick={() => setDrawer("search")}>
          <Search size={17} /><span>{t("搜索游戏或交给 Agent")}</span><kbd>{navigator.platform.includes("Mac") ? "⌘ K" : "Ctrl K"}</kbd>
        </button>
        <button className="icon" title={t("添加游戏")} aria-label={t("快速添加")} disabled={!connected} onClick={() => setDrawer("add")}><Plus size={20} /></button>
        <LanguageMenu onBeforeOpen={close} />
        <button className="icon" title={t("隐私模式")} aria-label={t("隐私模式")} aria-pressed={privacy} onClick={() => change({ privacy: !privacy })}><Eye size={18} /></button>
      </header>
      <main className="stage" ref={content} aria-label={t(page)}>
        <div className={page === "Agent" ? "stage-inner agent-stage" : "stage-inner"}>
          {warning && <p role="alert">{warning}</p>}
          {page !== "游戏库" /* i18n:ignore 页面 id 比较 */ && page !== "Agent" && <h1>{t(page)}</h1>}
          {connected && <AgentWorkspace session={privacy ? { ...session, turns: [] } : session} privacy={privacy}
            visible={page === "Agent"} jobs={jobs} onJob={updateJob} navigate={next => navigate(next, true)} />}
          {page === "设置" /* i18n:ignore 页面 id 比较 */ && <Appearance prefs={prefs} change={change} walls={walls} setWalls={setWalls}
            uploads={uploads} setUploads={setUploads}
            removals={uninstall.byWall} onRemoveWallpaper={uninstall.startRemoval}
            onOpenJobForWall={uninstall.openModalForWallpaper} />}
          {!connected && connection}
          {connected && page === "游戏库" /* i18n:ignore 页面 id 比较 */ && <Collection {...library} privacy={privacy} grid={prefs.grid}
            setGrid={grid => change({ grid })} changePage={navigate} add={() => setDrawer("add")}
            setTone={setTone} setSelectionTone={setSelectedTone} showGame={showGame} />}
          {connected && children(page, session.share, privacy)}
        </div>
      </main>
      <footer className="status-line"><span><i data-online={connected} />{connected ? t("已连接") : t("未连接")}</span>
        {connected && <button onClick={() => setDrawer("tasks")}>{active ? t("{count} 个任务进行中", { count: active }) : t("任务中心")}</button>}
        <span>{connected && stream !== "connected" ? t("事件流未连接 · 定时刷新") : ""}</span>
        <span>{status ? `${status.platform === "darwin" ? "macOS" : status.platform === "win32" ? "Windows" : status.platform} · v${status.version}` : "GG-Agent"}</span></footer>
      {drawer === "tasks" && <Panel title={t("任务与审批")} onClose={close}>
        <Tasks jobs={jobs} total={jobTotal} privacy={privacy} onChange={updateJob} />
        <p className="muted">{t("清理与卸载请到存储页核对范围。通用审批尚未接入。")}</p>
      </Panel>}
      {drawer === "search" && !privacy && <Panel center title={t("搜索与命令")} onClose={close}>
        <CommandSearch games={connected && !privacy ? library.games : []} navigate={navigate} showGame={showGame}
          ask={showTools && !session.busy ? query => { navigate("Agent"); session.send(query); } : undefined} />
      </Panel>}
      {drawer === "add" && showTools && <Panel center title={t("添加游戏")} onClose={close}><AddGame navigate={navigate} scan={library.scan} /></Panel>}
      {drawer === "workspace" && !privacy && <Panel title={t("切换工作区")} onClose={close}>
        <WorkspacePicker current={status?.workspace ?? ""} />
      </Panel>}
      {selected && showTools && <Panel title={t("游戏详情")} onClose={close}>
        {/* 按路径重建：换一款游戏时不带上一次的体检结论。 */}
        <GameDetails key={selected.path} game={selected} onManage={() => navigate("存储与清理") /* i18n:ignore 页面 id */}
          onUpdated={result => {
            setSelected(prev => prev && prev.path === result.path ? { ...prev, ...result.meta, cover: result.cover } : prev);
            library.reload();
          }} />
      </Panel>}
      <WallpaperUninstallLayer ctrl={uninstall} />
    </>
  </div>;
}
