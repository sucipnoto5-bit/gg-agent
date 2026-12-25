import { useCallback, useEffect, useRef, useState } from "react";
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
import { AppShell } from "./shell/AppShell";
import { TaskActions } from "./shell/Panels";
import { combineJobs, clipboardConfirmLine, clipboardErrorText, clipboardScopeLabel,
  connectionGuide, glossaryLines, glossaryParse,
  isUserArea, lunaHookLabel, lunaStatusLine,
  taskDetail, taskDisplay, topDirs,
  translateBackendName, translateErrorGuidance } from "./shell/model";
import { PrelaunchReportView, SafetyConfirmModal, SecretField, TaskStatusBadge, TranslateOverlay } from "./components";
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
  UninstallExternalDir,
  UninstallManualPath,
  VolumeRename,
  VolumeRepair,
  VolumeVerifyEntry,
  VolumeVerifyJob,
  VolumeVerifyRowStatus,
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
import xunleiIcon from "./assets/pan/xunlei.svg";
import gdriveIcon from "./assets/pan/gdrive.svg";
import onedriveIcon from "./assets/pan/onedrive.svg";
import dropboxIcon from "./assets/pan/dropbox.svg";
import megaIcon from "./assets/pan/mega.svg";
import pikpakIcon from "./assets/pan/pikpak.svg";
import telegramIcon from "./assets/pan/telegram.svg";

// 网盘清单（#123/#124）：官方 logo 随包，登录入口按驱动生成。
// qr=扫码登录获取凭证；none=免登；pending=待接明说（官方 MCP 接入中）。
const PAN_PROVIDERS = [
  { id: "baidu", name: "百度网盘", icon: baiduIcon, login: "qr" },
  { id: "quark", name: "夸克网盘", icon: quarkIcon, login: "qr" },
  { id: "pan123", name: "123云盘", icon: pan123Icon, login: "qr" },
  { id: "aliyun", name: "阿里云盘", icon: aliyunIcon, login: "pending" },
  { id: "uc", name: "UC网盘", icon: ucIcon, login: "pending" },
  { id: "tianyi", name: "天翼云盘", icon: tianyiIcon, login: "pending" },
  { id: "yidong", name: "移动云盘", icon: yidongIcon, login: "pending" },
  { id: "115", name: "115网盘", icon: pan115Icon, login: "pending" },
  { id: "xunlei", name: "迅雷云盘", icon: xunleiIcon, login: "pending" },
  { id: "gdrive", name: "Google Drive", icon: gdriveIcon, login: "pending" },
  { id: "onedrive", name: "OneDrive", icon: onedriveIcon, login: "pending" },
  { id: "dropbox", name: "Dropbox", icon: dropboxIcon, login: "pending" },
  { id: "mega", name: "Mega", icon: megaIcon, login: "none" },
  { id: "pikpak", name: "PikPak", icon: pikpakIcon, login: "pending" },
  { id: "telegram", name: "Telegram", icon: telegramIcon, login: "telegram" },
] as const;

function linkKind(text: string): string {
  const t = text.trim();
  if (!t) return "";
  if (/magnet:\?/i.test(t)) return "识别为磁力链接，点下载即可";
  if (/(t\.me|telegram\.me)\//i.test(t)) return "识别为 Telegram 链接，公开频道点下载即可，私有频道需登录";
  if (/(pan\.quark\.cn|pan\.baidu\.com|123pan|123865|mega\.nz|alipan\.com|drive\.uc\.cn|cloud\.189\.cn|yun\.139\.com|115\.com|pan\.xunlei\.com|drive\.google\.com|onedrive\.live\.com|1drv\.ms|dropbox\.com|pikpak\.com)/i.test(t))
    return "识别为网盘分享链接，点下载即可";
  if (/https?:\/\//i.test(t)) return "识别为直链，点下载即可";
  return "贴上磁力、直链或网盘分享链接";
}

type Conn = "checking" | "connected" | "unauthorized" | "unreachable" | "not_configured";

function ErrorBox({ error }: { error: string }) {
  return error ? <p className="error">{error}</p> : null;
}

function JobList({ jobs, kind, onJob }: { jobs: Job[]; kind?: string; onJob: (job: Job) => void }) {
  const shown = kind ? jobs.filter((j) => j.kind === kind) : jobs;
  if (!shown.length) return <p className="muted">还没有任务。</p>;
  return (
    <ul className="jobs">
      {shown.map((j) => (
        <li key={j.id}>
          <div>
            <strong>{j.label}</strong> <TaskStatusBadge {...taskDisplay(j)} />
          </div>
          {j.progress !== null && j.status === "running" && (
            <progress value={j.progress} max={1} />
          )}
          <div className="muted">{taskDetail(j)}</div>
          <TaskActions job={j} onChange={onJob} />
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
    } catch (e) {
      if (current !== generation.current) return;
      setStatus(null);
      if (e instanceof SidecarUnreachable) setConn("unreachable");
      else if (e instanceof SidecarError && e.status === 401) setConn("unauthorized");
      else if (e instanceof SidecarError && e.status === 503) setConn("not_configured");
      else setConn("unreachable");
      setConnDetail(
        e instanceof SidecarError && e.status === 401
          ? "后台拒绝了连接，通常是程序还没完全启动。可以试试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。还不行就点「复制诊断信息」求助。"
          : e instanceof SidecarError && e.status === 503
            ? "还没设置工作区，设置好就能用。"
            : "和后台部分的连接断开了，你的文件不会丢。可以试试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。还不行就点「复制诊断信息」求助。",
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
  }, []);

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
        setConnDetail("初始化桌面壳失败");
      }
    });
    return () => { active = false; disconnect(); };
  }, [connect, disconnect]);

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
        if (active) { stopStream.current?.(); setConn("unreachable"); setConnDetail("事件流断开"); }
      }
    };
    void sync();
    const timer = stream !== "connected" ? window.setInterval(sync, 5000) : undefined;
    return () => { active = false; window.clearInterval(timer); };
  }, [conn, stream]);

  // 连接失败自动重连并计数（密钥已自动注入，unauthorized 也能自愈）；
  // 连上后计数清零，不让用户守着点。
  useEffect(() => {
    if (conn !== "unreachable" && conn !== "unauthorized") return;
    const timer = window.setInterval(() => {
      setRetryCount((n) => n + 1);
      void connect();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [conn, connect]);

  // 连接卡文案统一走 connectionGuide（issue #99/#108/#122）：标题与下一步
  // 说人话；原始报错只进诊断信息，不直接怼在用户脸上。
  const guide = connectionGuide(conn, runtime, retryCount);
  const connection = <section className="card connect-card">
    <h2>{guide.title}</h2>
    {conn !== "checking" && <>
      <p>{guide.detail}</p>
      {guide.hint && <p className="muted">{guide.hint}</p>}
      <button onClick={connect}>重试连接</button>
      <button onClick={() => void navigator.clipboard?.writeText(
        `GG-Agent 诊断信息\n状态: ${conn}\n运行方式: ${runtime || "未知"}\n详情: ${connDetail}\n时间: ${new Date().toISOString()}`)}>
        复制诊断信息
      </button>
      </>}
  </section>;
  return <><AppShell connected={conn === "connected"} status={status} stream={stream} jobs={jobs}
    jobTotal={jobTotal} updateJob={updateJob}
    refresh={refreshKey} connection={connection}>
    {(page, share) => <>
      {page === "获取游戏" && <DownloadPage jobs={jobs} onJob={updateJob} refreshKey={refreshKey} status={status} initialText={share} />}
      {page === "解压" && <ExtractPage jobs={jobs} onJob={updateJob} refreshKey={refreshKey} />}
      {page === "翻译工坊" && <TranslatePage refreshKey={refreshKey} />}
      {page === "存储与清理" && <LibraryPage refreshKey={refreshKey} />}
      {page === "设置" && <SettingsPage status={status} events={events} runtime={runtime} stream={stream} />}
    </>}
  </AppShell><TranslateOverlay /></>;
}

function sourceName(value: string) {
  try { return new URL(value).hostname || "本地资源"; }
  catch { return "来源未知"; }
}

function DownloadPage({ jobs, onJob, refreshKey, status, initialText }: {
  jobs: Job[]; onJob: (job: Job) => void; refreshKey: number; status: SidecarStatus | null; initialText: string;
}) {
  const [text, setText] = useState(initialText);
  const [sha, setSha] = useState("");
  const [found, setFound] = useState<any>(null);
  const [tasks, setTasks] = useState<any[]>([]);
  const [error, setError] = useState("");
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
      setQrMsg(r.hint || "请用手机扫码登录。");
      // 扫码进度问 qrPoll 按 state 分支；qrStatus 是验证码挂起列表，
      // 二维码 id 不在里面，旧逻辑第一次轮询就误报「已了结」清掉二维码。
      qrTimer.current = window.setInterval(() => {
        api
          .qrPoll(provider, r.id)
          .then((s) => {
            if (s.state === "scanned") setQrMsg("已扫码，请在手机上确认登录。");
            else if (s.state === "confirmed") {
              window.clearInterval(qrTimer.current);
              setQr(null);
              setQrMsg(s.account ? `登录成功：${s.account}` : "登录成功，新登录态已生效。");
            } else if (s.state === "expired" || s.state === "rejected") {
              window.clearInterval(qrTimer.current);
              setQr(null);
              setQrMsg(s.state === "expired" ? "二维码已过期，点图标重新出码。" : "登录被拒绝，点图标重新出码。");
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
        <h2>贴链接，点下载</h2>
        <p className="muted">磁力、直链、网盘分享、Telegram 链接都行，整段分享文案也可以直接贴。</p>
        {status?.user_notice && <p className="muted">{status.user_notice}</p>}
        <textarea
          rows={3}
          placeholder="把链接贴到这里"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        {linkKind(text) && <p className="muted">{linkKind(text)}</p>}
        <div className="row">
          <button
            className="primary"
            disabled={!text.trim()}
            onClick={async () => {
              setError("");
              try {
                await api.download(text, sha.trim() || undefined);
                setFound("已开始下载，进度看下面任务列表。");
              } catch (e) {
                setError(errorText(e));
              }
            }}
          >
            下载
          </button>
        </div>
        <details className="download-advanced">
          <summary>高级选项（一般不用管）</summary>
          <div className="row">
            <input placeholder="文件校验码（可选，发布者给了才填）" value={sha} onChange={(e) => setSha(e.target.value)} />
          </div>
        </details>
        <ErrorBox error={error} />
        {found && <p className="muted">{found}</p>}
      </section>
      <section className="card">
        <h2>网盘与 Telegram 登录</h2>
        <p className="muted">点图标登录，凭证保存后下次免登。Mega 免登录，贴链接直接下。</p>
        <div className="pan-row">
          {PAN_PROVIDERS.map((p) => (
            <button
              key={p.id}
              className="pan-btn"
              aria-pressed={panSel === p.id}
              title={p.name}
              onClick={() => {
                if (p.login === "qr") void startQr(p.id);
                else if (p.login === "telegram") { setPanSel(p.id); setQrMsg("Telegram 公开频道免登录，把 t.me 链接贴到上面点下载；私有频道需登录凭证，接入待接。"); }
                else if (p.login === "none") { setPanSel(p.id); setQrMsg("Mega 免登录，把分享链接贴到上面点下载就行。"); }
                
                else { setPanSel(p.id); setQrMsg(`${p.name}登录接入待接，贴分享链接可先试。`); }
              }}
            >
              <img src={p.icon} alt={p.name} />
              <span>{p.name}</span>
            </button>
          ))}
        </div>
        {qr && <img src={qr.image} alt="扫码登录" width={220} />}
        {qr?.hint && <p className="muted">{qr.hint}</p>}
        {qrMsg && <p className="muted">{qrMsg}</p>}
        <p className="muted small">目前支持扫码登录的网盘；其他网盘会陆续加入。</p>
      </section>
      <section className="card">
        <h2>任务</h2>
        <JobList jobs={jobs} onJob={onJob} kind="download" />
        {tasks.length === 0 && <p className="muted">还没有下载任务。把链接粘贴到上面，点「开始下载」就会出现在这里。</p>}
        {tasks.length > 0 && (
          <table>
            <thead><tr><th>状态</th><th>目标</th><th>来源</th><th>详情</th></tr></thead>
            <tbody>
              {tasks.map((t) => (
                <tr key={t.id}>
                  <td>{{queued:"排队中",running:"下载中",done:"已完成",failed:"失败",cancelled:"已取消"}[t.status as string] ?? t.status}</td><td className="mono">{t.dest}</td>
                  <td className="mono trunc">{sourceName(t.source)}</td><td>{t.status === "failed" ? "没下成：可能是链接失效、提取码不对或网络中断。检查后重新粘贴再试；网盘链接还要先连接网盘服务。" : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

function ExtractPage({ jobs, onJob, refreshKey }: any) {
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
      await api.extractJob(archive, password || undefined, deployAs.trim() || undefined);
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
      setRepairNotice(`已改名 ${done.renamed.length} 个文件，并按新名字重新检查。`);
      setLocalRefresh((key) => key + 1);
    } catch (e) {
      if (e instanceof SidecarError && e.code === "repair_plan_stale") {
        setRepairChecked(false);
        try {
          const fresh = await api.extractPlan(plan.archive);
          setPlan(fresh);
          setArchive(fresh.archive ?? plan.archive);
          setError("磁盘在计划之后变过，已重新检查。请核对新的改名清单。");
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
  const repair: VolumeRepair | null = plan?.volume_repair ?? null;
  const repairBlocked = !!repair && (repair.conflicts.length > 0 || repair.incomplete.length > 0);
  const verifyJobState = verifyJob
    ? (jobs.find((job: Job) => job.id === verifyJob.id) as VolumeVerifyJob | undefined) ?? verifyJob
    : jobs.find((job: Job) => job.kind === "volume-verify") as VolumeVerifyJob | undefined;

  return (
    <>
      <section className="card">
        <h2>检查压缩包</h2>
        <p className="muted">先检查格式、缺卷和目标目录。填入游戏名后，解压完成会自动入库。</p>
        <div className="row">
          <select aria-label="选择压缩包" value={archive} onChange={(e) => {
            setArchive(e.target.value);
            setPlan(null);
            setRepairChecked(false);
            setRepairNotice("");
          }}>
            <option value="">选择工作区里的压缩包…</option>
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
            {repair && repair.renames.length > 0 && (
              <div className="plan">
                <strong>分卷命名需要修复 · {repair.renames.length} 个文件</strong>
                <p className="muted">
                  网盘改名会让解压后端找不到后续分卷。这里只改文件名，不动内容；磁盘在计划之后变化会要求重新检查。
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
                  <p className="error">仍缺分卷：{repair.missing.join(", ")}。改名后还要补齐这些卷。</p>
                )}
                {repair.conflicts.length > 0 && (
                  <p className="error">有 {repair.conflicts.length} 组分卷重名冲突，先手动处理再回来检查。</p>
                )}
                {repair.incomplete.length > 0 && (
                  <p className="warn-text">还有分卷在下载中（{repair.incomplete.join("、")}），下完再改名。</p>
                )}
                {!repairBlocked && (
                  <>
                    <label>
                      <input
                        type="checkbox"
                        checked={repairChecked}
                        onChange={(event) => setRepairChecked(event.target.checked)}
                      />
                      我已核对上面的改名清单
                    </label>
                    <div className="row">
                      <button disabled={!repairChecked || repairBusy} onClick={repairVolumes}>
                        {repairBusy ? "改名中…" : "确认改名并重新检查"}
                      </button>
                    </div>
                  </>
                )}
              </div>
            )}
            {repairNotice && <p className="ok">{repairNotice}</p>}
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
      <section className="card">
        <h2>逐卷哈希校验</h2>
        <p className="muted">
          粘贴发布页提供的 MD5、SHA-1 或 SHA-256 校验列表。逐卷读取并对照，不会修改或重命名文件；
          只有纯哈希且条数对不上时会标为无法对应，不猜哪卷损坏。
        </p>
        <p className="muted">
          当前选择：{archive ? <code>{archive}</code> : "先在上方选择一份压缩包或分卷文件。"}
        </p>
        <label htmlFor="volume-checklist">校验列表</label>
        <textarea
          id="volume-checklist"
          aria-label="粘贴逐卷校验列表"
          rows={6}
          placeholder={'d41d8cd98f00b204e9800998ecf8427e  game.part1.rar\ngame.part2.rar: 5e884898da28047151d0e56f8dc62927'}
          value={checklist}
          onChange={(event) => setChecklist(event.target.value)}
        />
        <div className="row">
          <button disabled={!archive || verifyBusy} onClick={startVolumeVerify}>
            {verifyBusy ? "提交校验任务…" : "开始逐卷校验"}
          </button>
        </div>
        <p className="muted">没有可用校验列表也可以提交；报告会明确说明无法据此点名坏卷。</p>
        <ErrorBox error={verifyError} />
        {verifyJobState && <VolumeVerifyResult job={verifyJobState} />}
        <h3>逐卷校验任务</h3>
        <JobList jobs={jobs} onJob={onJob} kind="volume-verify" />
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
        <JobList jobs={jobs} onJob={onJob} kind="extract" />
      </section>
    </>
  );
}

function volumeVerifyStatusLabel(status: VolumeVerifyRowStatus) {
  const labels: Record<VolumeVerifyRowStatus, string> = {
    ok: "匹配",
    mismatch: "哈希不符",
    missing: "未找到",
    ambiguous: "无法对应",
    symlink_refused: "拒绝符号链接",
    not_a_file: "不是普通文件",
    unreadable: "读取失败",
  };
  return labels[status];
}

function VolumeVerifyResult({ job }: { job: VolumeVerifyJob }) {
  if (job.status === "failed") {
    return <div className="plan"><strong>逐卷校验任务失败</strong><p className="error">检查本地文件和服务状态后重试。</p></div>;
  }
  if (job.status !== "done") {
    return (
      <div className="plan">
        <strong>{job.status === "queued" ? "校验任务已排队" : "正在逐卷校验"}</strong>
        <p className="muted"><code>{job.label}</code> · 任务在后台只读计算哈希。</p>
        {job.progress !== null && job.status === "running" && <progress value={job.progress} max={1} />}
      </div>
    );
  }
  if (!job.result) return <div className="plan"><strong>校验任务已结束，但没有返回报告。</strong></div>;

  const report = job.result;
  const statusLabel = report.status === "ok"
    ? "校验列表匹配"
    : report.status === "no_checklist" ? "没有可用校验列表，无法点名坏卷" : "发现分卷问题";
  const rowLabel = (row: VolumeVerifyEntry) => volumeVerifyStatusLabel(row.status);

  return (
    <div className="plan">
      <strong>{statusLabel}</strong>
      <p className="muted">校验文件：<code>{report.archive}</code></p>
      {report.status !== "problems" && report.diagnosis.message && <p>{report.diagnosis.message}</p>}
      {report.diagnosis.suggestion && <p className="muted">下一步：{report.diagnosis.suggestion}</p>}
      {report.ok.length > 0 && <p className="ok">匹配 {report.ok.length} 个校验条目。</p>}
      {report.bad_volumes.length > 0 && <p className="error">哈希不符：{report.bad_volumes.join("、")}</p>}
      {report.missing.length > 0 && <p className="error">缺少文件：{report.missing.join("、")}</p>}
      {report.extra.length > 0 && (
        <p className="warn-text">
          列表未提及的本地文件：{report.extra.map((item) =>
            `${item.name}${item.symlink ? "（符号链接，未跟随）" : ""}`
          ).join("、")}
        </p>
      )}
      {report.ambiguous.length > 0 && (
        <div>
          <strong>无法对应的校验项</strong>
          <ul>{report.ambiguous.map((item, index) => (
            <li key={`${item.line}:${index}`}>
              第 {item.line} 行 · {item.name ?? "未标注文件名"} · {item.algorithm.toUpperCase()} · <code>{item.expected}</code>
            </li>
          ))}</ul>
        </div>
      )}
      {report.issues.length > 0 && (
        <ul className="muted">{report.issues.map((item, index) => <li key={`${index}:${item}`}>{item}</li>)}</ul>
      )}
      {report.unparsed_lines.length > 0 && (
        <div>
          <strong>未识别的列表行</strong>
          <ul>{report.unparsed_lines.map((item) => (
            <li key={`${item.line}:${item.text}`}>第 {item.line} 行：<code>{item.text}</code></li>
          ))}</ul>
        </div>
      )}
      {report.entries.length > 0 && (
        <>
          <table>
            <thead><tr><th>分卷</th><th>结果</th><th>哈希对照</th><th>说明</th></tr></thead>
            <tbody>
              {report.entries.slice(0, 100).map((row, index) => (
                <tr key={`${row.line}:${row.name ?? ""}:${row.algorithm}:${index}`}>
                  <td className="mono">{row.local_name ?? row.name ?? "按卷序"}</td>
                  <td className={row.status === "ok" ? "ok" : row.status === "ambiguous" ? "warn-text" : "error"}>
                    <strong>{rowLabel(row)}</strong>
                    <div className="muted">{row.algorithm.toUpperCase()}</div>
                  </td>
                  <td>
                    <div><span className="muted">列表 </span><code className="mono" style={{ overflowWrap: "anywhere" }}>{row.expected}</code></div>
                    <div><span className="muted">本地 </span><code className="mono" style={{ overflowWrap: "anywhere" }}>{row.actual ?? "—"}</code></div>
                  </td>
                  <td>{row.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {report.entries.length > 100 && <p className="muted">只显示前 100 条，共 {report.entries.length} 条。</p>}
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
          setClipConfirm(clipboardConfirmLine(e.message));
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
        setTrError(e instanceof SidecarError ? translateErrorGuidance(e.code) : errorText(e));
      }
    });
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
          ...prev, [kind]: `测试通过：译出「${r.translation}」${r.cached ? "（缓存）" : ""}`,
        }));
      } catch (e) {
        setTestNote((prev) => ({
          ...prev,
          [kind]: `测试失败：${e instanceof SidecarError ? translateErrorGuidance(e.code) : errorText(e)}`,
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
        if (!glossary) setGlossaryNote("术语表里有不是「原词=译词」的行，这次只保存了后端配置。");
        const data = await api.translateSave(glossary ? { backends: items, glossary } : { backends: items });
        setInfo(data);
        setGlossaryText((prev) => prev || glossaryLines(data.glossary));
        setKeyDraft({});
        setCfgNote("已保存。");
      } catch (e) { setCfgNote(""); setCfgError(errorText(e)); }
    });
  }
  async function detect() {
    setEngineError("");
    await run("engine", async () => {
      try { setEngine(await api.engine(game)); }
      catch { setEngineError("无法读取游戏目录"); }
    });
  }
  const clip = info?.clipboard;
  const enabledBackends = info?.backends.filter((b) => b.enabled) ?? [];
  // 未监听时不透出后端的常驻 detail（它写的是「监听中」，会自相矛盾）。
  const clipLine = clip
    ? clip.running
      ? `监听中 · ${clipboardScopeLabel(clip.backend_scope)} · ${clip.detail}`
      : `未在监听 · ${clipboardScopeLabel(clip.backend_scope)}`
    : "正在读取状态…";
  return (
    <>
      <section className="card">
        <h2>原文来源</h2>
        <p className="muted">把游戏里的日文送进内置翻译层：Luna 走它的网络服务，剪贴板走复制动作。都在本机跑。</p>
        <h3>LunaTranslator 原文（HOOK）</h3>
        <p role="status">{luna ? lunaStatusLine(luna) : "正在读取状态…"}</p>
        {luna?.hook && <p className="muted">{lunaHookLabel(luna.hook.state)} · {luna.hook.detail}</p>}
        {luna?.last_error && <p role="alert">{luna.last_error}</p>}
        <div className="row">
          <input aria-label="Luna 端口" inputMode="numeric" value={lunaPort}
            onChange={(e) => setLunaPort(e.target.value)} />
          <button disabled={busy === "luna"} onClick={() => void probeLuna()}>探测</button>
          <button className="primary" disabled={busy === "luna"} onClick={() => void startLuna()}>
            {busy === "luna" ? "处理中…" : luna?.running ? "重启" : "启动"}</button>
          {luna?.running && <button disabled={busy === "luna"} onClick={() => void stopLuna()}>停止</button>}
        </div>
        {lunaError && <p role="alert">{lunaError}</p>}
        {lunaNote && <p className="muted">{lunaNote}</p>}
        {luna?.running && typeof luna.received === "number" &&
          (luna.dropped_empty || luna.dropped_duplicate) ? <p className="muted">
          收到 {luna.received} 句 · 空句丢 {luna.dropped_empty ?? 0} · 重复丢 {luna.dropped_duplicate ?? 0}
        </p> : null}

        <h3>剪贴板</h3>
        <p role="status">{clipLine}</p>
        <div className="row">
          <button className="primary" disabled={busy === "clip" || !!clip?.running}
            onClick={() => void startClip(false)}>
            {busy === "clip" ? "处理中…" : "开启监听"}</button>
          <button disabled={busy === "clip" || !clip?.running} onClick={() => void stopClip()}>停止</button>
        </div>
        {clipError && <p role="alert">{clipError}</p>}
        {clipConfirm && <div role="alert">
          <p>{clipConfirm}</p>
          <button className="primary" disabled={busy === "clip"} onClick={() => void startClip(true)}>
            确认，把复制内容发到云端</button>
          <button disabled={busy === "clip"} onClick={() => setClipConfirm("")}>先不开</button>
        </div>}

        <h3>OCR</h3>
        <p className="muted">{info?.ocr.detail ?? "OCR 来源未实现。"}</p>
      </section>
      <section className="card">
        <h2>翻译测试</h2>
        <p className="muted">手动翻一句验证后端配置。游戏内的实时译文显示在悬浮窗（右下角「译」）。</p>
        <textarea rows={3} placeholder="输入原文，比如一句日语" value={srcText}
          onChange={(e) => { setSrcText(e.target.value); setResult(null); }} />
        <div className="row">
          <select aria-label="翻译后端" value={backend} onChange={(e) => setBackend(e.target.value)}>
            <option value="">自动（按优先级降级）</option>
            {enabledBackends.map((b) => (
              <option key={b.kind} value={b.kind}>{translateBackendName(b.kind)}</option>
            ))}
          </select>
          <button className="primary" disabled={!srcText.trim() || busy === "tr"}
            onClick={() => void translateNow()}>
            {busy === "tr" ? "翻译中…" : "翻译"}</button>
        </div>
        {trError && <p role="alert">{trError}</p>}
        {result && <div>
          <p>{result.translation}</p>
          <p className="muted">
            {translateBackendName(result.backend)}{result.cached ? " · 命中缓存" : ""} · 降级链尝试 {result.attempts.length} 次
          </p>
        </div>}
      </section>
      <section className="card">
        <h2>后端配置</h2>
        <p className="muted">{info?.note}</p>
        {infoError && <p role="alert">{infoError}</p>}
        {info && <table>
          <thead><tr><th>启用</th><th>后端</th><th>端点 / 模型</th><th>key</th><th>优先级</th><th>测试</th></tr></thead>
          <tbody>
            {info.backends.map((b) => <tr key={b.kind}>
              <td><input type="checkbox" checked={b.enabled}
                aria-label={`启用${translateBackendName(b.kind)}`}
                onChange={(e) => editBackend(b.kind, { enabled: e.target.checked })} /></td>
              <td>{translateBackendName(b.kind)}</td>
              <td>
                {b.kind === "ollama" || b.kind === "openai_compatible" ? <>
                  <input aria-label={`${translateBackendName(b.kind)} 端点`} value={b.base_url}
                    onChange={(e) => editBackend(b.kind, { base_url: e.target.value })} />
                  <input aria-label={`${translateBackendName(b.kind)} 模型`} value={b.model}
                    placeholder="模型名" onChange={(e) => editBackend(b.kind, { model: e.target.value })} />
                </> : <span className="muted">无需配置</span>}
              </td>
              <td>
                {b.kind === "openai_compatible" ?
                  <input type="password" aria-label="OpenAI 兼容 API key"
                    value={keyDraft[b.kind] ?? ""}
                    onChange={(e) => setKeyDraft({ ...keyDraft, [b.kind]: e.target.value })}
                    placeholder={b.has_key ? "已存，输入即覆盖" : "粘贴 key（只写不读）"} /> :
                  <span className="muted">—</span>}
              </td>
              <td><input aria-label={`${translateBackendName(b.kind)} 优先级`} className="mono"
                inputMode="numeric" value={String(b.priority)}
                onChange={(e) => editBackend(b.kind, { priority: Number(e.target.value) || 0 })} /></td>
              <td>
                <button disabled={busy === `test-${b.kind}`} onClick={() => void testBackend(b.kind)}>
                  {busy === `test-${b.kind}` ? "测试中…" : "测试"}</button>
                {testNote[b.kind] && <p className="muted">{testNote[b.kind]}</p>}
              </td>
            </tr>)}
          </tbody>
        </table>}
        <div className="row">
          <button className="primary" disabled={!info || busy === "cfg"} onClick={() => void saveBackends()}>
            {busy === "cfg" ? "保存中…" : "保存配置"}</button>
          {cfgNote && <span role="status" className="muted">{cfgNote}</span>}
          {glossaryNote && <span role="status" className="muted">{glossaryNote}</span>}
        </div>
        {cfgError && <p role="alert">{cfgError}</p>}
        <label>术语表（每行「原词=译词」，翻译时优先替换）
          <textarea rows={3} value={glossaryText} onChange={(e) => setGlossaryText(e.target.value)} />
        </label>
      </section>
      <section className="card">
        <h2>引擎检测</h2>
        <div className="row">
          <select aria-label="选择游戏" value={game} onChange={(e) => setGame(e.target.value)}>
            <option value="">选游戏库里的游戏…</option>
            {games.map((g) => (
              <option key={g.path} value={g.path}>{g.name}</option>
            ))}
          </select>
          <button disabled={!game || busy === "engine"} onClick={() => void detect()}>
            {busy === "engine" ? "检测中…" : "检测引擎"}
          </button>
        </div>
        {!games.length && <p className="muted">游戏库是空的。先解压并部署一个游戏，或去游戏库页扫描。</p>}
        {engine && (
          <div>
            <p>
              引擎：<code>{engine.engine}</code>
              {engine.engine === "unknown" && "（暂未识别）"}
            </p>
            <p className="warn-text">{engine.detail}</p>
            <details><summary>查看翻译配置摘要</summary>
              <p>翻译服务：{engine.luna_config_preview.translate.backend} · 模型：{engine.luna_config_preview.translate.model}</p>
              <p>语言：{engine.luna_config_preview.translate.source_lang} → {engine.luna_config_preview.translate.target_lang}</p>
            </details>
          </div>
        )}
        {engineError && <p role="alert">{engineError}</p>}
      </section>
      <section className="card">
        <h2>解析汉化补丁</h2>
        <p className="muted">粘贴分享文案，提取补丁链接。在线搜索暂不可用。</p>
        <textarea rows={4} placeholder="粘贴补丁分享文案" value={text} onChange={(e) => { setText(e.target.value); setParsed(null); }} />
        <div className="row">
          <input placeholder="本体版本（可选，如 v1.0）" value={version} onChange={(e) => setVersion(e.target.value)} />
          <button onClick={() => api.parseShare(text, version || undefined).then(setParsed).catch((e) => setShareError(errorText(e)))}>
            解析
          </button>
        </div>
        {parsed && (
          <div className="mono">
            {parsed.urls.length ? parsed.urls.map((u: string) => <div key={u}>{sourceName(u)}</div>) : <div>未找到网盘链接。</div>}
            {parsed.pwd && <SecretField label="提取码" value={parsed.pwd} allowCopy onChange={pwd => setParsed({ ...parsed, pwd })} />}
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
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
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
    <h2>隔离区</h2>
    <p className="muted">清理和卸载的文件先移到这里，保留 {list?.retain_days ?? 30} 天，期间可以复原。</p>
    <p className="muted">过了保留期才会彻底清除。删除或恢复前，都会先让你核对范围。</p>
    {loadError ? <ErrorBox error={loadError} /> : !list ? <p className="muted">正在读取隔离区…</p> :
      list.entries.length === 0 ? <p className="muted">隔离区是空的。</p> : <>
        <p className="muted">
          共 {list.entries.length} 项 · {formatBytes(list.total_bytes)}
          {list.expired_count > 0 && <> · 过期 {list.expired_count} 项（{formatBytes(list.expired_bytes)}）</>}
          {list.orphan_meta.count > 0 && <> · {list.orphan_meta.count} 条只剩记录、文件本体已不在</>}
        </p>
        <table>
          <thead><tr><th>原位置</th><th>大小</th><th>进入原因</th><th>状态</th><th></th></tr></thead>
          <tbody>
            {list.entries.map((entry: QuarantineEntry) => (
              <tr key={entry.id}>
                <td className="mono">{entry.original ?? entry.name}{entry.scope === "external" && "（外部关联目录）"}{entry.conflict && <span className="error">（原位置已有同名文件）</span>}</td>
                <td>{formatBytes(entry.size)}</td>
                <td>{entry.reason}</td>
                <td>{entry.expired ? "已过保留期" :
                  `保留至 ${new Date(entry.expires_at * 1000).toLocaleDateString()}`}</td>
                <td>
                  {entry.restorable ? (
                    <button disabled={busy} onClick={() => run(async () => {
                      setRestorePlan(await api.quarantineRestorePlan(entry.id));
                    })}>恢复…</button>
                  ) : <span className="muted">{entry.restore_blocked_reason ?? "无法恢复"}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {list.warnings.length > 0 && <ul className="muted">{list.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
        {expiredOnly.length > 0 && <div className="row">
          <button disabled={busy} onClick={() => run(async () => {
            setPurgePlan(await api.quarantinePurgePlan());
          })}>清理过期的 {expiredOnly.length} 项（真删）</button>
        </div>}
      </>}
    {/* 恢复确认：展示条目与落点，冲突时先说明不允许覆盖 */}
    {restorePlan && <SafetyConfirmModal
      kind="restore"
      scope={{
        plan_id: restorePlan.plan_id,
        items: [{ path: restorePlan.entry.original, size: restorePlan.entry.size, zone: "downloads" }],
        total_bytes: restorePlan.entry.size,
        detail: restorePlan.conflict
          ? `原位置已有同名文件，需要先处理后才能恢复：${restorePlan.entry.original ?? restorePlan.entry.name}`
          : `恢复到原位置：${restorePlan.entry.original ?? restorePlan.entry.name}`,
      }}
      onClose={() => setRestorePlan(null)}
      onConfirm={async (planId: string) => {
        const receipt = await api.quarantineRestoreConfirm(planId);
        const done = await api.quarantineRestore(planId, receipt.confirmation_token);
        setNotice(`已恢复 ${done.restored}`);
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
        detail: `仅限超过保留期（${purgePlan.retain_days} 天）的条目；执行后不可恢复。`,
      }}
      onClose={() => setPurgePlan(null)}
      onConfirm={async (planId: string) => {
        const receipt = await api.quarantinePurgeConfirm(planId);
        const done = await api.quarantinePurge(planId, receipt.confirmation_token);
        setNotice(`已清理 ${done.purged.length} 项（${formatBytes(done.purged_bytes)}）` +
          (done.failed.length ? `，${done.failed.length} 项失败` : ""));
        setPurgePlan(null);
        onChanged();
      }} />}
    {notice && <p className="ok">{notice}</p>}
    <ErrorBox error={error} />
  </section>;
}

// 存储位置卡（issue #148 后端+位置那半）：文件存在哪、怎么挪。
// 排版分区/中文名那半已有人认领，这里只加位置可见与更改入口。
const ZONE_LABELS: Record<string, string> = {
  downloads: "下载包",
  extracted: "解压中间文件",
  games: "游戏库",
  backups: "备份",
  ".quarantine": "隔离区",
};

function StorageLocationCard({ storage }: { storage: StorageReport }) {
  const [target, setTarget] = useState("");
  const [check, setCheck] = useState<any>(null);
  const [copied, setCopied] = useState("");
  const [locError, setLocError] = useState("");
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
      <h2>文件存在哪</h2>
      {locError && <p className="error" role="alert">{locError}</p>}
      <p className="muted">
        当前工作区：<span className="mono">{storage.workspace}</span>
        （默认在应用目录下，可以更改到别的盘）
      </p>
      {storage.disk && (
        <p className="muted">
          所在盘共 {formatBytes(storage.disk.total_bytes)}，还剩{" "}
          {formatBytes(storage.disk.free_bytes)}；工作区占 {formatBytes(storage.total_bytes)}。
        </p>
      )}
      <div className="zones">
        {Object.entries(storage.zone_paths).map(([name, path]) => (
          <div key={name} className="zone-path-row">
            <span>{ZONE_LABELS[name] ?? name}</span>
            <span className="mono zone-path">{path}</span>
            <span>{formatBytes(storage.zones[name as keyof typeof storage.zones] ?? 0)}</span>
            <button onClick={() => void copy(path)}>{copied === path ? "已复制" : "复制路径"}</button>
            <button onClick={() => void runLoc(async () => { await api.openLocation(name as any); })}>
              打开所在位置
            </button>
          </div>
        ))}
      </div>
      <h3>更改位置</h3>
      <p className="muted">
        填一个已经建好的目录（比如 D:\Games\gg-agent）。切换只是打开新位置，
        已有文件不会自动移动；想把游戏搬过去，先自己在文件管理器里挪，
        或继续用旧位置。先预检看那块盘够不够装。
      </p>
      <div className="row">
        <input
          aria-label="新工作区路径"
          placeholder="新位置的绝对路径"
          value={target}
          onChange={(e) => { setTarget(e.target.value); setCheck(null); }}
        />
        <button
          disabled={!target.trim()}
          onClick={() => void runLoc(async () => setCheck(await api.checkWorkspace(target.trim())))}
        >
          预检
        </button>
        <button
          disabled={!check?.exists || !check?.is_dir || check?.is_current}
          onClick={() => void runLoc(async () => {
            const r = await api.openWorkspace(target.trim());
            if (r.switched) window.location.reload();
          })}
        >
          切换到此位置
        </button>
      </div>
      {check && (
        <div>
          <p className={check.exists && check.is_dir ? "ok" : "error"}>
            {check.is_current
              ? "这就是当前工作区。"
              : !check.exists
                ? "这个目录还不存在，先在文件管理器里建好（这里不自动创建，免得打错字建出空工作区）。"
                : !check.is_dir
                  ? "这不是目录。"
                  : "目录可用。"}
          </p>
          {check.disk && (
            <p className="muted">
              那块盘还剩 {formatBytes(check.disk.free_bytes)}，当前工作区占{" "}
              {formatBytes(check.current_workspace_bytes)}，
              {check.enough_for_current ? "装得下。" : "装不下，换个盘或先清理。"}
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
  const [uninstallGame, setUninstallGame] = useState("");
  const [externalPicked, setExternalPicked] = useState<Set<string>>(new Set());
  const [manualEntries, setManualEntries] = useState<UninstallManualPath[]>([]);
  const [manualInput, setManualInput] = useState("");
  const [includeSaves, setIncludeSaves] = useState(true);
  const [scanBusy, setScanBusy] = useState(false);
  const [scanRejected, setScanRejected] = useState<{ path: string; reason: string }[]>([]);
  const [confirmUninstallOpen, setConfirmUninstallOpen] = useState(false);
  const [aiConfirmOpen, setAiConfirmOpen] = useState(false);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiNote, setAiNote] = useState("");
  const [prelaunch, setPrelaunch] = useState<PrelaunchReport | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [localRefresh, setLocalRefresh] = useState(0);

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
  const samePath = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
  const planWith = (
    game: string,
    picked: Set<string>,
    entries: UninstallManualPath[],
    saves: boolean,
  ) => api.uninstallPlan(game, [...picked], { manual_paths: entries, include_saves: saves });
  const syncPlan = (plan: UninstallPlan) => {
    setUninstall(plan);
    setExternalPicked(new Set((plan.external_items ?? []).map((x) => x.path)));
  };
  const dropRejected = (
    entries: UninstallManualPath[],
    rejected: { path: string; reason: string }[],
  ) => entries.filter((entry) => !rejected.some((r) => samePath(r.path, entry.path)));
  const openUninstall = (game: string) => run(async () => {
    setError("");
    setScanRejected([]);
    setAiNote("");
    setAiConfirmOpen(false);
    setConfirmUninstallOpen(false);
    setUninstallGame(game);
    setManualEntries([]);
    setManualInput("");
    setIncludeSaves(true);
    const scan = await api.uninstallScan(game);
    setScanRejected(scan.rejected);
    const paths = scan.candidates.map((x) => x.path);
    const plan = await api.uninstallPlan(game, paths, { include_saves: true });
    setUninstall(plan);
    setExternalPicked(new Set((plan.external_items ?? []).map((x) => x.path)));
  });
  const toggleExternal = (item: UninstallExternalDir, checked: boolean) => run(async () => {
    const next = new Set(externalPicked);
    if (checked) next.add(item.path);
    else next.delete(item.path);
    syncPlan(await planWith(uninstallGame, next, manualEntries, includeSaves));
  });
  const toggleIncludeSaves = (checked: boolean) => run(async () => {
    const plan = await planWith(uninstallGame, externalPicked, manualEntries, checked);
    setIncludeSaves(checked);
    syncPlan(plan);
  });
  const addManualPath = () => run(async () => {
    const raw = manualInput.trim();
    if (!raw) return;
    const entry: UninstallManualPath = { path: raw, kind: "manual", reason: "手动补充的关联目录" };
    const nextEntries = [...manualEntries, entry];
    const scan = await api.uninstallScan(uninstallGame, nextEntries);
    setScanRejected(scan.rejected);
    const rejectedNew = scan.rejected.find((r) => samePath(r.path, raw));
    if (rejectedNew) {
      setError(rejectedNew.reason);
      return;
    }
    const acceptedEntries = dropRejected(nextEntries, scan.rejected);
    const knownPaths = new Set((uninstall?.external_candidates ?? []).map((c) => c.path));
    const newlyAdded = scan.candidates
      .filter((c) => !knownPaths.has(c.path))
      .map((c) => c.path);
    const nextPicked = new Set([...externalPicked, ...newlyAdded]);
    const plan = await planWith(uninstallGame, nextPicked, acceptedEntries, includeSaves);
    setManualEntries(acceptedEntries);
    setManualInput("");
    syncPlan(plan);
  });
  const removeManualPath = (path: string) => run(async () => {
    const remaining = manualEntries.filter((entry) => entry.path !== path);
    const scan = await api.uninstallScan(uninstallGame, remaining);
    setScanRejected(scan.rejected);
    const acceptedEntries = dropRejected(remaining, scan.rejected);
    const available = new Set(scan.candidates.map((c) => c.path));
    const nextPicked = new Set([...externalPicked].filter((p) => available.has(p)));
    const plan = await planWith(uninstallGame, nextPicked, acceptedEntries, includeSaves);
    setManualEntries(acceptedEntries);
    syncPlan(plan);
  });
  const rescan = () => run(async () => {
    setScanBusy(true);
    try {
      const scan = await api.uninstallScan(uninstallGame, manualEntries);
      setScanRejected(scan.rejected);
      const acceptedEntries = dropRejected(manualEntries, scan.rejected);
      const available = new Set(scan.candidates.map((c) => c.path));
      const nextPicked = new Set([...externalPicked].filter((p) => available.has(p)));
      const plan = await planWith(uninstallGame, nextPicked, acceptedEntries, includeSaves);
      setManualEntries(acceptedEntries);
      syncPlan(plan);
    } finally {
      setScanBusy(false);
    }
  });
  const selectAllCandidates = () => run(async () => {
    const scan = await api.uninstallScan(uninstallGame, manualEntries);
    setScanRejected(scan.rejected);
    const acceptedEntries = dropRejected(manualEntries, scan.rejected);
    const nextPicked = new Set(scan.candidates.map((c) => c.path));
    const plan = await planWith(uninstallGame, nextPicked, acceptedEntries, includeSaves);
    setManualEntries(acceptedEntries);
    syncPlan(plan);
  });
  const runAiAnalysis = () => run(async () => {
    setAiConfirmOpen(false);
    setAiBusy(true);
    try {
      const ai = await api.uninstallAiPlan(uninstallGame, manualEntries);
      setScanRejected(ai.rejected);
      const acceptedBase = dropRejected(manualEntries, ai.rejected);
      const aiEntries: UninstallManualPath[] = (ai.ai_candidates ?? []).map((c) => ({
        path: c.path,
        kind: "ai",
        reason: c.reason,
      }));
      const mergedEntries = [...acceptedBase];
      for (const entry of aiEntries) {
        if (!mergedEntries.some((e) => samePath(e.path, entry.path))) mergedEntries.push(entry);
      }
      const nextPicked = new Set([
        ...externalPicked,
        ...(ai.ai_candidates ?? []).map((c) => c.path),
      ]);
      const plan = await planWith(uninstallGame, nextPicked, mergedEntries, includeSaves);
      setManualEntries(mergedEntries);
      syncPlan(plan);
      const note = [ai.notes, ai.kernel_title ? `内核：${ai.kernel_title}` : ""]
        .filter(Boolean).join(" · ");
      setAiNote(note || ai.detail);
    } finally {
      setAiBusy(false);
    }
  });
  const openConfirm = () => run(async () => {
    const plan = await planWith(uninstallGame, externalPicked, manualEntries, includeSaves);
    syncPlan(plan);
    setConfirmUninstallOpen(true);
  });

  return (
    <>
      {storage && <StorageLocationCard storage={storage} />}
      <section className="card">
        <h2>空间占用</h2>
        <div className="row">
          <button onClick={() => run(async () => { await api.scan(); reload(); })}>扫描游戏区</button>
          {storage && <span className="muted">工作区共 {formatBytes(storage.total_bytes)}</span>}
        </div>
        {storage && (
          <>
            <h3>按文件夹</h3>
            <p className="muted small">进度条表示占工作区总大小的比例（总量 {formatBytes(storage.total_bytes)}）。</p>
            <div className="zones">
              {Object.entries(storage.zones).map(([name, size]: [string, number]) => {
                const pct = storage.total_bytes > 0 ? Math.round((size / storage.total_bytes) * 100) : 0;
                return (
                  <div key={name}>
                    <span>{ZONE_LABELS[name] ?? name}</span>
                    <progress value={storage.total_bytes ? size / storage.total_bytes : 0} max={1} />
                    <span>{formatBytes(size)}（{pct}%）</span>
                  </div>
                );
              })}
            </div>
            <h3>按游戏</h3>
          </>
        )}
        {games.length ? (
          <table>
            <thead><tr><th>游戏与操作</th><th>大小</th></tr></thead>
            <tbody>
              {games.map((g) => (
                <tr key={g.path}>
                  <td>
                    {g.name}{!g.exists && <span className="error">（目录已不在）</span>}{" "}
                    <button disabled={!g.exists} onClick={() => run(async () => setPrelaunch(await api.prelaunch(g.path)))}>
                      启动前体检
                    </button>{" "}
                    <button disabled={!g.exists} onClick={() => openUninstall(g.path)}>
                      卸载…
                    </button>
                  </td>
                  <td>{formatBytes(g.size_bytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">还没登记游戏。解压时填「部署为游戏名」，或把游戏放进 games 区后扫描。</p>
        )}
        {prelaunch && <PrelaunchReportView report={prelaunch} onClose={() => setPrelaunch(null)} />}
        {uninstall && <div className="card">
          <h3>卸载前核对外部关联目录</h3>
          <p className="muted">规则扫描到的存档/配置/隐藏目录/其他盘目录列在下面；勾选的会随游戏移入隔离区，未勾选的保留。找不到的可以手动补路径，或让 AI 只读分析后加入候选；执行前仍需核对确认。</p>
          <label>
            <input type="checkbox" checked={includeSaves} onChange={e => toggleIncludeSaves(e.target.checked)} />{" "}
            游戏目录内发现的存档一并移入隔离区
          </label>
          {(uninstall.external_candidates ?? []).length ? <ul>
            {(uninstall.external_candidates ?? []).map(item => <li key={item.path}>
              <label>
                <input type="checkbox" checked={externalPicked.has(item.path)}
                  onChange={e => toggleExternal(item, e.target.checked)} />{" "}
                {item.path}{item.hidden ? "（隐藏目录）" : ""} · {item.reason}
                （{item.file_count} 个文件 / {formatBytes(item.size_bytes)}）
              </label>
            </li>)}
          </ul> : <p className="muted">没有发现工作区外关联目录。</p>}
          {manualEntries.length > 0 && <div className="row">
            <span className="muted">已手动/AI 补充：</span>
            {manualEntries.map(entry => <span key={entry.path}>
              <code>{entry.path}</code>（{entry.kind === "ai" ? "AI" : "手动"}）
              <button type="button" onClick={() => removeManualPath(entry.path)}>移除</button>
            </span>)}
          </div>}
          {scanRejected.length > 0 && <div role="alert">
            <strong>以下路径未纳入：</strong>
            <ul>{scanRejected.map(r => <li key={r.path}>{r.path}：{r.reason}</li>)}</ul>
          </div>}
          <div className="row">
            <input aria-label="补充外部关联目录" placeholder="手动补充目录的绝对路径" value={manualInput}
              onChange={e => setManualInput(e.target.value)} />
            <button disabled={!manualInput.trim()} onClick={addManualPath}>补充目录</button>
            <button disabled={scanBusy} onClick={rescan}>{scanBusy ? "扫描中…" : "重新扫描"}</button>
            <button disabled={scanBusy} onClick={selectAllCandidates}>全选候选</button>
            <button disabled={aiBusy || scanBusy} onClick={() => setAiConfirmOpen(true)}>
              {aiBusy ? "AI 分析中…" : "AI 分析残留并清理…"}
            </button>
            <button className="primary" disabled={scanBusy || aiBusy ||
              (uninstall.blocked_by_saves.length > 0 && !includeSaves)} onClick={openConfirm}>
              核对并卸载…
            </button>
          </div>
          {uninstall.blocked_by_saves.length > 0 && !includeSaves &&
            <p className="error">游戏目录内有存档，需勾选「一并移入隔离区」才能继续。</p>}
          {aiNote && <p className="muted">AI 分析：{aiNote}</p>}
          {aiConfirmOpen && <div className="plan" role="dialog" aria-label="确认调用 AI 分析卸载残留">
            <strong>是否调用 AI 分析并清理「{uninstall.game}」的残留目录？</strong>
            <p className="muted">AI 只读分析游戏目录和常见数据位置，给出候选路径；不会直接删除。候选加入清单后，仍需你核对并确认，才会移入隔离区（可复原）。</p>
            <div className="row">
              <button className="primary" disabled={aiBusy} onClick={runAiAnalysis}>调用 AI 分析</button>
              <button disabled={aiBusy} onClick={() => setAiConfirmOpen(false)}>取消</button>
            </div>
          </div>}
          {error && <ErrorBox error={error} />}
        </div>}
        {uninstall && confirmUninstallOpen && <SafetyConfirmModal kind="uninstall" scope={uninstall}
          onClose={() => setConfirmUninstallOpen(false)}
          onConfirm={async planId => {
            const receipt = await api.uninstallConfirm(planId);
            const done = await api.uninstallExecute(planId, receipt.confirmation_token);
            setNotice(`已把 ${done.game} 移入隔离区：${done.quarantined_to}`);
            setUninstall(null);
            setConfirmUninstallOpen(false);
            reload();
          }} />}
      </section>

      <QuarantineCard refreshKey={refreshKey + localRefresh} onChanged={reload} />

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
            // 侧车的隔离区、暂存目录不算用户文件：不预选，也不列出来。
            setPicked(new Set(plan.items.flatMap(item => item.path && isUserArea(item.path) ? [item.path] : [])));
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
                  ) : <li key={index}>无法识别路径，已排除。</li>)}
                </ul>
                <p>已选 {picked.size} 项，共 {formatBytes(cleanup.items.reduce((sum, i) =>
                  sum + (i.path && picked.has(i.path) ? i.size : 0), 0))}。</p>
                <button disabled={!picked.size} onClick={() => run(async () => {
                  const plan = await api.cleanupPlan([...picked]);
                  if (plan.items.length !== picked.size || plan.items.some(i => !i.path || !picked.has(i.path))) {
                    setError("文件范围已变化，请重新生成清理计划。");
                    return;
                  }
                  setFinalPlan(plan);
                })}>核对清理范围</button>
                {finalPlan && <SafetyConfirmModal kind="cleanup" scope={finalPlan} onClose={() => setFinalPlan(null)}
                  onConfirm={async planId => {
                    const receipt = await api.cleanupConfirm(planId);
                    const done = await api.cleanupExecute(planId, receipt.confirmation_token);
                    setNotice(`已将 ${done.quarantined.length} 个文件移入隔离区。`);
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
  return (
    <>
      <details className="card">
        <summary>开发者诊断（一般不用看）</summary>
        {status ? (
          <>
            <p>
              版本 <code>{status.version}</code> · 平台 <code>{status.platform}</code> · 运行方式{" "}
              <code>{runtime || "?"}</code> · 事件流 <code>{stream}</code>
            </p>
            <p className="mono">工作区：{status.workspace}{getBase() && ` · 地址：${getBase()}`}</p>
            <ul>
              <li>
                解压后端：
                {Object.entries(status.capabilities.extract_backends)
                  .map(([k, v]) => `${k}${v ? "✓" : "✗"}`)
                  .join(" · ")}
              </li>
              <li>网盘引擎：{status.capabilities.pan_engine.configured ? "已配置" : "未配置"} — {status.capabilities.pan_engine.detail}</li>
              <li>LunaTranslator：{status.capabilities.luna_translator.detail}</li>
              <li>在线搜汉化：{status.capabilities.localization_search.detail}</li>
            </ul>
          </>
        ) : (
          <p className="muted">后台未连接。</p>
        )}
      </details>
      <section className="card">
        <h2>最近事件</h2>
        {events.length ? (
          <ul className="mono events">
            {events.slice(0, 30).map((e, i) => (
              <li key={i}>{new Date(e.ts * 1000).toLocaleTimeString()} · {e.kind}</li>
            ))}
          </ul>
        ) : (
          <p className="muted">还没有事件。跑一个下载或解压任务，这里会实时滚。</p>
        )}
      </section>
    </>
  );
}
