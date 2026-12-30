import { useEffect, useState } from "react";
import {
  ArrowRight, BookOpen, ExternalLink, LayoutGrid, List, Play, Plus, ScanLine, Search,
  ShieldCheck, Sparkles, Stethoscope,
} from "lucide-react";
import { api, errorText, formatBytes } from "../api";
import { launchPlanErrorText } from "./launchPlanError";
import { FriendlyEmptyState, GameCoverCard, PrelaunchReportView, Skeleton } from "../components";
import { useT } from "../i18n";
import type {
  Game, GameMetaResult, LaunchPlan, LaunchResult, PatchCheckResponse, PatchEdition, PrelaunchReport, VndbMatch,
} from "../types/api";
import {
  launchResultLine, launchToolName, patchAnnotationLine, patchCompatHeadline, playtimeText, unityXunityLine, vndbCandidateLine,
  vndbReleaseLine, vndbSourceNote, vndbStatusLabel, vndbStatusLine, type Page,
} from "./model";

// 在 VNDB 核对条目：Tauri 里走 shell 插件开系统浏览器，浏览器开发模式开新标签。
async function openExternal(url: string) {
  const w = globalThis as Record<string, unknown>;
  if (w.__TAURI_INTERNALS__) {
    const { open } = await import("@tauri-apps/plugin-shell");
    await open(url);
  } else {
    window.open(url, "_blank", "noopener,noreferrer");
  }
}

export function Collection({ games, loading, error, grid, setGrid, changePage, add, scan, privacy,
  setTone, setSelectionTone, showGame }: {
  games: Game[]; loading: boolean; error: string; grid: boolean; setGrid: (grid: boolean) => void;
  changePage: (page: Page) => void; add: () => void; scan: () => Promise<void>; privacy: boolean;
  setTone: (tone: string | null) => void; setSelectionTone: (tone: string) => void;
  showGame: (game: Game) => void;
}) {
  const t = useT();
  const [filter, setFilter] = useState<"all" | "installed" | "missing">("all");
  const [choice, setChoice] = useState<string>();
  const [scanning, setScanning] = useState(false);
  const [notice, setNotice] = useState("");
  const missing = games.filter(game => !game.exists).length;
  const shown = games.filter(game => filter === "all" || game.exists === (filter === "installed"));
  // 封面图数据不在列表响应里（issue #58）：列表只报来源，有真封面的
  // 再逐款取 meta 的 data_url。隐私模式不取图，卡片继续占位隐藏。
  const [covers, setCovers] = useState<Record<string, string>>({});
  useEffect(() => {
    if (privacy) return;
    let active = true;
    const wanted = games.filter(game => game.cover && game.cover.source !== "placeholder");
    void Promise.all(wanted.map(async game => {
      try {
        const result = await api.gameMeta(game.name);
        if (active && result.cover.data_url) {
          setCovers(prev => ({ ...prev, [game.path]: result.cover.data_url as string }));
        }
      } catch { /* 取不到封面就留占位图，不堵游戏库 */ }
    }));
    return () => { active = false; };
  }, [games, privacy]);
  async function rescan() {
    setScanning(true);
    setNotice("");
    try { await scan(); setNotice(t("扫描完成")); }
    catch { setNotice(t("扫描失败，请检查游戏目录是否可用。")); }
    finally { setScanning(false); }
  }
  return <>
    <section className="horizon">
      <div className="hero-copy">
        <div className="eyebrow"><span /> GG-AGENT　/　LIBRARY</div>
        <h1>{t("游戏库")}</h1>
        <p>{privacy ? t("浏览与管理本机游戏收藏") : error ? t("暂时无法读取游戏库") : loading ? t("正在读取本地游戏…") : games.length ? t("已收录 {total} 款游戏　·　{installed} 款在本机", { total: games.length, installed: games.length - missing }) : t("从已有游戏或压缩包开始，建立你的本地收藏。")}</p>
        <div className="hero-actions">
          <button className="primary" disabled={privacy} onClick={add}><Plus size={18} />{t("添加游戏")}</button>
          <button className="frost" onClick={rescan} disabled={privacy || scanning}><ScanLine size={17} />{scanning ? t("扫描中…") : t("扫描游戏区")}</button>
        </div>
      </div>
    </section>
    <div className="shelf-controls">
      <h2>{t("我的收藏")}</h2>
      <select aria-label={t("筛选游戏")} value={filter} onChange={e => setFilter(e.target.value as typeof filter)}>
        <option value="all">{t("全部游戏")}</option><option value="installed">{t("本机已安装")}</option><option value="missing">{t("目录缺失")}</option>
      </select>
      <span role="status" className="muted">{notice}</span>
      <div className="segmented">
        <button aria-label={t("海报视图")} aria-pressed={grid} onClick={() => setGrid(true)}><LayoutGrid size={17} /></button>
        <button aria-label={t("列表视图")} aria-pressed={!grid} onClick={() => setGrid(false)}><List size={18} /></button>
      </div>
    </div>
    {loading ? <Skeleton height={185} /> : error ? <p role="alert">{error}</p> : !shown.length ?
      <FriendlyEmptyState icon={<BookOpen />} title={games.length ? t("没有匹配的游戏") : t("还没有收录游戏")}
        description={games.length ? t("切换筛选条件查看其他游戏。") : t("把游戏文件夹放进工作区的 games 目录后扫描，或从解压页加入游戏。")}
        actionLabel={privacy ? undefined : games.length ? t("查看全部") : t("前往解压")}
        onAction={() => {
          if (games.length) setFilter("all"); else changePage("解压"); // i18n:ignore 页面 id，跳转目标标识，显示文字在别处经 t() 翻译
        }} /> :
      <div className={grid ? "cover-grid" : "game-rows"}>
        {shown.map(game => grid ?
          <GameCoverCard key={game.path} privacy={privacy} title={game.title ?? game.name}
            cover={covers[game.path]}
            subtitle={game.exists ? t("已安装  ·  {size}", { size: formatBytes(game.size_bytes) }) : t("目录缺失")}
            selected={!privacy && game.path === choice} onClick={() => { setChoice(game.path); showGame(game); }}
            onToneChange={setTone} onSelectedToneChange={setSelectionTone} /> :
          <button key={game.path} className="game-row" onClick={() => showGame(game)}>
            <BookOpen size={19} /><strong>{privacy ? t("游戏") : game.title ?? game.name}</strong>
            <span>{game.exists ? t("已安装") : t("目录缺失")}</span><span>{formatBytes(game.size_bytes)}</span><ArrowRight size={16} />
          </button>)}
      </div>}
  </>;
}

export function GameDetails({ game, onManage, onUpdated }: {
  game: Game; onManage: () => void; onUpdated?: (result: GameMetaResult) => void;
}) {
  const t = useT();
  const [engine, setEngine] = useState("");
  const [report, setReport] = useState<PrelaunchReport | null>(null);
  const [checking, setChecking] = useState(false);
  const [failure, setFailure] = useState("");
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saved, setSaved] = useState(false);
  const [title, setTitle] = useState(game.title ?? "");
  const [maker, setMaker] = useState(game.maker ?? "");
  const [releaseDate, setReleaseDate] = useState(game.release_date ?? "");
  const [tags, setTags] = useState((game.tags ?? []).join("、"));
  const [memo, setMemo] = useState(game.memo ?? "");
  function resetForm() {
    setTitle(game.title ?? "");
    setMaker(game.maker ?? "");
    setReleaseDate(game.release_date ?? "");
    setTags((game.tags ?? []).join("、"));
    setMemo(game.memo ?? "");
  }
  async function saveMeta() {
    setSaving(true);
    setSaveError("");
    setSaved(false);
    try {
      // 资料只存本机库（issue #58）：空串即清除；标签用顿号/逗号/空格分开。
      const result = await api.updateGameMeta(game.name, {
        title: title.trim() || null,
        maker: maker.trim() || null,
        release_date: releaseDate.trim() || null,
        tags: tags.split(/[、,，\s]+/).map(tag => tag.trim()).filter(Boolean),
        memo: memo.trim() || null,
      });
      onUpdated?.(result);
      setEditing(false);
      setSaved(true);
    } catch {
      setSaveError(t("资料没有保存成功，请检查本地服务后重试。"));
    } finally {
      setSaving(false);
    }
  }
  async function detect() {
    setEngine(t("检测中…"));
    try {
      const result = await api.engine(game.path);
      setEngine(result.unity_xunity ? unityXunityLine(result.unity_xunity, t)
        : result.engine === "unknown" ? t("暂未识别") : result.engine);
    } catch { setEngine(t("无法读取游戏目录")); }
  }
  async function check() {
    setChecking(true);
    setFailure("");
    setReport(null);
    try { setReport(await api.prelaunch(game.path)); }
    catch { setFailure(t("体检没有跑完，请确认游戏目录还在本机后重试。")); }
    finally { setChecking(false); }
  }
  // 一键启动（issue #35 二期）：先拼计划给用户看降级链，确认后才真启动。
  // 非破坏性操作，不用 SafetyConfirmModal，但要说清"会尝试什么、不会改什么"。
  const [plan, setPlan] = useState<LaunchPlan | null>(null);
  const [launchResult, setLaunchResult] = useState<LaunchResult | null>(null);
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState("");
  async function prepareLaunch() {
    setLaunching(true);
    setLaunchError("");
    setLaunchResult(null);
    try { setPlan(await api.launchPlan({ game: game.path })); }
    catch (e) { setLaunchError(launchPlanErrorText(e, t("启动计划没有生成，请确认游戏目录还在本机后重试。"))); }
    finally { setLaunching(false); }
  }
  async function confirmLaunch() {
    setLaunching(true);
    setLaunchError("");
    try { setLaunchResult(await api.launch({ game: game.path })); }
    catch (e) { setLaunchError(errorText(e)); }
    finally { setLaunching(false); }
  }
  // VNDB 匹配与补丁兼容检查（issue #38）：都只读，不写游戏目录。
  const [vndb, setVndb] = useState<VndbMatch | null>(null);
  const [vndbBusy, setVndbBusy] = useState(false);
  const [vndbError, setVndbError] = useState("");
  const [patchOpen, setPatchOpen] = useState(false);
  const [gameVersion, setGameVersion] = useState(game.version ?? "");
  const [gameEdition, setGameEdition] = useState<PatchEdition>("unknown");
  const [patchName, setPatchName] = useState("");
  const [patchVersion, setPatchVersion] = useState("");
  const [patchText, setPatchText] = useState("");
  const [patchBusy, setPatchBusy] = useState(false);
  const [patchError, setPatchError] = useState("");
  const [patchResult, setPatchResult] = useState<PatchCheckResponse | null>(null);
  async function matchVndb() {
    const query = (game.title ?? game.name).trim();
    if (!query) return;
    setVndbBusy(true);
    setVndbError("");
    setVndb(null);
    try { setVndb(await api.vndbMatch(query)); }
    catch { setVndbError(t("VNDB 匹配请求没发出去，请检查本地服务后重试。")); }
    finally { setVndbBusy(false); }
  }
  async function runPatchCheck() {
    if (!patchName.trim() && !patchText.trim()) {
      setPatchError(t("至少填补丁名称或补丁说明文案，才能推断类型和适用发行版。"));
      return;
    }
    setPatchBusy(true);
    setPatchError("");
    setPatchResult(null);
    try {
      setPatchResult(await api.patchCheck({
        game_version: gameVersion.trim() || undefined,
        game_edition: gameEdition,
        patch: {
          name: patchName.trim(),
          version: patchVersion.trim(),
          text: patchText.trim(),
        },
      }));
    } catch { setPatchError(t("补丁检查没有完成，请检查本地服务后重试。")); }
    finally { setPatchBusy(false); }
  }
  const launchState = launchResult
    ? (launchResult.result.launched ? "launched" : "failed")
    : plan
      ? (plan.selected_tool ? "ready" : "needs_setup")
      : "idle";
  return <section className="detail-body">
    <h2>{game.title ?? game.name}</h2>
    <dl><dt>{t("本机状态")}</dt><dd>{game.exists ? t("已安装") : t("目录缺失")}</dd>
      <dt>{t("空间占用")}</dt><dd>{formatBytes(game.size_bytes)}</dd>
      <dt>{t("游戏目录")}</dt><dd>{game.path}</dd>
      {playtimeText(game.playtime_seconds, t) && <><dt>{t("累计游玩")}</dt><dd>{playtimeText(game.playtime_seconds, t)}</dd></>}
      {game.version && <><dt>{t("版本")}</dt><dd>{game.version}</dd></>}
      {game.maker && <><dt>{t("厂商")}</dt><dd>{game.maker}</dd></>}
      {game.release_date && <><dt>{t("发售日")}</dt><dd>{game.release_date}</dd></>}
      {game.tags?.length > 0 && <><dt>{t("标签")}</dt><dd>{game.tags.join("、")}</dd></>}
      {game.memo && <><dt>{t("备注")}</dt><dd>{game.memo}</dd></>}
      {engine && <><dt>{t("游戏引擎")}</dt><dd role="status">{engine}</dd></>}
    </dl>
    <div className="choices"><button className="primary" disabled={!game.exists || launching} onClick={prepareLaunch}>
      <Play size={16} />{launching ? t("处理中…") : t("启动游戏")}</button>
      <button className="primary" disabled={!game.exists} onClick={detect}><Sparkles size={16} />{t("检测引擎")}</button>
      <button disabled={!game.exists || checking} onClick={check}><Stethoscope size={16} />{checking ? t("体检中…") : t("启动前体检")}</button>
      <button disabled={vndbBusy} onClick={() => void matchVndb()}>
        <Search size={16} />{vndbBusy ? t("匹配中…") : vndb ? t("重新匹配 VNDB") : t("匹配 VNDB")}</button>
      <button aria-expanded={patchOpen} onClick={() => { setPatchOpen(v => !v); setPatchError(""); }}>
        <ShieldCheck size={16} />{t("补丁兼容检查")}</button>
      <button onClick={() => { setSaved(false); setSaveError(""); resetForm(); setEditing(v => !v); }}>
        {editing ? t("收起资料编辑") : t("编辑资料")}
      </button>
      <button onClick={onManage}>{t("管理存储")}</button></div>
    {plan && <div className="launch-panel">
      <h3>{t("启动计划")}</h3>
      <p>{plan.mode === "direct" ? t("直接启动，不转区。") :
        plan.run_as_admin
          ? t("转区模式 · {label} · {timezone} · 需要管理员权限", { label: plan.region_label, timezone: plan.timezone })
          : t("转区模式 · {label} · {timezone}", { label: plan.region_label, timezone: plan.timezone })}
        {plan.mode_reason && <span className="muted">（{plan.mode_reason}）</span>}</p>
      {plan.prelaunch.blockers.length > 0 && <p role="alert">
        {t("体检有硬伤（{count} 项），建议先看下方体检报告再启动。", { count: plan.prelaunch.blockers.length })}</p>}
      <ul className="launch-attempts">
        {plan.attempts.map(a => <li key={a.tool}>
          <strong>{launchToolName(a.tool, t)}</strong>
          {" "}{a.status === "ready" ? t("可尝试") : t("跳过")} · {a.message}
          {a.profile && <span className="muted">{t("（配置：{name}）", { name: a.profile.name })}</span>}
          {a.warnings.map(w => <p key={w} className="muted">{w}</p>)}
        </li>)}
      </ul>
      {plan.system_locale_hint && <p className="muted">{plan.system_locale_hint}</p>}
      {plan.warnings.map(w => <p key={w} className="muted">{w}</p>)}
      <p className="muted">{t("只尝试启动；等待几秒失败会自动降级下一环。不会修改系统区域设置。")}</p>
      {launchState === "ready" && <div className="choices">
        <button className="primary" disabled={launching} onClick={() => void confirmLaunch()}>
          {launching ? t("启动中…") : t("确认启动")}</button>
        <button disabled={launching} onClick={() => setPlan(null)}>{t("取消")}</button>
      </div>}
    </div>}
    {launchState === "needs_setup" && <p role="status">
      {t("转区工具这一链都用不了。装 Locale Emulator / LR / Ntleas 任一后再试，或按上方提示改系统区域。")}</p>}
    {launchState === "launched" && launchResult && <p className="ok" role="status">
      {launchResult.result.pid
        ? t("已提交启动（{tool} · 进程 {pid}）。游戏窗口没出来的话，看下面的失败环节。", {
          tool: launchToolName(launchResult.result.tool ?? "direct", t),
          pid: launchResult.result.pid,
        })
        : t("已提交启动（{tool}）。游戏窗口没出来的话，看下面的失败环节。", {
          tool: launchToolName(launchResult.result.tool ?? "direct", t),
        })}
    </p>}
    {launchState === "failed" && launchResult && <div role="alert">
      <p>{t("没有启动成功。逐环结果：")}</p>
      <ul className="launch-attempts">{launchResult.result.tried.map((step, i) => <li key={i}>
        {launchResultLine(step, t)}
      </li>)}</ul>
      <button disabled={launching} onClick={() => { setLaunchResult(null); void prepareLaunch(); }}>
        {t("重新生成计划")}</button>
    </div>}
    {launchError && <p role="alert">{launchError}</p>}
    {vndb && <div className="launch-panel vndb-panel">
      <h3>{t("VNDB 匹配")} <span className="muted">{vndbStatusLabel(vndb.status, t)}</span></h3>
      <p role="status">{vndbStatusLine(vndb, t)}</p>
      {vndb.vn && <p>
        <strong>{vndb.vn.title}</strong>
        {vndb.vn.alttitle && vndb.vn.alttitle !== vndb.vn.title && <span className="muted"> / {vndb.vn.alttitle}</span>}
        {" "}
        <button className="ghost" onClick={() => void openExternal(vndb.vn!.vndb_url)}>
          {t("在 VNDB 打开")} <ExternalLink size={13} /></button>
      </p>}
      {vndb.status === "ambiguous" && vndb.candidates.length > 0 && <ul className="launch-attempts">
        {vndb.candidates.map(c => <li key={c.id}>
          {vndbCandidateLine(c, t)}{" "}
          <button className="ghost" onClick={() => void openExternal(`https://vndb.org/${c.id}`)}>
            {t("在 VNDB 打开")} <ExternalLink size={13} /></button>
        </li>)}
      </ul>}
      {vndb.releases.length > 0 && <>
        <p className="muted">{t("发行版（{count} 条，形态为本地推断）：", { count: vndb.releases.length })}</p>
        <ul className="launch-attempts">
          {vndb.releases.map(r => <li key={r.id}>{vndbReleaseLine(r, t)}</li>)}
        </ul>
      </>}
      {vndbSourceNote(vndb.source, t) && <p className="muted">{vndbSourceNote(vndb.source, t)}</p>}
      <p className="muted">{vndb.attribution}</p>
    </div>}
    {vndbError && <p role="alert">{vndbError}</p>}
    {patchOpen && <div className="meta-edit patch-check">
      <h3>{t("补丁兼容检查")}</h3>
      <p className="muted">{t("对照本体版本和发行版，检查补丁标注是否兼容；只读检查，不会改任何文件。")}</p>
      <label>{t("本体版本")}<input value={gameVersion} onChange={e => setGameVersion(e.target.value)} placeholder={t("如 v1.0；留空表示未确认")} /></label>
      <label>{t("本体发行版")}<select value={gameEdition} onChange={e => setGameEdition(e.target.value as PatchEdition)}>
        <option value="unknown">{t("未标注")}</option>
        <option value="steam">{t("Steam 版")}</option>
        <option value="download">{t("DL 下载版")}</option>
        <option value="package">{t("实体打包版")}</option>
      </select></label>
      <label>{t("补丁名称")}<input value={patchName} onChange={e => setPatchName(e.target.value)} placeholder={t("如 某某汉化补丁")} /></label>
      <label>{t("补丁版本")}<input value={patchVersion} onChange={e => setPatchVersion(e.target.value)} placeholder={t("如 v1.2；留空表示未标注")} /></label>
      <label>{t("补丁说明文案")}<textarea rows={3} value={patchText} onChange={e => setPatchText(e.target.value)} placeholder={t("粘贴资源站的补丁说明，用来推断补丁类型与适用发行版")} /></label>
      <div className="choices">
        <button className="primary" disabled={patchBusy} onClick={() => void runPatchCheck()}>{patchBusy ? t("检查中…") : t("检查兼容")}</button>
        <button disabled={patchBusy} onClick={() => { setPatchOpen(false); setPatchError(""); }}>{t("收起")}</button>
      </div>
      {patchError && <p role="alert">{patchError}</p>}
      {patchResult && <div className="patch-result">
        <p>{patchAnnotationLine(patchResult.annotation, t)}</p>
        {patchResult.annotation.evidence && <p className="muted">{t("依据：{evidence}", { evidence: patchResult.annotation.evidence })}</p>}
        <p className={patchResult.compatibility.ok ? "ok" : "warn-text"}
          role={patchResult.compatibility.ok ? "status" : "alert"}>
          {patchCompatHeadline(patchResult.compatibility, t)}</p>
        {patchResult.compatibility.reasons.length > 0 && <ul className="launch-attempts">
          {patchResult.compatibility.reasons.map(r => <li key={r}>{r}</li>)}
        </ul>}
        {patchResult.compatibility.warnings.length > 0 && <>
          <p className="muted">{t("提醒：")}</p>
          <ul className="launch-attempts">
            {patchResult.compatibility.warnings.map(w => <li key={w}>{w}</li>)}
          </ul>
        </>}
      </div>}
    </div>}
    {editing && <div className="meta-edit">
      <label>{t("标题")}<input value={title} onChange={e => setTitle(e.target.value)} placeholder={game.name} /></label>
      <label>{t("厂商")}<input value={maker} onChange={e => setMaker(e.target.value)} /></label>
      <label>{t("发售日")}<input value={releaseDate} onChange={e => setReleaseDate(e.target.value)} placeholder={t("如 2024-03-29")} /></label>
      <label>{t("标签")}<input value={tags} onChange={e => setTags(e.target.value)} placeholder={t("用顿号、逗号或空格分隔")} /></label>
      <label>{t("备注")}<textarea rows={2} value={memo} onChange={e => setMemo(e.target.value)} /></label>
      <div className="choices">
        <button className="primary" disabled={saving} onClick={() => void saveMeta()}>{saving ? t("保存中…") : t("保存资料")}</button>
        <button disabled={saving} onClick={() => { setEditing(false); setSaveError(""); }}>{t("取消")}</button>
      </div>
      {saveError && <p role="alert">{saveError}</p>}
    </div>}
    {saved && <p className="ok" role="status">{t("资料已保存。")}</p>}
    {failure && <p role="alert">{failure}</p>}
    {report && <PrelaunchReportView report={report} />}
    <p className="muted">{t("打开游戏目录尚未接入。")}</p>
  </section>;
}

export function useLibrary(connected: boolean, refresh: number) {
  const t = useT();
  const [games, setGames] = useState<Game[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (!connected) return;
    let active = true;
    api.games().then(data => {
      if (active) { setGames(data.games); setError(""); }
    })
      .catch(() => { if (active) setError(t("无法读取游戏库，请检查本地服务并重试。")); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t 只包错误文案，不必为切语言重拉游戏列表
  }, [connected, refresh, version]);
  async function scan() { await api.scan(); setVersion(v => v + 1); }
  const reload = () => setVersion(v => v + 1);
  return { games, loading, error, scan, reload };
}
