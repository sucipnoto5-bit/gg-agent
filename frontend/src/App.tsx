import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  api,
  errorText,
  formatBytes,
  getBase,
  initSidecar,
  passwordGuidance,
  storageLocationErrorText,
  SidecarError,
  SidecarUnreachable,
  subscribeEvents,
  type Job,
  type PasswordEntry,
  type SidecarEvent,
  type StreamState,
  type VaultState,
} from "./api";
import { tZh, useT, type T } from "./i18n";
import { AppShell } from "./shell/AppShell";
import { downloadHandoffUrl, openDownloadHandoff } from "./shell/downloadHandoff";
import { SplashOverlay, FirstRunGuide } from "./shell/SplashOverlay";
import { TaskActions } from "./shell/Panels";
import { CatalogPanel } from "./shell/CatalogPanel";
import { PasswordShareCard, PwdLibraryPromptCard, PwdLibrarySettings } from "./shell/PwdLibraryCards";
import { askPwdLibraryForPassword, passwordShareJob, pwdLibraryFlags, usePwdLibrary } from "./shell/pwdLibrary";
import { combineJobs, clipboardConfirmLine, clipboardErrorText, clipboardScopeLabel,
  connectionGuide, glossaryLines, glossaryParse,
  isUserArea, lunaHookLabel, lunaStatusLine,
  taskDetail, taskDisplay, topDirs,
  translateBackendName, translateErrorGuidance } from "./shell/model";
import { PanHub, PrelaunchReportView, SafetyConfirmModal, SecretField, TaskStatusBadge, TranslateOverlay, ExperimentalSection } from "./components";
import type {
  CleanupPlan,
  EnginePreview,
  Game,
  LunaWsStatus,
  ParsedShare,
  PrelaunchReport,
  QuarantineEntry,
  QuarantineList,
  QuarantineRestorePlan,
  QuarantinePurgePlan,
  SidecarStatus,
  StorageReport,
  TranslateBackendKind,
  TranslateBackendSaveItem,
  TranslateBackendsInfo,
  TranslateResult,
  UninstallPlan,
  VolumeRename,
  VolumeRepair,
  VolumeVerifyEntry,
  VolumeVerifyJob,
  VolumeVerifyRowStatus,
  RecommendedModel,
  ModelPullPlan,
  ModelTestResult,
} from "./types/api";
import "./App.css";
import "./PanLogin.css";
import baiduIcon from "./assets/pan/baidu.svg";
import quarkIcon from "./assets/pan/quark.svg";
import pan123Icon from "./assets/pan/pan123.svg";
import aliyunIcon from "./assets/pan/aliyun.svg";
import ucIcon from "./assets/pan/uc.svg";
import tianyiIcon from "./assets/pan/tianyi.svg";
import yidongIcon from "./assets/pan/yidong.svg";
import pan115Icon from "./assets/pan/115.svg";
import gdriveIcon from "./assets/pan/gdrive.svg";
import onedriveIcon from "./assets/pan/onedrive.svg";
import dropboxIcon from "./assets/pan/dropbox.svg";
import megaIcon from "./assets/pan/mega.svg";
import pikpakIcon from "./assets/pan/pikpak.svg";
import telegramIcon from "./assets/pan/telegram.svg";
import xunleiIcon from "./assets/pan/xunlei.svg";

// 网盘清单（#123/#124/#162）：官方 logo 随包，各网盘独立登录模块。
// qr=扫码登录获取凭证；web=独立网页登录模块待接；none=免登；pending=待接明说。
// OpenList 中转已弃用（分享转存干不了），不再有中转文件块。
const PAN_PROVIDERS = [
  { id: "baidu", name: "百度网盘", icon: baiduIcon, login: "qr" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "quark", name: "夸克网盘", icon: quarkIcon, login: "qr" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "pan123", name: "123云盘", icon: pan123Icon, login: "qr" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "aliyun", name: "阿里云盘", icon: aliyunIcon, login: "web" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "uc", name: "UC网盘", icon: ucIcon, login: "web" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "tianyi", name: "天翼云盘", icon: tianyiIcon, login: "web" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "yidong", name: "移动云盘", icon: yidongIcon, login: "web" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "115", name: "115网盘", icon: pan115Icon, login: "web" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "xunlei", name: "迅雷云盘", icon: xunleiIcon, login: "web" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "gdrive", name: "Google Drive", icon: gdriveIcon, login: "web" },
  { id: "onedrive", name: "OneDrive", icon: onedriveIcon, login: "web" },
  { id: "dropbox", name: "Dropbox", icon: dropboxIcon, login: "web" },
  { id: "mega", name: "Mega", icon: megaIcon, login: "none" },
  { id: "pikpak", name: "PikPak", icon: pikpakIcon, login: "pending" },
  { id: "telegram", name: "Telegram", icon: telegramIcon, login: "telegram" },
] as const;

function linkKind(text: string, t: T = tZh): string {
  const value = text.trim();
  if (!value) return "";
  if (/magnet:\?/i.test(value)) return t("识别为磁力链接，点下载即可");
  if (/^https?:\/\/[^\s]+\.torrent(\?\S*)?$/i.test(value)) return t("识别为种子链接（.torrent），点下载即可");
  if (/^[^\s"']+\.torrent$/i.test(value)) return t("识别为本地种子文件路径，点下载即可（文件需已存在）");
  if (/(t\.me|telegram\.me)\//i.test(value)) return t("识别为 Telegram 链接，公开频道点下载即可，私有频道需登录");
  if (/(pan\.quark\.cn|pan\.baidu\.com|123pan|123865|mega\.nz|alipan\.com|drive\.uc\.cn|cloud\.189\.cn|yun\.139\.com|115\.com|pan\.xunlei\.com|drive\.google\.com|onedrive\.live\.com|1drv\.ms|dropbox\.com|pikpak\.com)/i.test(value))
    return t("识别为网盘分享链接：可直接点「下载」，或用下方「解析分享」预览文件、转存到自己网盘");
  if (/https?:\/\//i.test(value)) return t("识别为直链，点下载即可");
  return t("贴上磁力、直链或网盘分享链接");
}

type Conn = "checking" | "connected" | "unauthorized" | "unreachable" | "not_configured";

function ErrorBox({ error }: { error: string }) {
  return error ? <p className="error">{error}</p> : null;
}

function JobList({ jobs, kind, onJob, privacy = false }: { jobs: Job[]; kind?: string; onJob: (job: Job) => void; privacy?: boolean }) {
  const t = useT();
  const shown = kind ? jobs.filter((j) => j.kind === kind) : jobs;
  if (!shown.length) return <p className="muted">{t("还没有任务。")}</p>;
  return (
    <ul className="jobs">
      {shown.map((j) => (
        <li key={j.id}>
          <div>
            <strong>{privacy ? t("本地任务") : j.label}</strong> <TaskStatusBadge {...taskDisplay(j, t)} />
          </div>
          {j.progress !== null && j.status === "running" && (
            <progress value={j.progress} max={1} />
          )}
          <div className="muted">{privacy ? t("后台任务记录") : taskDetail(j, t)}</div>
          {!privacy && <TaskActions job={j} onChange={onJob} />}
        </li>
      ))}
    </ul>
  );
}

export default function App() {
  const [conn, setConn] = useState<Conn>("checking");
  const [connDetail, setConnDetail] = useState("");
  const [status, setStatus] = useState<SidecarStatus | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [jobTotal, setJobTotal] = useState(0);
  const [events, setEvents] = useState<Pick<SidecarEvent, "kind" | "ts">[]>([]);
  const [stream, setStream] = useState<StreamState | "off">("off");
  const [runtime, setRuntime] = useState("");
  const [refreshKey, setRefreshKey] = useState(0);
  const [retryCount, setRetryCount] = useState(0);
  const stopStream = useRef<(() => void) | null>(null);
  const [booted, setBooted] = useState(false);
  const [bootGrace, setBootGrace] = useState(true);
  const t = useT();

  const generation = useRef(0);
  const connect = useCallback(async () => {
    const current = ++generation.current;
    setConn("checking");
    stopStream.current?.();
    try {
      const [s, snapshot] = await Promise.all([api.status(), api.jobs()]);
      if (current !== generation.current) return;
      setStatus(s);
      setJobs(snapshot.jobs);
      setJobTotal(snapshot.total);
      setConn("connected");
      setConnDetail("");
      setRetryCount(0);
      setBooted(true);
      setBootGrace(false);
    } catch (e) {
      if (current !== generation.current) return;
      setStatus(null);
      if (e instanceof SidecarUnreachable) setConn("unreachable");
      else if (e instanceof SidecarError && e.status === 401) setConn("unauthorized");
      else if (e instanceof SidecarError && e.status === 503) setConn("not_configured");
      else setConn("unreachable");
      setConnDetail(
        e instanceof SidecarError && e.status === 401
          ? t("后台拒绝了连接，通常是程序还没完全启动。可以试试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。还不行就点「复制诊断信息」求助。")
          : e instanceof SidecarError && e.status === 503
            ? t("还没设置工作区，设置好就能用。")
            : t("和后台部分的连接断开了，你的文件不会丢。可以试试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。还不行就点「复制诊断信息」求助。"),
      );
      return;
    }
    stopStream.current = subscribeEvents(
      (evt) => {
        setEvents((prev) => [{ kind: evt.kind, ts: evt.ts }, ...prev].slice(0, 80));
        if (evt.kind === "job") {
          const job = evt.data;
          setJobs((prev) => combineJobs(prev, [job]));
          if (job.status === "done" || job.status === "failed" || job.status === "cancelled" || job.status === "submitted") {
            setRefreshKey((k) => k + 1); // 任务落地后各页列表重新拉
          }
        }
        if (["cleanup", "uninstall", "library", "passwords"].includes(evt.kind)) {
          setRefreshKey((k) => k + 1);
        }
        if (evt.kind === "workspace") {
          // 别的窗口切了工作区：整页重载拿新工作区的状态、任务与事件流。
          window.location.reload();
        }
      },
      setStream,
    );
  }, [t]);

  // 取消/重试接口直接回任务快照，先合进列表，不等 SSE 那一帧。
  const updateJob = useCallback((job: Job) => setJobs((prev) => combineJobs(prev, [job])), []);

  const disconnect = useCallback(() => {
    generation.current++;
    stopStream.current?.();
    stopStream.current = null;
  }, []);

  useEffect(() => {
    let active = true;
    initSidecar().then(r => {
      if (active) { setRuntime(r); void connect(); }
    }).catch(() => {
      if (active) {
        setRuntime("tauri");
        setConn("unreachable");
        setConnDetail(t("初始化桌面壳失败"));
      }
    });
    return () => { active = false; disconnect(); };
  }, [connect, disconnect, t]);

  useEffect(() => {
    if (conn !== "connected") return;
    let active = true;
    const sync = async () => {
      try {
        const snapshot = await api.jobs();
        if (!active) return;
        setJobs(old => combineJobs(old, snapshot.jobs));
        if (stream !== "connected") setRefreshKey(v => v + 1);
      } catch {
        if (active) { stopStream.current?.(); setConn("unreachable"); setConnDetail(t("事件流断开")); }
      }
    };
    void sync();
    const timer = stream !== "connected" ? window.setInterval(sync, 5000) : undefined;
    return () => { active = false; window.clearInterval(timer); };
  }, [conn, stream, t]);

  // 连接失败自动重连并计数（密钥已自动注入，unauthorized 也能自愈）；
  // 连上后计数清零，不让用户守着点。首次打开还没连上时用更短的间隔重试，
  // 配合下方启动宽限期，避免后台还在启动就闪“后台没有启动成功”。
  useEffect(() => {
    const timer = window.setTimeout(() => setBootGrace(false), 6000);
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (conn !== "unreachable" && conn !== "unauthorized") return;
    const timer = window.setInterval(() => {
      setRetryCount((n) => n + 1);
      void connect();
    }, booted ? 5000 : 1500);
    return () => window.clearInterval(timer);
  }, [conn, connect, booted]);

  // 连接卡文案统一走 connectionGuide（issue #99/#108/#122）：标题与下一步
  // 说人话；原始报错只进诊断信息，不直接怼在用户脸上。
  // 首次启动 6 秒内没连上先保持“正在连接本地服务…”，给后台留启动时间。
  const graceActive = conn === "unreachable" && !booted && bootGrace;
  const shownConn = graceActive ? "checking" : conn;
  const guide = connectionGuide(shownConn, runtime, retryCount, t);
  const connection = <section className="card connect-card">
    <h2>{guide.title}</h2>
    {shownConn !== "checking" && <>
      <p>{guide.detail}</p>
      {guide.hint && <p className="muted">{guide.hint}</p>}
      <button onClick={connect}>{t("重试连接")}</button>
      <button onClick={() => void navigator.clipboard?.writeText(
        t("GG-Agent 诊断信息\n状态: {state}\n运行方式: {runtime}\n详情: {detail}\n时间: {time}", {
          state: conn, runtime: runtime || t("未知"), detail: connDetail, time: new Date().toISOString(),
        }))}>
        {t("复制诊断信息")}
      </button>
      </>}
  </section>;
  return <><AppShell connected={conn === "connected"} status={status} stream={stream} jobs={jobs}
    jobTotal={jobTotal} updateJob={updateJob}
    refresh={refreshKey} connection={connection}>
    {(page, share, privacy) => <>
      {page === "获取游戏" && <DownloadPage jobs={jobs} onJob={updateJob} refreshKey={refreshKey} status={status} initialText={share} privacy={privacy} />} {/* i18n:ignore 页面 id，比较用 */}
      {page === "解压" && <ExtractPage jobs={jobs} onJob={updateJob} refreshKey={refreshKey} privacy={privacy} />} {/* i18n:ignore 页面 id */}
      {page === "翻译工坊" && <TranslatePage refreshKey={refreshKey} />} {/* i18n:ignore 页面 id */}
      {page === "存储与清理" && <LibraryPage refreshKey={refreshKey} />} {/* i18n:ignore 页面 id */}
      {page === "设置" && <SettingsPage status={status} events={events} runtime={runtime} stream={stream} />} {/* i18n:ignore 页面 id */}
      {conn === "connected" && <FirstRunGuide connected={conn === "connected"} onNavigate={() => {}} />}
    </>}
  </AppShell><SplashOverlay connected={conn === "connected"} booted={booted} status={status} /><TranslateOverlay /></>;
}

function sourceName(value: string, t: T = tZh) {
  try { return new URL(value).hostname || t("本地资源"); }
  catch { return t("来源未知"); }
}

function DownloadPage({ jobs, onJob, refreshKey, status, initialText, privacy = false }: {
  jobs: Job[]; onJob: (job: Job) => void; refreshKey: number; status: SidecarStatus | null; initialText: string; privacy?: boolean;
}) {
  const [text, setText] = useState(initialText);
  const [sha, setSha] = useState("");
  const [found, setFound] = useState<any>(null);
  const [tasks, setTasks] = useState<any[]>([]);
  const [error, setError] = useState("");
  const t = useT();
  const handoff = downloadHandoffUrl(text);
  const [qr, setQr] = useState<any>(null);
  const [qrMsg, setQrMsg] = useState("");

  const [panSel, setPanSel] = useState("");
  const qrTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearInterval(qrTimer.current), []);
  const startQr = async (provider: string) => {
    window.clearInterval(qrTimer.current);
    setPanSel(provider);
    setQrMsg("");
    setQr(null);
    try {
      const r = await api.qrStart(provider);
      setQr(r);
      setQrMsg(r.hint || t("请用手机扫码登录。"));
      // 扫码进度问 qrPoll 按 state 分支；qrStatus 是验证码挂起列表，
      // 二维码 id 不在里面，旧逻辑第一次轮询就误报「已了结」清掉二维码。
      qrTimer.current = window.setInterval(() => {
        api
          .qrPoll(provider, r.id)
          .then((s) => {
            if (s.state === "scanned") setQrMsg(t("已扫码，请在手机上确认登录。"));
            else if (s.state === "confirmed") {
              window.clearInterval(qrTimer.current);
              setQr(null);
              setQrMsg(s.account ? t("登录成功：{account}", { account: s.account }) : t("登录成功，新登录态已生效。"));
            } else if (s.state === "expired" || s.state === "rejected") {
              window.clearInterval(qrTimer.current);
              setQr(null);
              setQrMsg(s.state === "expired" ? t("二维码已过期，点图标重新出码。") : t("登录被拒绝，点图标重新出码。"));
            }
          })
          .catch(() => undefined);
      }, 3000);
    } catch (e) {
      setQrMsg(errorText(e));
    }
  };

  useEffect(() => {
    api.downloads().then((d) => setTasks(d.tasks)).catch((e) => setError(errorText(e)));
  }, [refreshKey]);

  return (
    <>
      <section className="card">
        <h2>{t("贴链接，点下载")}</h2>
        <p className="muted">{t("磁力、种子（.torrent）、直链、网盘分享、Telegram 链接都行，整段分享文案也可以直接贴。")}</p>
        {status?.user_notice && <p className="muted">{status.user_notice}</p>}
        <textarea
          rows={3}
          placeholder={t("把链接贴到这里")}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        {handoff ? (
          <p className="muted">{t("这是樱之歌的下载页面，不是文件直链。若站点要求验证，请在浏览器完成；下载后将压缩包放入工作区的 downloads 目录，再到「解压」页处理。")}</p>
        ) : linkKind(text, t) && <p className="muted">{linkKind(text, t)}</p>}
        <div className="row">
          <button
            className="primary"
            disabled={!text.trim()}
            onClick={async () => {
              setError("");
              setFound(null);
              try {
                if (handoff) {
                  await openDownloadHandoff(handoff, t);
                  return;
                }
                await api.download(text, sha.trim() || undefined);
                setFound(t("已开始下载，进度看下面任务列表。"));
              } catch (e) {
                setError(errorText(e));
              }
            }}
          >
            {handoff ? t("在浏览器打开下载页") : t("下载")}
          </button>
        </div>
        <details className="download-advanced">
          <summary>{t("高级选项（一般不用管）")}</summary>
          <div className="row">
            <input placeholder={t("文件校验码（可选，发布者给了才填）")} value={sha} onChange={(e) => setSha(e.target.value)} />
          </div>
        </details>
        <ErrorBox error={error} />
        {found && <p className="muted">{found}</p>}
      </section>
      <CatalogPanel />
      <PanHub onJob={onJob} initialText={initialText} status={status} refreshKey={refreshKey} />
      <section className="card">
        <h2>{t("网盘与 Telegram 登录")}</h2>
        <p className="muted">{t("点图标登录，凭证保存后下次免登。Mega 免登录，贴链接直接下。")}</p>
        <div className="pan-row">
          {PAN_PROVIDERS.map((p) => (
            <button
              key={p.id}
              className="pan-btn"
              aria-pressed={panSel === p.id}
              title={t(p.name)}
              onClick={() => {
                if (p.login === "qr") void startQr(p.id);
                else if (p.login === "telegram") { setPanSel(p.id); setQrMsg(t("Telegram 公开频道免登录，把 t.me 链接贴到上面点下载；私有频道需登录凭证，接入待接。")); }
                else if (p.login === "none") { setPanSel(p.id); setQrMsg(t("Mega 免登录，把分享链接贴到上面点下载就行。")); }
                else if (p.login === "web") { setPanSel(p.id); setQrMsg(t("{name}独立登录模块接入中（跟进上游实时更新）；贴分享链接可先试。", { name: t(p.name) })); }
                else { setPanSel(p.id); setQrMsg(t("{name}登录接入待接，贴分享链接可先试。", { name: t(p.name) })); }
              }}
            >
              <img src={p.icon} alt={t(p.name)} />
              <span>{t(p.name)}</span>
            </button>
          ))}
        </div>
        {qr && <img src={qr.image} alt={t("扫码登录")} width={220} />}
        {qr?.hint && <p className="muted">{qr.hint}</p>}
        {qrMsg && <p className="muted">{qrMsg}</p>}
        <p className="muted small">{t("百度、夸克、123 点图标扫码登录；其余网盘独立登录模块陆续接入，贴分享链接可先试。")}</p>
      </section>
      <section className="card">
        <h2>{t("任务")}</h2>
        <JobList jobs={jobs} onJob={onJob} kind="download" privacy={privacy} />
        {tasks.length === 0 && <p className="muted">{t("还没有下载任务。把链接粘贴到上面，点「开始下载」就会出现在这里。")}</p>}
        {!privacy && tasks.length > 0 && (
          <table>
            <thead><tr><th>{t("状态")}</th><th>{t("目标")}</th><th>{t("来源")}</th><th>{t("详情")}</th></tr></thead>
            <tbody>
              {tasks.map((task) => (
                <tr key={task.id}>
                  <td>{{queued: t("排队中"), running: t("下载中"), done: t("已完成"), failed: t("失败"), cancelled: t("已取消")}[task.status as string] ?? task.status}</td><td className="mono">{task.dest}</td>
                  <td className="mono trunc">{sourceName(task.source, t)}</td><td>{task.status === "failed" ? t("没下成：可能是链接失效、提取码不对或网络中断。检查后重新粘贴再试；网盘链接还要先连接网盘服务。") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

function ExtractPage({ jobs, onJob, refreshKey, privacy = false }: any) {
  const [files, setFiles] = useState<any[]>([]);
  const [archive, setArchive] = useState("");
  const [password, setPassword] = useState("");
  const [deployAs, setDeployAs] = useState("");
  const [plan, setPlan] = useState<any>(null);
  const [error, setError] = useState("");
  // 「加密了且库里没有」的失败单独记：它有明确的下一步（加密码），
  // 不该和别的错误一样只剩一行红字。
  const [needPassword, setNeedPassword] = useState<{ archive: string; unreadable: number } | null>(null);
  const [repairChecked, setRepairChecked] = useState(false);
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairNotice, setRepairNotice] = useState("");
  const [localRefresh, setLocalRefresh] = useState(0);
  const [checklist, setChecklist] = useState("");
  const [verifyJob, setVerifyJob] = useState<VolumeVerifyJob | null>(null);
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [verifyError, setVerifyError] = useState("");
  // 结果卡片里「存进本机密码库」之后，让下面的密码库列表把新条目列出来
  const [vaultBump, setVaultBump] = useState(0);
  const t = useT();
  // 社区密码库的开关：没开（或隐私模式下）解压请求不带标记，侧车不联网
  const pwdLibrary = usePwdLibrary();

  useEffect(() => {
    Promise.all([api.files("downloads"), api.files("extracted")])
      .then(([d, e]) => setFiles([...d.files, ...e.files].filter((f) => f.path !== null && isUserArea(f.path))))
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
      await api.extractJob(archive, password || undefined, deployAs.trim() || undefined, pwdLibraryFlags(pwdLibrary, privacy));
      setPassword(""); // 提交完就忘掉，不在页面状态里久留
    } catch (e) {
      setError(errorText(e));
      const guidance = passwordGuidance(e);
      if (guidance) setNeedPassword({ archive, unreadable: guidance.unreadable });
    }
  };

  const loadPlan = async () => {
    const next = await api.extractPlan(archive, password || undefined);
    setPlan(next);
    setRepairChecked(false);
    setRepairNotice("");
  };

  const repairVolumes = async () => {
    const repair: VolumeRepair | null = plan?.volume_repair ?? null;
    if (
      !plan?.archive ||
      !repair?.renames.length ||
      repair.conflicts.length ||
      repair.incomplete.length ||
      !repairChecked
    ) return;
    setError("");
    setRepairNotice("");
    setRepairBusy(true);
    try {
      const done = await api.repairVolumes(
        plan.archive,
        repair.renames.map((item: VolumeRename) => ({ from: item.from, to: item.to })),
      );
      setPlan(done.plan);
      setArchive(done.plan.archive ?? plan.archive);
      setRepairChecked(false);
      setRepairNotice(t("已改名 {count} 个文件，并按新名字重新检查。", { count: done.renamed.length }));
      setLocalRefresh((key) => key + 1);
    } catch (e) {
      if (e instanceof SidecarError && e.code === "repair_plan_stale") {
        setRepairChecked(false);
        try {
          const fresh = await api.extractPlan(plan.archive);
          setPlan(fresh);
          setArchive(fresh.archive ?? plan.archive);
          setError(t("磁盘在计划之后变过，已重新检查。请核对新的改名清单。"));
        } catch (inner) {
          setError(errorText(inner));
        }
      } else {
        setError(errorText(e));
      }
    } finally {
      setRepairBusy(false);
    }
  };

  const startVolumeVerify = async () => {
    if (!archive) return;
    setVerifyError("");
    setVerifyBusy(true);
    try {
      const response = await api.verifyVolumes(archive, checklist);
      setVerifyJob(response.job);
    } catch (e) {
      setVerifyError(errorText(e));
    } finally {
      setVerifyBusy(false);
    }
  };

  // 内层包要密码是任务跑起来之后才知道的，那种失败也要有下一步
  const failedForPassword = jobs.find(
    (j: Job) => j.kind === "extract" && j.status === "failed" && j.error?.code === "password_required",
  );
  // 社区密码库：最近一条留了密码回执的解压结果（结果卡片，没问过时先问一句要不要分享），
  // 以及缺密码时只问一次的提示——两张不同时问。提交时就被挡回的 password_required 不建任务，
  // 只有 needPassword；内层包要密码才是任务失败（failedForPassword）。
  const shareJob = passwordShareJob(jobs);
  const askPassword = askPwdLibraryForPassword(!!needPassword || !!failedForPassword, pwdLibrary, privacy);
  const askShare = !privacy && !pwdLibrary.prompted && !askPassword;
  const repair: VolumeRepair | null = plan?.volume_repair ?? null;
  const repairBlocked = !!repair && (repair.conflicts.length > 0 || repair.incomplete.length > 0);
  const verifyJobState = verifyJob
    ? (jobs.find((job: Job) => job.id === verifyJob.id) as VolumeVerifyJob | undefined) ?? verifyJob
    : jobs.find((job: Job) => job.kind === "volume-verify") as VolumeVerifyJob | undefined;

  return (
    <>
      <section className="card">
        <h2>{t("检查压缩包")}</h2>
        <p className="muted">{t("先检查格式、缺卷和目标目录。填入游戏名后，解压完成会自动入库。")}</p>
        <div className="row">
          <select aria-label={t("选择压缩包")} value={archive} onChange={(e) => {
            setArchive(e.target.value);
            setPlan(null);
            setRepairChecked(false);
            setRepairNotice("");
          }}>
            <option value="">{t("选择工作区里的压缩包…")}</option>
            {files.map((f) => (
              <option key={f.path} value={f.path}>
                {f.path}（{formatBytes(f.size)}）
              </option>
            ))}
          </select>
          <button
            disabled={!archive}
            onClick={() => run(loadPlan)}
          >
            {t("看计划")}
          </button>
        </div>
        <div className="row">
          <input
            type="password"
            placeholder={t("解压密码（没密码或密码库里有就留空）")}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <input
            placeholder={t("解完部署为游戏名（可选）")}
            value={deployAs}
            onChange={(e) => setDeployAs(e.target.value)}
          />
          <button disabled={!archive} onClick={startExtract}>
            {t("开始解压")}
          </button>
        </div>
        <ErrorBox error={error} />
        {needPassword && (
          <div className="plan">
            <p>
              <code>{needPassword.archive}</code>{" "}{t("需要密码。把密码加进下面的密码库，以后同站的包会自动试，不用每个包填一次。")}
              {needPassword.unreadable > 0 &&
                t("另外库里有 {count} 条记录根本读不了（钥匙串条目没了或不是这台机器存的），在密码库里点「检查可读性」能找出来删掉。", { count: needPassword.unreadable })}
            </p>
            <button onClick={() => goAddPassword(needPassword.archive, needPassword.unreadable)}>
              {t("去密码库添加")}
            </button>
          </div>
        )}
        {plan && (
          <div>
            <p>
              {t("格式")} <code>{plan.format}</code> {t("· 后端")} <code>{plan.backend ?? t("无")}</code> {t("· 目标")}{" "}
              <code>{plan.dest}</code> {t("· 解压后")} {formatBytes(plan.total_bytes)}
            </p>
            {plan.degraded && <p className="error">{plan.degraded}</p>}
            {plan.safety_error && <p className="error">{t("安全拦截：")}{plan.safety_error}</p>}
            {plan.password_rejected && <p className="error">{t("密码错误，清单都读不了（头部加密）。")}</p>}
            {plan.needs_password && !plan.password_rejected && (
              <p className="warn-text">
                {t("这个包加密了。直接点开始解压会先让密码库试；知道密码的话先")}{" "}
                <button className="linklike" onClick={() => goAddPassword(plan.archive)}>
                  {t("加进密码库")}
                </button>{" "}
                {t("更省事，以后同站的包不用再填。")}
              </p>
            )}
            {repair && repair.renames.length > 0 && (
              <div className="plan">
                <strong>{t("分卷命名需要修复 · {count} 个文件", { count: repair.renames.length })}</strong>
                <p className="muted">
                  {t("网盘改名会让解压后端找不到后续分卷。这里只改文件名，不动内容；磁盘在计划之后变化会要求重新检查。")}
                </p>
                <ul>
                  {repair.renames.map((item) => (
                    <li key={`${item.from}->${item.to}`}>
                      <code>{item.from}</code> → <code>{item.to}</code>
                      <span className="muted">（{item.reasons.join("；")}）</span>
                    </li>
                  ))}
                </ul>
                {repair.missing.length > 0 && (
                  <p className="error">{t("仍缺分卷：{names}。改名后还要补齐这些卷。", { names: repair.missing.join(", ") })}</p>
                )}
                {repair.conflicts.length > 0 && (
                  <p className="error">{t("有 {count} 组分卷重名冲突，先手动处理再回来检查。", { count: repair.conflicts.length })}</p>
                )}
                {repair.incomplete.length > 0 && (
                  <p className="warn-text">{t("还有分卷在下载中（{names}），下完再改名。", { names: repair.incomplete.join("、") })}</p>
                )}
                {!repairBlocked && (
                  <>
                    <label>
                      <input
                        type="checkbox"
                        checked={repairChecked}
                        onChange={(event) => setRepairChecked(event.target.checked)}
                      />
                      {t("我已核对上面的改名清单")}
                    </label>
                    <div className="row">
                      <button disabled={!repairChecked || repairBusy} onClick={repairVolumes}>
                        {repairBusy ? t("改名中…") : t("确认改名并重新检查")}
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}
            {repairNotice && <p className="ok">{repairNotice}</p>}
            {plan.volumes?.missing?.length > 0 && (
              <p className="error">{t("分卷不完整：缺 {names}", { names: plan.volumes.missing.join(", ") })}</p>
            )}
            {plan.dest_exists && <p className="warn-text">{t("目标目录已有内容，执行会被拒绝，先清理或部署。")}</p>}
            {plan.entries.length > 0 && (
              <table>
                <thead><tr><th>{t("条目")}</th><th>{t("大小")}</th><th></th></tr></thead>
                <tbody>
                  {plan.entries.slice(0, 200).map((e: any, i: number) => (
                    <tr key={i}>
                      <td className="mono">{e.name}</td>
                      <td>{e.is_dir ? t("目录") : formatBytes(e.size)}</td>
                      <td>{e.encrypted ? t("加密") : e.is_link ? t("链接") : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {plan.entries.length > 200 && <p className="muted">{t("只显示前 {limit} 条，共 {total} 条。", { limit: 200, total: plan.entries.length })}</p>}
          </div>
        )}
      </section>
      <section className="card">
        <h2>{t("逐卷哈希校验")}</h2>
        <p className="muted">
          {t("粘贴发布页提供的 MD5、SHA-1 或 SHA-256 校验列表。逐卷读取并对照，不会修改或重命名文件；只有纯哈希且条数对不上时会标为无法对应，不猜哪卷损坏。")}
        </p>
        <p className="muted">
          {t("当前选择：")}{archive ? <code>{archive}</code> : t("先在上方选择一份压缩包或分卷文件。")}
        </p>
        <label htmlFor="volume-checklist">{t("校验列表")}</label>
        <textarea
          id="volume-checklist"
          aria-label={t("粘贴逐卷校验列表")}
          rows={6}
          placeholder={'d41d8cd98f00b204e9800998ecf8427e  game.part1.rar\ngame.part2.rar: 5e884898da28047151d0e56f8dc62927'}
          value={checklist}
          onChange={(event) => setChecklist(event.target.value)}
        />
        <div className="row">
          <button disabled={!archive || verifyBusy} onClick={startVolumeVerify}>
            {verifyBusy ? t("提交校验任务…") : t("开始逐卷校验")}
          </button>
        </div>
        <p className="muted">{t("没有可用校验列表也可以提交；报告会明确说明无法据此点名坏卷。")}</p>
        <ErrorBox error={verifyError} />
        {verifyJobState && <VolumeVerifyResult job={verifyJobState} />}
        <h3>{t("逐卷校验任务")}</h3>
        <JobList jobs={jobs} onJob={onJob} kind="volume-verify" privacy={privacy} />
      </section>
      <PasswordVaultCard
        refreshKey={refreshKey}
        bump={vaultBump}
        forArchive={needPassword?.archive ?? ""}
        onAdded={() => setNeedPassword(null)}
      />
      <section className="card">
        <h2>{t("解压任务")}</h2>
        {!privacy && failedForPassword && (
          <p className="warn-text">
            {t("有个解压任务卡在密码上（{label}，可能是内层包用了另一个密码）。", { label: failedForPassword.label })}
            <button className="linklike" onClick={() => goAddPassword(failedForPassword.label)}>
              {t("把密码加进密码库")}
            </button>
            {t("再重新解压。")}
          </p>
        )}
        {/* 隐私模式下认不出是哪个任务：分享/存库和首次提示都不给 */}
        {askPassword && <PwdLibraryPromptCard />}
        {!privacy && shareJob && (
          <PasswordShareCard
            key={shareJob.id}
            job={shareJob}
            ask={askShare}
            onRemembered={() => setVaultBump((k) => k + 1)}
          />
        )}
        <JobList jobs={jobs} onJob={onJob} kind="extract" privacy={privacy} />
      </section>
    </>
  );
}

function volumeVerifyStatusLabel(status: VolumeVerifyRowStatus, t: T = tZh) {
  const labels: Record<VolumeVerifyRowStatus, string> = {
    ok: t("匹配"),
    mismatch: t("哈希不符"),
    missing: t("未找到"),
    ambiguous: t("无法对应"),
    symlink_refused: t("拒绝符号链接"),
    not_a_file: t("不是普通文件"),
    unreadable: t("读取失败"),
  };
  return labels[status];
}

function VolumeVerifyResult({ job }: { job: VolumeVerifyJob }) {
  const t = useT();
  if (job.status === "failed") {
    return <div className="plan"><strong>{t("逐卷校验任务失败")}</strong><p className="error">{t("检查本地文件和服务状态后重试。")}</p></div>;
  }
  if (job.status !== "done") {
    return (
      <div className="plan">
        <strong>{job.status === "queued" ? t("校验任务已排队") : t("正在逐卷校验")}</strong>
        <p className="muted"><code>{job.label}</code> {t("· 任务在后台只读计算哈希。")}</p>
        {job.progress !== null && job.status === "running" && <progress value={job.progress} max={1} />}
      </div>
    );
  }
  if (!job.result) return <div className="plan"><strong>{t("校验任务已结束，但没有返回报告。")}</strong></div>;

  const report = job.result;
  const statusLabel = report.status === "ok"
    ? t("校验列表匹配")
    : report.status === "no_checklist" ? t("没有可用校验列表，无法点名坏卷") : t("发现分卷问题");
  const rowLabel = (row: VolumeVerifyEntry) => volumeVerifyStatusLabel(row.status, t);

  return (
    <div className="plan">
      <strong>{statusLabel}</strong>
      <p className="muted">{t("校验文件：")}<code>{report.archive}</code></p>
      {report.status !== "problems" && report.diagnosis.message && <p>{report.diagnosis.message}</p>}
      {report.diagnosis.suggestion && <p className="muted">{t("下一步：")}{report.diagnosis.suggestion}</p>}
      {report.ok.length > 0 && <p className="ok">{t("匹配 {count} 个校验条目。", { count: report.ok.length })}</p>}
      {report.bad_volumes.length > 0 && <p className="error">{t("哈希不符：{names}", { names: report.bad_volumes.join("、") })}</p>}
      {report.missing.length > 0 && <p className="error">{t("缺少文件：{names}", { names: report.missing.join("、") })}</p>}
      {report.extra.length > 0 && (
        <p className="warn-text">
          {t("列表未提及的本地文件：")}{report.extra.map((item) =>
            `${item.name}${item.symlink ? t("（符号链接，未跟随）") : ""}`
          ).join("、")}
        </p>
      )}
      {report.ambiguous.length > 0 && (
        <div>
          <strong>{t("无法对应的校验项")}</strong>
          <ul>{report.ambiguous.map((item, index) => (
            <li key={`${item.line}:${index}`}>
              {t("第 {line} 行 · {name} · {algorithm}", {
                line: item.line,
                name: item.name ?? t("未标注文件名"),
                algorithm: item.algorithm.toUpperCase(),
              })} · <code>{item.expected}</code>
            </li>
          ))}</ul>
        </div>
      )}
      {report.issues.length > 0 && (
        <ul className="muted">{report.issues.map((item, index) => <li key={`${index}:${item}`}>{item}</li>)}</ul>
      )}
      {report.unparsed_lines.length > 0 && (
        <div>
          <strong>{t("未识别的列表行")}</strong>
          <ul>{report.unparsed_lines.map((item) => (
            <li key={`${item.line}:${item.text}`}>{t("第 {line} 行：", { line: item.line })}<code>{item.text}</code></li>
          ))}</ul>
        </div>
      )}
      {report.entries.length > 0 && (
        <>
          <table>
            <thead><tr><th>{t("分卷")}</th><th>{t("结果")}</th><th>{t("哈希对照")}</th><th>{t("说明")}</th></tr></thead>
            <tbody>
              {report.entries.slice(0, 100).map((row, index) => (
                <tr key={`${row.line}:${row.name ?? ""}:${row.algorithm}:${index}`}>
                  <td className="mono">{row.local_name ?? row.name ?? t("按卷序")}</td>
                  <td className={row.status === "ok" ? "ok" : row.status === "ambiguous" ? "warn-text" : "error"}>
                    <strong>{rowLabel(row)}</strong>
                    <div className="muted">{row.algorithm.toUpperCase()}</div>
                  </td>
                  <td>
                    <div><span className="muted">{t("列表")} </span><code className="mono" style={{ overflowWrap: "anywhere" }}>{row.expected}</code></div>
                    <div><span className="muted">{t("本地")} </span><code className="mono" style={{ overflowWrap: "anywhere" }}>{row.actual ?? "—"}</code></div>
                  </td>
                  <td>{row.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {report.entries.length > 100 && <p className="muted">{t("只显示前 {limit} 条，共 {total} 条。", { limit: 100, total: report.entries.length })}</p>}
        </>
      )}
    </div>
  );
}

const REVEAL_SECONDS = 20;

/**
 * 密码库。列表拿不到明文（后端就不解密），明文只在你点「显示」那一次
 * 进这个组件的状态，20 秒后自己藏起来，切页/卸载也随状态一起没了。
 * 密码不进 localStorage、不打日志、不提供复制按钮——剪贴板会被别的应用
 * 读到、还可能同步到别的设备，真要复制你自己选中复制，那是你的决定。
 */
function PasswordVaultCard({ refreshKey, bump = 0, forArchive, onAdded }: any) {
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
  const t = useT();

  useEffect(() => {
    api.passwords().then(setVault).catch((e) => setError(errorText(e)));
  }, [refreshKey, bump, localRefresh]);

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
      <h2>{t("密码库")}</h2>
      <p className="muted">
        {t("解压没填密码时，侧车会按文件名匹配站点模式自动试这里的密码（命中的先试）。")}
        {backend && t("凭证后端：{name} — {detail}。", { name: backend.name ?? t("无"), detail: backend.detail })}
      </p>
      {backend && !backend.available && (
        <p className="error">
          {t("这台机器存不了凭证：{detail}。我们不会退而求其次存明文，装好钥匙串之前，密码只能每次填在上面的解压表单里。", { detail: backend.detail })}
        </p>
      )}
      {builtin && (
        <p className={builtin.error ? "error" : "muted"}>
          {t("内置字典：{patterns} 个站点 / {entries} 条。", { patterns: builtin.patterns, entries: builtin.entries })}{builtin.detail}
          {builtin.error && t("（{detail}）", { detail: builtin.error })}
        </p>
      )}
      {forArchive && (
        <p className="warn-text">
          {t("正在给")} <code>{forArchive}</code> {t("加密码：站点模式填资源站名字（比如 vikacg.com），文件名里带这个词的包以后都会优先试它。")}
        </p>
      )}
      <div className="row">
        <input
          id="vault-site-pattern"
          placeholder={t("站点/来源模式（如 vikacg.com）")}
          value={sitePattern}
          onChange={(e) => setSitePattern(e.target.value)}
        />
        <input
          type="password"
          autoComplete="off"
          placeholder={t("解压密码")}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        <input placeholder={t("备注（可选，给自己认的）")} value={note} onChange={(e) => setNote(e.target.value)} />
        <button
          disabled={busy || !sitePattern.trim() || !password || backend?.available === false}
          onClick={() =>
            run(async () => {
              const { entry } = await api.addPassword(sitePattern.trim(), password, note.trim() || undefined);
              setPassword(""); // 存进去了就忘掉
              setNote("");
              setUnreadable(null);
              setNotice(t("已保存 {pattern} 的密码（#{id}）。回到上面重新点开始解压就行，不用再填密码。", { pattern: entry.site_pattern, id: entry.id }));
              onAdded();
              reload();
            })
          }
        >
          {t("保存密码")}
        </button>
      </div>
      <ErrorBox error={error} />
      {notice && <p className="ok">{notice}</p>}

      {vault && vault.entries.length === 0 && (
        <p className="muted">{t("库还是空的。加密包解不开时，把密码加到这里，下次就不用找了。")}</p>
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
                      ? t("{total} 条里有 {count} 条读不了（已标出来）。解压时它们会被跳过，不影响其它条目；删掉重新添加最干净。", { total: r.total, count: r.unreadable_ids.length })
                      : t("{total} 条全都读得出来。", { total: r.total }),
                  );
                })
              }
            >
              {t("检查可读性")}
            </button>
            <span className="muted">{t("打开页面不会偷偷解密整库；检查和显示都得你点。")}</span>
          </div>
          <table>
            <thead>
              <tr><th>{t("站点模式")}</th><th>{t("备注")}</th><th>{t("来源")}</th><th>{t("保存于")}</th><th>{t("密码")}</th><th></th></tr>
            </thead>
            <tbody>
              {vault.entries.map((entry: PasswordEntry) => (
                <tr key={entry.id}>
                  <td className="mono">
                    {entry.site_pattern}
                    {unreadable?.includes(entry.id) && <span className="error">{t("（读不了）")}</span>}
                  </td>
                  <td>{entry.note || "—"}</td>
                  <td>{entry.source === "user" ? t("你存的") : entry.source}</td>
                  <td className="muted">{entry.created_at}</td>
                  <td>
                    {revealed?.id === entry.id ? (
                      <span>
                        <code>{revealed.value}</code>{" "}
                        <span className="muted">{t("{count} 秒后自动隐藏", { count: revealed.left })}</span>{" "}
                        <button className="ghost" onClick={() => setRevealed(null)}>{t("现在隐藏")}</button>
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
                        {t("显示")}
                      </button>
                    )}
                  </td>
                  <td>
                    {confirming === entry.id ? (
                      <span>
                        {t("真删这条？删了找不回来。")}{" "}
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
                          {t("确认删除")}
                        </button>{" "}
                        <button className="ghost" onClick={() => setConfirming(null)}>{t("取消")}</button>
                      </span>
                    ) : (
                      <button className="ghost" onClick={() => setConfirming(entry.id)}>{t("删除…")}</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      <PwdLibrarySettings status={vault?.pwd_library} />
    </section>
  );
}

/** 翻译工坊（issue #36 接线）：原文来源受控启停、翻译测试、后端配置。
 *  游戏内的实时显示在悬浮窗（TranslateOverlay），这里管配置与来源。 */
function TranslatePage({ refreshKey }: { refreshKey: number }) {
  const [info, setInfo] = useState<TranslateBackendsInfo | null>(null);
  const [infoError, setInfoError] = useState("");
  const [luna, setLuna] = useState<LunaWsStatus | null>(null);
  const [lunaPort, setLunaPort] = useState("2333");
  const [lunaNote, setLunaNote] = useState("");
  const [lunaError, setLunaError] = useState("");
  const [clipConfirm, setClipConfirm] = useState("");
  const [clipError, setClipError] = useState("");
  const [busy, setBusy] = useState("");
  const [srcText, setSrcText] = useState("");
  const [backend, setBackend] = useState("");
  const [result, setResult] = useState<TranslateResult | null>(null);
  const [trError, setTrError] = useState("");
  const [trCode, setTrCode] = useState("");
  const [keyDraft, setKeyDraft] = useState<Partial<Record<TranslateBackendKind, string>>>({});
  const [testNote, setTestNote] = useState<Partial<Record<TranslateBackendKind, string>>>({});
  const [glossaryText, setGlossaryText] = useState("");
  const [glossaryNote, setGlossaryNote] = useState("");
  const [cfgNote, setCfgNote] = useState("");
  const [cfgError, setCfgError] = useState("");
  const [games, setGames] = useState<Game[]>([]);
  const [game, setGame] = useState("");
  const [engine, setEngine] = useState<EnginePreview | null>(null);
  const [engineError, setEngineError] = useState("");
  const [text, setText] = useState("");
  const [version, setVersion] = useState("");
  const [parsed, setParsed] = useState<ParsedShare | null>(null);
  const [shareError, setShareError] = useState("");
  // 翻译模型安装（#238/#240）：推荐清单 + 安装确认 + 测试。
  const [models, setModels] = useState<RecommendedModel[] | null>(null);
  const [ollamaReachable, setOllamaReachable] = useState(false);
  const [pullPlan, setPullPlan] = useState<ModelPullPlan | null>(null);
  const [pullNote, setPullNote] = useState("");
  const [pullError, setPullError] = useState("");
  const [testResult, setTestResult] = useState<ModelTestResult | null>(null);
  const [testError, setTestError] = useState("");
  const [modelHelp, setModelHelp] = useState(false);
  const t = useT();

  useEffect(() => {
    let active = true;
    api.translateInfo().then((d) => {
      if (!active) return;
      setInfo(d);
      setGlossaryText((prev) => prev || glossaryLines(d.glossary));
      setInfoError("");
    }).catch((e) => { if (active) setInfoError(errorText(e)); });
    api.lunaWsStatus().then((d) => { if (active) setLuna(d); }).catch(() => { /* 状态位留空 */ });
    api.games().then((d) => { if (active) setGames(d.games.filter((g) => g.exists)); })
      .catch((e) => { if (active) setEngineError(errorText(e)); });
    void (async () => {
      try {
        const d = await api.modelsRecommended();
        if (!active) return;
        setModels(d.models);
        setOllamaReachable(d.ollama_reachable);
      } catch { /* 清单加载失败不阻塞页面 */ }
    })();
    return () => { active = false; };
  }, [refreshKey]);

  async function run(name: string, fn: () => Promise<void>) {
    setBusy(name);
    try { await fn(); } finally { setBusy(""); }
  }
  function portNumber(): number | undefined {
    const port = Number(lunaPort);
    return Number.isInteger(port) && port > 0 && port < 65536 ? port : undefined;
  }
  async function probeLuna() {
    await run("luna", async () => {
      try {
        const probe = await api.lunaWsProbe(portNumber());
        setLunaNote(probe.detail);
        setLuna(await api.lunaWsStatus());
        setLunaError("");
      } catch (e) { setLunaError(errorText(e)); }
    });
  }
  async function startLuna() {
    await run("luna", async () => {
      try {
        setLuna(await api.lunaWsStart(portNumber()));
        setLunaNote("");
        setLunaError("");
      } catch (e) { setLunaError(errorText(e)); }
    });
  }
  async function stopLuna() {
    await run("luna", async () => {
      try {
        setLuna(await api.lunaWsStop());
        setLunaError("");
      } catch (e) { setLunaError(errorText(e)); }
    });
  }
  // 剪贴板内容会被送去翻译：链里有云后端时后端拒绝静默开启（409），
  // 把接口语转成人话展示，用户点确认才带 confirm=true 重发；其余错误
  // （如一个后端都没启用）用后端的人话 message。
  async function startClip(confirm = false) {
    await run("clip", async () => {
      try {
        setClipConfirm("");
        setClipError("");
        const status = await api.clipboardStart(confirm);
        setInfo((prev) => prev ? { ...prev, clipboard: status } : prev);
      } catch (e) {
        if (e instanceof SidecarError && e.code === "clipboard_cloud_confirm_required") {
          setClipConfirm(clipboardConfirmLine(e.message, t));
        } else {
          setClipError(e instanceof SidecarError
            ? (clipboardErrorText(e.code, e.message) ?? errorText(e))
            : errorText(e));
        }
      }
    });
  }
  async function stopClip() {
    await run("clip", async () => {
      try {
        const status = await api.clipboardStop();
        setInfo((prev) => prev ? { ...prev, clipboard: status } : prev);
        setClipError("");
      } catch (e) { setClipError(errorText(e)); }
    });
  }
  async function translateNow() {
    setTrError("");
    setResult(null);
    await run("tr", async () => {
      try {
        setResult(await api.translateText({
          text: srcText,
          backend: backend ? (backend as TranslateBackendKind) : undefined,
        }));
      } catch (e) {
        setTrCode(e instanceof SidecarError ? e.code : "");
        setTrError(e instanceof SidecarError ? translateErrorGuidance(e.code, t) : errorText(e));
      }
    });
  }
  // #239 第 2 项：新手吃 409 时不甩裸码也不只给文字——知情后一步开通
  // 微软免费端点（非官方）并自动重试。不动默认开关：风险在按钮文案里
  // 明示，点了才算同意。
  async function enableMicrosoftFreeAndRetry() {
    setTrError("");
    try {
      const items = (info?.backends ?? []).map((b) =>
        b.kind === "microsoft_free" ? { ...b, enabled: true } : { ...b },
      );
      setInfo(await api.translateSave({ backends: items }));
      setTrCode("");
      await translateNow();
    } catch (e) {
      setTrError(errorText(e));
    }
  }
  function editBackend(kind: TranslateBackendKind, patch: Partial<TranslateBackendSaveItem>) {
    setInfo((prev) => prev
      ? { ...prev, backends: prev.backends.map((b) => b.kind === kind ? { ...b, ...patch } : b) }
      : prev);
  }
  async function testBackend(kind: TranslateBackendKind) {
    await run(`test-${kind}`, async () => {
      try {
        const r = await api.translateTest(kind);
        setTestNote((prev) => ({
          ...prev, [kind]: t("测试通过：译出「{translation}」{cached}", { translation: r.translation, cached: r.cached ? t("（缓存）") : "" }),
        }));
      } catch (e) {
        setTestNote((prev) => ({
          ...prev,
          [kind]: t("测试失败：{detail}", { detail: e instanceof SidecarError ? translateErrorGuidance(e.code, t) : errorText(e) }),
        }));
      }
    });
  }
  async function saveBackends() {
    setCfgNote("");
    setGlossaryNote("");
    await run("cfg", async () => {
      try {
        const items: TranslateBackendSaveItem[] = (info?.backends ?? []).map((b) => ({
          kind: b.kind, enabled: b.enabled, base_url: b.base_url, model: b.model,
          priority: b.priority,
          ...(keyDraft[b.kind] ? { api_key: keyDraft[b.kind] } : {}),
        }));
        const glossary = glossaryParse(glossaryText);
        if (!glossary) setGlossaryNote(t("术语表里有不是「原词=译词」的行，这次只保存了后端配置。"));
        const data = await api.translateSave(glossary ? { backends: items, glossary } : { backends: items });
        setInfo(data);
        setGlossaryText((prev) => prev || glossaryLines(data.glossary));
        setKeyDraft({});
        setCfgNote(t("已保存。"));
      } catch (e) { setCfgNote(""); setCfgError(errorText(e)); }
    });
  }
  async function detect() {
    setEngineError("");
    await run("engine", async () => {
      try { setEngine(await api.engine(game)); }
      catch { setEngineError(t("无法读取游戏目录")); }
    });
  }
  const clip = info?.clipboard;
  const enabledBackends = info?.backends.filter((b) => b.enabled) ?? [];

  // -- 翻译模型安装（#238/#240）：推荐清单加载、安装确认、测试 --
  async function loadModels() {
    try {
      const d = await api.modelsRecommended();
      setModels(d.models);
      setOllamaReachable(d.ollama_reachable);
    } catch { /* 清单加载失败不阻塞页面，模型区留空 */ }
  }
  async function planPull(modelId: string) {
    await run("pull", async () => {
      try {
        setPullError(""); setPullNote(""); setPullPlan(null);
        setPullPlan(await api.modelPullPlan(modelId));
      } catch (e) { setPullError(errorText(e)); }
    });
  }
  async function executePull() {
    if (!pullPlan) return;
    await run("pull", async () => {
      try {
        setPullError("");
        const r = await api.modelPullExecute(pullPlan.plan_id);
        setPullNote(r.detail);
        setPullPlan(null);
        void loadModels(); // 刷新已装状态
      } catch (e) { setPullError(errorText(e)); }
    });
  }
  async function testModel(modelId: string) {
    await run("mtest", async () => {
      try {
        setTestError(""); setTestResult(null);
        setTestResult(await api.modelTest(modelId));
      } catch (e) {
        // 显存不足（507）如实展示降级建议
        setTestError(e instanceof SidecarError && e.code === "insufficient_vram"
          ? errorText(e) : errorText(e));
      }
    });
  }
  // 未监听时不透出后端的常驻 detail（它写的是「监听中」，会自相矛盾）。
  const clipLine = clip
    ? clip.running
      ? t("监听中 · {scope} · {detail}", { scope: clipboardScopeLabel(clip.backend_scope, t), detail: clip.detail })
      : t("未在监听 · {scope}", { scope: clipboardScopeLabel(clip.backend_scope, t) })
    : t("正在读取状态…");
  return (
    <>
      <section className="card">
        <h2>{t("原文来源")}</h2>
        <p className="muted">{t("把游戏里的日文送进内置翻译层：Luna 走它的网络服务，剪贴板走复制动作。都在本机跑。")}</p>
        <h3>{t("LunaTranslator 原文（HOOK）")}</h3>
        <p role="status">{luna ? lunaStatusLine(luna, t) : t("正在读取状态…")}</p>
        {luna?.hook && <p className="muted">{lunaHookLabel(luna.hook.state, t)} · {luna.hook.detail}</p>}
        {luna?.last_error && <p role="alert">{luna.last_error}</p>}
        <div className="row">
          <input aria-label={t("Luna 端口")} inputMode="numeric" value={lunaPort}
            onChange={(e) => setLunaPort(e.target.value)} />
          <button disabled={busy === "luna"} onClick={() => void probeLuna()}>{t("探测")}</button>
          <button className="primary" disabled={busy === "luna"} onClick={() => void startLuna()}>
            {busy === "luna" ? t("处理中…") : luna?.running ? t("重启") : t("启动")}</button>
          {luna?.running && <button disabled={busy === "luna"} onClick={() => void stopLuna()}>{t("停止")}</button>}
        </div>
        {lunaError && <p role="alert">{lunaError}</p>}
        {lunaNote && <p className="muted">{lunaNote}</p>}
        {luna?.running && typeof luna.received === "number" &&
          (luna.dropped_empty || luna.dropped_duplicate) ? <p className="muted">
          {t("收到 {count} 句 · 空句丢 {empty} · 重复丢 {duplicate}", {
            count: luna.received, empty: luna.dropped_empty ?? 0, duplicate: luna.dropped_duplicate ?? 0,
          })}
        </p> : null}

        {/* #140：剪贴板/OCR 来源属实验功能，默认折叠；Luna HOOK 是主路径保持展开 */}
        <ExperimentalSection storageKey="translate-clipboard-ocr" title={t("剪贴板 / OCR 原文来源")}>
          <h3>{t("剪贴板")}</h3>
          <p role="status">{clipLine}</p>
          <div className="row">
            <button className="primary" disabled={busy === "clip" || !!clip?.running}
              onClick={() => void startClip(false)}>
              {busy === "clip" ? t("处理中…") : t("开启监听")}</button>
            <button disabled={busy === "clip" || !clip?.running} onClick={() => void stopClip()}>{t("停止")}</button>
          </div>
          {clipError && <p role="alert">{clipError}</p>}
          {clipConfirm && <div role="alert">
            <p>{clipConfirm}</p>
            <button className="primary" disabled={busy === "clip"} onClick={() => void startClip(true)}>
              {t("确认，把复制内容发到云端")}</button>
            <button disabled={busy === "clip"} onClick={() => setClipConfirm("")}>{t("先不开")}</button>
          </div>}

          <h3>OCR</h3>
          <p className="muted">{info?.ocr.detail ?? t("OCR 来源未实现。")}</p>
        </ExperimentalSection>
      </section>
      <section className="card">
        <h2>{t("翻译测试")}</h2>
        <p className="muted">{t("手动翻一句验证后端配置。游戏内的实时译文显示在悬浮窗（右下角「译」）。")}</p>
        <textarea rows={3} placeholder={t("输入原文，比如一句日语")} value={srcText}
          onChange={(e) => { setSrcText(e.target.value); setResult(null); }} />
        <div className="row">
          <select aria-label={t("翻译后端")} value={backend} onChange={(e) => setBackend(e.target.value)}>
            <option value="">{t("自动（按优先级降级）")}</option>
            {enabledBackends.map((b) => (
              <option key={b.kind} value={b.kind}>{translateBackendName(b.kind, t)}</option>
            ))}
          </select>
          <button className="primary" disabled={!srcText.trim() || busy === "tr"}
            onClick={() => void translateNow()}>
            {busy === "tr" ? t("翻译中…") : t("翻译")}</button>
        </div>
        {trError && (
          <p role="alert">
            {trError}
            {trCode === "no_backend_enabled" && (
              <button className="primary" style={{ marginLeft: 8 }} disabled={busy === "tr"}
                onClick={() => void enableMicrosoftFreeAndRetry()}>
                {t("一键启用微软免费端点并重试（非官方免费端点，可能被限流或失效）")}
              </button>
            )}
          </p>
        )}
        {result && <div>
          <p>{result.translation}</p>
          <p className="muted">
            {t("{backend}{cached} · 降级链尝试 {count} 次", {
              backend: translateBackendName(result.backend, t),
              cached: result.cached ? t(" · 命中缓存") : "",
              count: result.attempts.length,
            })}
          </p>
        </div>}
      </section>
      <section className="card">
        <h2>{t("后端配置")}</h2>
        <p className="muted">{info?.note}</p>
        {infoError && <p role="alert">{infoError}</p>}
        {info && <table>
          <thead><tr><th>{t("启用")}</th><th>{t("后端")}</th><th>{t("端点 / 模型")}</th><th>key</th><th>{t("优先级")}</th><th>{t("测试")}</th></tr></thead>
          <tbody>
            {info.backends.map((b) => <tr key={b.kind}>
              <td><input type="checkbox" checked={b.enabled}
                aria-label={t("启用{backend}", { backend: translateBackendName(b.kind, t) })}
                onChange={(e) => editBackend(b.kind, { enabled: e.target.checked })} /></td>
              <td>{translateBackendName(b.kind, t)}</td>
              <td>
                {b.kind === "ollama" || b.kind === "openai_compatible" ? <>
                  <input aria-label={t("{backend} 端点", { backend: translateBackendName(b.kind, t) })} value={b.base_url}
                    onChange={(e) => editBackend(b.kind, { base_url: e.target.value })} />
                  <input aria-label={t("{backend} 模型", { backend: translateBackendName(b.kind, t) })} value={b.model}
                    placeholder={t("模型名")} onChange={(e) => editBackend(b.kind, { model: e.target.value })} />
                </> : <span className="muted">{t("无需配置")}</span>}
              </td>
              <td>
                {b.kind === "openai_compatible" ?
                  <input type="password" aria-label={t("OpenAI 兼容 API key")}
                    value={keyDraft[b.kind] ?? ""}
                    onChange={(e) => setKeyDraft({ ...keyDraft, [b.kind]: e.target.value })}
                    placeholder={b.has_key ? t("已存，输入即覆盖") : t("粘贴 key（只写不读）")} /> :
                  <span className="muted">—</span>}
              </td>
              <td><input aria-label={t("{backend} 优先级", { backend: translateBackendName(b.kind, t) })} className="mono"
                inputMode="numeric" value={String(b.priority)}
                onChange={(e) => editBackend(b.kind, { priority: Number(e.target.value) || 0 })} /></td>
              <td>
                <button disabled={busy === `test-${b.kind}`} onClick={() => void testBackend(b.kind)}>
                  {busy === `test-${b.kind}` ? t("测试中…") : t("测试")}</button>
                {testNote[b.kind] && <p className="muted">{testNote[b.kind]}</p>}
              </td>
            </tr>)}
          </tbody>
        </table>}
        <div className="row">
          <button className="primary" disabled={!info || busy === "cfg"} onClick={() => void saveBackends()}>
            {busy === "cfg" ? t("保存中…") : t("保存配置")}</button>
          {cfgNote && <span role="status" className="muted">{cfgNote}</span>}
          {glossaryNote && <span role="status" className="muted">{glossaryNote}</span>}
        </div>
        {cfgError && <p role="alert">{cfgError}</p>}
        <label>{t("术语表（每行「原词=译词」，翻译时优先替换）")}
          <textarea rows={3} value={glossaryText} onChange={(e) => setGlossaryText(e.target.value)} />
        </label>
      </section>
      <section className="card">
        <h2>
          {t("翻译模型")}
          <button className="ghost" style={{ marginLeft: 8 }} aria-label={t("模型选择说明")}
            onClick={() => setModelHelp(!modelHelp)}>?</button>
        </h2>
        <p className="muted">{t("不自带模型文件；推荐清单内置，选定后确认安装（下载量如实标注）。Ollama 服务需本机运行。")}</p>
        {modelHelp && <div className="card" style={{ background: "var(--card-bg)" }}>
          <p><strong>{t("怎么选模型？")}</strong></p>
          <ul>
            <li>{t("显存 6GB 及以上：选 Qwen2.5 7B（推荐）——日→中质量最好")}</li>
            <li>{t("显存 4–6GB：选 Qwen2.5 3B（轻量）——质量略低但显存友好")}</li>
            <li>{t("英文源文本多：Llama3.1 8B——英文强、日文尚可")}</li>
            <li>{t("换风格对照：Gemma3 4B——多语质量好")}</li>
          </ul>
          <p className="muted">{t("显存不足时 ollama 会降级 CPU 推理（更慢）或报错；测试按钮可先验证质量再启用。")}</p>
        </div>}
        {!ollamaReachable && models && (
          <p role="alert">{t("本地 Ollama 服务不可达（127.0.0.1:11434）；先启动 Ollama 再安装模型")}</p>
        )}
        {models && models.length > 0 && <table>
          <thead><tr>
            <th>{t("模型")}</th><th>{t("体积")}</th><th>{t("显存")}</th><th>{t("质量")}</th>
            <th>{t("状态")}</th><th>{t("操作")}</th>
          </tr></thead>
          <tbody>
            {models.map((m) => <tr key={m.id}>
              <td><strong>{m.label}</strong>{m.recommended && <span className="muted"> ⭐</span>}<br />
                <span className="muted" style={{ fontSize: "0.85em" }}>{m.id}</span></td>
              <td>{(m.size_mb / 1000).toFixed(1)} GB</td>
              <td>{m.vram}</td>
              <td>{m.quality}<br /><span className="muted" style={{ fontSize: "0.85em" }}>{m.note}</span></td>
              <td>{m.installed ? t("✅ 已装") : t("未装")}</td>
              <td>
                {!m.installed && (
                  <button disabled={busy === "pull" || !ollamaReachable}
                    onClick={() => void planPull(m.id)}>
                    {busy === "pull" ? t("出卡中…") : t("安装")}
                  </button>
                )}
                {m.installed && (
                  <button disabled={busy === "mtest"} onClick={() => void testModel(m.id)}>
                    {busy === "mtest" ? t("测试中…") : t("测试")}
                  </button>
                )}
              </td>
            </tr>)}
          </tbody>
        </table>}
        {pullPlan && <div className="card" style={{ background: "var(--card-bg)", marginTop: 12 }}>
          <p><strong>{pullPlan.summary}</strong></p>
          <table>
            <tbody>
              {pullPlan.fields.map((f) => <tr key={f.label}><td>{f.label}</td><td>{f.value}</td></tr>)}
            </tbody>
          </table>
          {pullPlan.warnings.map((w, i) => <p key={i} className="muted" style={{ fontSize: "0.9em" }}>⚠ {w}</p>)}
          <div className="row">
            <button className="primary" disabled={busy === "pull"} onClick={() => void executePull()}>
              {busy === "pull" ? t("下载中…") : t("确认安装")}
            </button>
            <button onClick={() => setPullPlan(null)}>{t("取消")}</button>
          </div>
        </div>}
        {pullNote && <p style={{ color: "var(--ok)" }}>✅ {pullNote}</p>}
        {pullError && <p role="alert">{pullError}</p>}
        {testResult && <div className="card" style={{ background: "var(--card-bg)", marginTop: 12 }}>
          <p><strong>{t("模型测试")}: {testResult.model}</strong></p>
          <p>{t("原文")}: {testResult.sample}</p>
          <p>{t("译文")}: {testResult.translation}</p>
          {testResult.quality_note && <p className="muted">{testResult.quality_note}</p>}
          <p className="muted">{testResult.detail}</p>
        </div>}
        {testError && <p role="alert">{testError}</p>}
      </section>
      <section className="card">
        <h2>{t("引擎检测")}</h2>
        <div className="row">
          <select aria-label={t("选择游戏")} value={game} onChange={(e) => setGame(e.target.value)}>
            <option value="">{t("选游戏库里的游戏…")}</option>
            {games.map((g) => (
              <option key={g.path} value={g.path}>{g.name}</option>
            ))}
          </select>
          <button disabled={!game || busy === "engine"} onClick={() => void detect()}>
            {busy === "engine" ? t("检测中…") : t("检测引擎")}
          </button>
        </div>
        {!games.length && <p className="muted">{t("游戏库是空的。先解压并部署一个游戏，或去游戏库页扫描。")}</p>}
        {engine && (
          <div>
            <p>
              {t("引擎：")}<code>{engine.engine}</code>
              {engine.engine === "unknown" && t("（暂未识别）")}
            </p>
            <p className="warn-text">{engine.detail}</p>
            <details><summary>{t("查看翻译配置摘要")}</summary>
              <p>{t("翻译服务：{backend} · 模型：{model}", {
                backend: engine.luna_config_preview.translate.backend,
                model: engine.luna_config_preview.translate.model,
              })}</p>
              <p>{t("语言：{source} → {target}", {
                source: engine.luna_config_preview.translate.source_lang,
                target: engine.luna_config_preview.translate.target_lang,
              })}</p>
            </details>
          </div>
        )}
        {engineError && <p role="alert">{engineError}</p>}
      </section>
      <section className="card">
        <h2>{t("解析汉化补丁")}</h2>
        <p className="muted">{t("粘贴分享文案，提取补丁链接。在线搜索暂不可用。")}</p>
        <textarea rows={4} placeholder={t("粘贴补丁分享文案")} value={text} onChange={(e) => { setText(e.target.value); setParsed(null); }} />
        <div className="row">
          <input placeholder={t("本体版本（可选，如 v1.0）")} value={version} onChange={(e) => setVersion(e.target.value)} />
          <button onClick={() => api.parseShare(text, version || undefined).then(setParsed).catch((e) => setShareError(errorText(e)))}>
            {t("解析")}
          </button>
        </div>
        {parsed && (
          <div className="mono">
            {parsed.urls.length ? parsed.urls.map((u: string) => <div key={u}>{sourceName(u, t)}</div>) : <div>{t("未找到网盘链接。")}</div>}
            {parsed.pwd && <SecretField label={t("提取码")} value={parsed.pwd} allowCopy onChange={pwd => setParsed({ ...parsed, pwd })} />}
          </div>
        )}
        {shareError && <p role="alert">{shareError}</p>}
      </section>
    </>
  );
}

// 隔离区卡片（issue #59）：列表只读；恢复与过期清理都按
// 计划 → 明确确认 → 执行。过期清理是真删，确认文案单独说死。
function QuarantineCard({ refreshKey, onChanged }: { refreshKey: number; onChanged: () => void }) {
  const [list, setList] = useState<QuarantineList | null>(null);
  const [loadError, setLoadError] = useState("");
  const [restorePlan, setRestorePlan] = useState<QuarantineRestorePlan | null>(null);
  const [purgePlan, setPurgePlan] = useState<QuarantinePurgePlan | null>(null);
  const [purgeDetail, setPurgeDetail] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const t = useT();
  useEffect(() => {
    let active = true;
    api.quarantine().then((d) => { if (active) { setList(d); setLoadError(""); } })
      .catch((e) => { if (active) setLoadError(errorText(e)); });
    return () => { active = false; };
  }, [refreshKey]);
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try { await fn(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  };
  const expiredOnly = list?.entries.filter((e) => e.expired) ?? [];
  return <section className="card">
    <h2>{t("隔离区")}</h2>
    <p className="muted">{t("清理和卸载的文件先移到这里，保留 {days} 天，期间可以复原。", { days: list?.retain_days ?? 30 })}</p>
    <p className="muted">{t("过了保留期才会彻底清除。删除或恢复前，都会先让你核对范围。")}</p>
    {loadError ? <ErrorBox error={loadError} /> : !list ? <p className="muted">{t("正在读取隔离区…")}</p> :
      list.entries.length === 0 ? <p className="muted">{t("隔离区是空的。")}</p> : <>
        <p className="muted">
          {t("共 {count} 项 · {size}", { count: list.entries.length, size: formatBytes(list.total_bytes) })}
          {list.expired_count > 0 && <>{" · "}{t("过期 {count} 项（{size}）", { count: list.expired_count, size: formatBytes(list.expired_bytes) })}</>}
          {list.orphan_meta.count > 0 && <>{" · "}{t("{count} 条只剩记录、文件本体已不在", { count: list.orphan_meta.count })}</>}
        </p>
        <table>
          <thead><tr><th>{t("原位置")}</th><th>{t("大小")}</th><th>{t("进入原因")}</th><th>{t("状态")}</th><th></th></tr></thead>
          <tbody>
            {list.entries.map((entry: QuarantineEntry) => (
              <tr key={entry.id}>
                <td className="mono">{entry.original ?? entry.name}{entry.conflict && <span className="error">{t("（原位置已有同名文件）")}</span>}</td>
                <td>{formatBytes(entry.size)}</td>
                <td>{entry.reason}</td>
                <td>{entry.expired ? t("已过保留期") :
                  t("保留至 {date}", { date: new Date(entry.expires_at * 1000).toLocaleDateString() })}</td>
                <td>
                  {entry.restorable ? (
                    <button disabled={busy} onClick={() => run(async () => {
                      setRestorePlan(await api.quarantineRestorePlan(entry.id));
                    })}>{t("恢复…")}</button>
                  ) : <span className="muted">{entry.restore_blocked_reason ?? t("无法恢复")}</span>}{" "}
                  <button disabled={busy} onClick={() => run(async () => {
                    setPurgeDetail(t("将永久删除该条目（{size}），执行后不可恢复。", { size: formatBytes(entry.size) }));
                    setPurgePlan(await api.quarantinePurgePlan([entry.path]));
                  })}>{t("删除…")}</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {list.warnings.length > 0 && <ul className="muted">{list.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
        <div className="row">
          {expiredOnly.length > 0 && <button disabled={busy} onClick={() => run(async () => {
            setPurgeDetail(t("仅限超过保留期的条目；执行后不可恢复。"));
            setPurgePlan(await api.quarantinePurgePlan());
          })}>{t("清理过期的 {count} 项（真删）", { count: expiredOnly.length })}</button>}
          <button disabled={busy} onClick={() => run(async () => {
            setPurgeDetail(t("将永久删除隔离区里的全部条目，执行后不可恢复。"));
            setPurgePlan(await api.quarantinePurgePlan(undefined, true));
          })}>{t("清空隔离区…")}</button>
        </div>
      </>}
    {/* 恢复确认：展示条目与落点，冲突时先说明不允许覆盖 */}
    {restorePlan && <SafetyConfirmModal
      kind="restore"
      scope={{
        plan_id: restorePlan.plan_id,
        items: [{ path: restorePlan.entry.original, size: restorePlan.entry.size, zone: "downloads" }],
        total_bytes: restorePlan.entry.size,
        detail: restorePlan.conflict
          ? t("原位置已有同名文件，需要先处理后才能恢复：{name}", { name: restorePlan.entry.original ?? restorePlan.entry.name })
          : t("恢复到原位置：{name}", { name: restorePlan.entry.original ?? restorePlan.entry.name }),
      }}
      onClose={() => setRestorePlan(null)}
      onConfirm={async (planId: string) => {
        const receipt = await api.quarantineRestoreConfirm(planId);
        const done = await api.quarantineRestore(planId, receipt.confirmation_token);
        setNotice(t("已恢复 {count}", { count: done.restored }));
        setRestorePlan(null);
        onChanged();
      }} />}
    {/* 过期清理确认：明确真删、不进回收站 */}
    {purgePlan && <SafetyConfirmModal
      kind="purge"
      scope={{
        plan_id: purgePlan.plan_id,
        items: purgePlan.items.map((entry) => ({
          path: entry.original, size: entry.size, zone: "downloads",
        })),
        total_bytes: purgePlan.total_bytes,
        detail: purgeDetail || purgePlan.detail,
      }}
      onClose={() => setPurgePlan(null)}
      onConfirm={async (planId: string) => {
        const receipt = await api.quarantinePurgeConfirm(planId);
        const done = await api.quarantinePurge(planId, receipt.confirmation_token);
        setNotice(t("已清理 {count} 项（{size}）", { count: done.purged.length, size: formatBytes(done.purged_bytes) }) +
          (done.failed.length ? t("，{count} 项失败", { count: done.failed.length }) : ""));
        setPurgePlan(null);
        onChanged();
      }} />}
    {notice && <p className="ok">{notice}</p>}
    <ErrorBox error={error} />
  </section>;
}

// 存储位置卡（issue #148 后端+位置那半）：文件存在哪、怎么挪。
// 排版分区/中文名那半已有人认领，这里只加位置可见与更改入口。
function zoneLabel(zone: string, t: T = tZh): string {
  const labels: Record<string, string> = {
    downloads: t("下载包"),
    extracted: t("解压中间文件"),
    games: t("游戏库"),
    backups: t("备份"),
    ".quarantine": t("隔离区"),
  };
  return labels[zone] ?? zone;
}

function StorageLocationCard({ storage, onScan, children }: {
  storage: StorageReport;
  onScan: () => void;
  children?: ReactNode;
}) {
  const [target, setTarget] = useState("");
  const [check, setCheck] = useState<any>(null);
  const [copied, setCopied] = useState("");
  const [locError, setLocError] = useState("");
  const t = useT();
  const runLoc = async (fn: () => Promise<void>) => {
    setLocError("");
    try {
      await fn();
    } catch (e) {
      setLocError(storageLocationErrorText(e));
    }
  };
  const copy = async (path: string) => {
    try {
      await navigator.clipboard.writeText(path);
      setCopied(path);
    } catch {
      setCopied("");
    }
  };
  return (
    <section className="card">
      <h2>{t("存储位置与空间占用")}</h2>
      {locError && <p className="error" role="alert">{locError}</p>}
      <p className="muted">
        {t("当前工作区：")}<span className="mono">{storage.workspace}</span>
        {t("（默认在应用目录下，可以更改到别的盘）")}
      </p>
      {storage.disk && (
        <p className="muted">
          {t("所在盘共 {total}，还剩 {free}；工作区占 {used}。", {
            total: formatBytes(storage.disk.total_bytes),
            free: formatBytes(storage.disk.free_bytes),
            used: formatBytes(storage.total_bytes),
          })}
        </p>
      )}
      <div className="row">
        <button onClick={onScan}>{t("扫描游戏区")}</button>
        <span className="muted">{t("工作区共 {size}", { size: formatBytes(storage.total_bytes) })}</span>
      </div>
      <h3>{t("按文件夹")}</h3>
      <p className="muted small">{t("进度条表示占工作区总大小的比例（总量 {size}）。", { size: formatBytes(storage.total_bytes) })}</p>
      <div className="zones">
        {Object.entries(storage.zones).map(([name, size]: [string, number]) => {
          const path = storage.zone_paths[name as keyof typeof storage.zone_paths] ?? "";
          const pct = storage.total_bytes > 0 ? Math.round((size / storage.total_bytes) * 100) : 0;
          return (
            <div key={name} className="zone-path-row">
              <span>{zoneLabel(name, t)}</span>
              <span className="mono zone-path">{path}</span>
              <span>{formatBytes(size)}（{pct}%）</span>
              <progress value={storage.total_bytes ? size / storage.total_bytes : 0} max={1} />
              <button onClick={() => void copy(path)}>{copied === path ? t("已复制") : t("复制路径")}</button>
              <button onClick={() => void runLoc(async () => { await api.openLocation(name as any); })}>
                {t("打开所在位置")}
              </button>
            </div>
          );
        })}
      </div>
      {children}
      <h3>{t("更改位置")}</h3>
      <p className="muted">
        {t("填一个已经建好的目录（比如 D:\\Games\\gg-agent）。切换只是打开新位置，已有文件不会自动移动；想把游戏搬过去，先自己在文件管理器里挪，或继续用旧位置。先预检看那块盘够不够装。")}
      </p>
      <div className="row">
        <input
          aria-label={t("新工作区路径")}
          placeholder={t("新位置的绝对路径")}
          value={target}
          onChange={(e) => { setTarget(e.target.value); setCheck(null); }}
        />
        <button
          disabled={!target.trim()}
          onClick={() => void runLoc(async () => setCheck(await api.checkWorkspace(target.trim())))}
        >
          {t("预检")}
        </button>
        <button
          disabled={!check?.exists || !check?.is_dir || check?.is_current}
          onClick={() => void runLoc(async () => {
            const r = await api.openWorkspace(target.trim());
            if (r.switched) window.location.reload();
          })}
        >
          {t("切换到此位置")}
        </button>
      </div>
      {check && (
        <div>
          <p className={check.exists && check.is_dir ? "ok" : "error"}>
            {check.is_current
              ? t("这就是当前工作区。")
              : !check.exists
                ? t("这个目录还不存在，先在文件管理器里建好（这里不自动创建，免得打错字建出空工作区）。")
                : !check.is_dir
                  ? t("这不是目录。")
                  : t("目录可用。")}
          </p>
          {check.disk && (
            <p className="muted">
              {t("那块盘还剩 {free}，当前工作区占 {used}，", {
                free: formatBytes(check.disk.free_bytes),
                used: formatBytes(check.current_workspace_bytes),
              })}
              {check.enough_for_current ? t("装得下。") : t("装不下，换个盘或先清理。")}
            </p>
          )}
          <p className="muted">{check.detail}</p>
          {check.warnings?.map((w: any) => (
            <p key={w.id} className="muted">{w.message} {w.suggestion}</p>
          ))}
        </div>
      )}
    </section>
  );
}

function LibraryPage({ refreshKey }: any) {
  const [games, setGames] = useState<any[]>([]);
  const [storage, setStorage] = useState<StorageReport | null>(null);
  const [junk, setJunk] = useState<any[]>([]);
  const [extracted, setExtracted] = useState<string[]>([]);
  const [deploySrc, setDeploySrc] = useState("");
  const [deployName, setDeployName] = useState("");
  const [cleanup, setCleanup] = useState<CleanupPlan | null>(null);
  const [finalPlan, setFinalPlan] = useState<CleanupPlan | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [uninstall, setUninstall] = useState<UninstallPlan | null>(null);
  const [prelaunch, setPrelaunch] = useState<PrelaunchReport | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [localRefresh, setLocalRefresh] = useState(0);
  const t = useT();

  useEffect(() => {
    Promise.all([api.games(), api.storage(), api.junk(), api.files("extracted")])
      .then(([g, s, j, e]) => {
        setGames(g.games);
        setStorage(s);
        setJunk(j.junk);
        setExtracted(topDirs(e.files.flatMap((f) => (f.path ? [f.path] : []))));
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
      {storage && (
        <StorageLocationCard
          storage={storage}
          onScan={() => run(async () => { await api.scan(); reload(); })}
        >
          <h3>{t("按游戏")}</h3>
          {games.length ? (
            <table>
              <thead><tr><th>{t("游戏与操作")}</th><th>{t("大小")}</th><th>{t("存档")}</th></tr></thead>
              <tbody>
                {games.map((g) => (
                  <tr key={g.path}>
                    <td>
                      {g.name}{!g.exists && <span className="error">{t("（目录已不在）")}</span>}{" "}
                      <button disabled={!g.exists} onClick={() => run(async () => setPrelaunch(await api.prelaunch(g.path)))}>
                        {t("启动前体检")}
                      </button>{" "}
                      <button disabled={!g.exists} onClick={() => run(async () => setUninstall(await api.uninstallPlan(g.path)))}>
                        {t("卸载…")}
                      </button>
                    </td>
                    <td>{formatBytes(g.size_bytes)}</td>
                    <td className="mono">{g.save_path ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="muted">{t("还没登记游戏。解压时填「部署为游戏名」，或把游戏放进 games 区后扫描。")}</p>
          )}
        </StorageLocationCard>
      )}
      {prelaunch && <PrelaunchReportView report={prelaunch} onClose={() => setPrelaunch(null)} />}
      {uninstall && <SafetyConfirmModal kind="uninstall" scope={uninstall} onClose={() => setUninstall(null)}
        onConfirm={async planId => {
          const receipt = await api.uninstallConfirm(planId);
          const done = await api.uninstallExecute(planId, receipt.confirmation_token);
          setNotice(t("已把 {game} 移入隔离区：{path}", { game: done.game, path: done.quarantined_to }));
          setUninstall(null);
          reload();
        }} />}

      <QuarantineCard refreshKey={refreshKey + localRefresh} onChanged={reload} />

      <section className="card">
        <h2>{t("部署解压产物")}</h2>
        <div className="row">
          <select value={deploySrc} onChange={(e) => setDeploySrc(e.target.value)}>
            <option value="">{t("选 extracted 区目录…")}</option>
            {extracted.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
          <input placeholder={t("游戏名")} value={deployName} onChange={(e) => setDeployName(e.target.value)} />
          <button
            disabled={!deploySrc || !deployName.trim()}
            onClick={() => run(async () => {
              const r = await api.deploy(deploySrc, deployName.trim());
              setNotice(t("已部署到 {path}", { path: r.path }));
              reload();
            })}
          >
            {t("部署")}
          </button>
        </div>
        {junk.length > 0 && (
          <details>
            <summary>{t("垃圾候选 {count} 个（只列不删）", { count: junk.length })}</summary>
            <ul className="mono">{junk.map((j) => <li key={j.path}>{j.path}（{formatBytes(j.size)}）</li>)}</ul>
          </details>
        )}
      </section>

      <section className="card">
        <h2>{t("清理中间文件")}</h2>
        <p className="muted">{t("清理面只有 downloads/extracted 区；游戏和存档碰不到。执行是进隔离区。")}</p>
        <button
          onClick={() => run(async () => {
            const plan = await api.cleanupPlan();
            setCleanup(plan);
            // 侧车的隔离区、暂存目录不算用户文件：不预选，也不列出来。
            setPicked(new Set(plan.items.flatMap(item => item.path && isUserArea(item.path) ? [item.path] : [])));
          })}
        >
          {t("生成清理计划")}
        </button>
        {cleanup && (
          <div className="plan">
            {cleanup.items.length === 0 ? (
              <p>{t("没有可清理的中间文件。")}</p>
            ) : (
              <>
                <ul className="pick">
                  {cleanup.items.filter(({path}) => !path || isUserArea(path)).map(({path, size}, index) => path ? (
                    <li key={path}>
                      <label>
                        <input type="checkbox" checked={picked.has(path)} onChange={event => {
                          const next = new Set(picked);
                          if (event.target.checked) next.add(path); else next.delete(path);
                          setPicked(next);
                        }} />
                        <span className="mono">{path}</span>（{formatBytes(size)}）
                      </label>
                    </li>
                  ) : <li key={index}>{t("无法识别路径，已排除。")}</li>)}
                </ul>
                <p>{t("已选 {count} 项，共 {size}。", {
                  count: picked.size,
                  size: formatBytes(cleanup.items.reduce((sum, i) =>
                    sum + (i.path && picked.has(i.path) ? i.size : 0), 0)),
                })}</p>
                <button disabled={!picked.size} onClick={() => run(async () => {
                  const plan = await api.cleanupPlan([...picked]);
                  if (plan.items.length !== picked.size || plan.items.some(i => !i.path || !picked.has(i.path))) {
                    setError(t("文件范围已变化，请重新生成清理计划。"));
                    return;
                  }
                  setFinalPlan(plan);
                })}>{t("核对清理范围")}</button>
                {finalPlan && <SafetyConfirmModal kind="cleanup" scope={finalPlan} onClose={() => setFinalPlan(null)}
                  onConfirm={async planId => {
                    const receipt = await api.cleanupConfirm(planId);
                    const done = await api.cleanupExecute(planId, receipt.confirmation_token);
                    setNotice(t("已将 {count} 个文件移入隔离区。", { count: done.quarantined.length }));
                    setFinalPlan(null);
                    setCleanup(null);
                    reload();
                  }} />}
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

function SettingsPage({ status, events, runtime, stream }: {
  status: SidecarStatus | null; events: Pick<SidecarEvent, "kind" | "ts">[];
  runtime: string; stream: StreamState | "off";
}) {
  const t = useT();
  return (
    <>
      <details className="card">
        <summary>{t("开发者诊断（一般不用看）")}</summary>
        {status ? (
          <>
            <p>
              {t("版本")} <code>{status.version}</code> {t("· 平台")} <code>{status.platform}</code> {t("· 运行方式")}{" "}
              <code>{runtime || "?"}</code> {t("· 事件流")} <code>{stream}</code>
            </p>
            <p className="mono">{t("工作区：")}{status.workspace}{getBase() && t(" · 地址：{base}", { base: getBase() })}</p>
            <ul>
              <li>
                {t("解压后端：")}
                {Object.entries(status.capabilities.extract_backends)
                  .map(([k, v]) => `${k}${v ? "✓" : "✗"}`)
                  .join(" · ")}
              </li>
              <li>{t("网盘引擎：")}{status.capabilities.pan_engine.configured ? t("已配置") : t("未配置")} — {status.capabilities.pan_engine.detail}</li>
              <li>LunaTranslator：{status.capabilities.luna_translator.detail}</li>
              <li>{t("在线搜汉化：")}{status.capabilities.localization_search.detail}</li>
            </ul>
          </>
        ) : (
          <p className="muted">{t("后台未连接。")}</p>
        )}
      </details>
      <section className="card">
        <h2>{t("最近事件")}</h2>
        {events.length ? (
          <ul className="mono events">
            {events.slice(0, 30).map((e, i) => (
              <li key={i}>{new Date(e.ts * 1000).toLocaleTimeString()} · {e.kind}</li>
            ))}
          </ul>
        ) : (
          <p className="muted">{t("还没有事件。跑一个下载或解压任务，这里会实时滚。")}</p>
        )}
      </section>
    </>
  );
}
