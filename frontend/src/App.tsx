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
import { AppShell } from "./shell/AppShell";
import { TaskActions } from "./shell/Panels";
import { combineJobs, isUserArea, taskDetail, taskDisplay, topDirs } from "./shell/model";
import { PrelaunchReportView, SafetyConfirmModal, SecretField, TaskStatusBadge, TranslateOverlay } from "./components";
import type {
  CleanupPlan,
  PrelaunchReport,
  QuarantineEntry,
  QuarantineList,
  QuarantineRestorePlan,
  QuarantinePurgePlan,
  SidecarStatus,
  StorageReport,
  UninstallPlan,
  VolumeRename,
  VolumeRepair,
  VolumeVerifyEntry,
  VolumeVerifyJob,
  VolumeVerifyRowStatus,
} from "./types/api";
import "./App.css";
import "./PanLogin.css";
import baiduIcon from "./assets/pan/baidu.png";
import quarkIcon from "./assets/pan/quark.png";
import pan123Icon from "./assets/pan/pan123.png";
import aliyunIcon from "./assets/pan/aliyun.png";
import ucIcon from "./assets/pan/uc.png";
import tianyiIcon from "./assets/pan/tianyi.png";
import yidongIcon from "./assets/pan/yidong.png";
import pan115Icon from "./assets/pan/115.png";
import gdriveIcon from "./assets/pan/gdrive.png";
import onedriveIcon from "./assets/pan/onedrive.png";
import dropboxIcon from "./assets/pan/dropbox.png";
import megaIcon from "./assets/pan/mega.png";
import pikpakIcon from "./assets/pan/pikpak.png";
import telegramIcon from "./assets/pan/telegram.png";

// 网盘清单（#123/#124）：官方 logo 随包，登录入口按 OpenList 驱动生成。
// qr=扫码登录获取凭证；openlist=经中转层登录；none=免登；pending=待接明说。
const PAN_PROVIDERS = [
  { id: "baidu", name: "百度网盘", icon: baiduIcon, login: "qr" },
  { id: "quark", name: "夸克网盘", icon: quarkIcon, login: "qr" },
  { id: "pan123", name: "123云盘", icon: pan123Icon, login: "qr" },
  { id: "aliyun", name: "阿里云盘", icon: aliyunIcon, login: "openlist" },
  { id: "uc", name: "UC网盘", icon: ucIcon, login: "openlist" },
  { id: "tianyi", name: "天翼云盘", icon: tianyiIcon, login: "openlist" },
  { id: "yidong", name: "移动云盘", icon: yidongIcon, login: "openlist" },
  { id: "115", name: "115网盘", icon: pan115Icon, login: "openlist" },
  { id: "gdrive", name: "Google Drive", icon: gdriveIcon, login: "openlist" },
  { id: "onedrive", name: "OneDrive", icon: onedriveIcon, login: "openlist" },
  { id: "dropbox", name: "Dropbox", icon: dropboxIcon, login: "openlist" },
  { id: "mega", name: "Mega", icon: megaIcon, login: "none" },
  { id: "pikpak", name: "PikPak", icon: pikpakIcon, login: "pending" },
  { id: "telegram", name: "Telegram", icon: telegramIcon, login: "telegram" },
] as const;

function linkKind(text: string): string {
  const t = text.trim();
  if (!t) return "";
  if (/magnet:\?/i.test(t)) return "识别为磁力链接，点下载即可";
  if (/(t\.me|telegram\.me)\//i.test(t)) return "识别为 Telegram 链接，公开频道点下载即可，私有频道需登录";
  if (/(pan\.quark\.cn|pan\.baidu\.com|123pan|123865|mega\.nz|alipan\.com|drive\.uc\.cn|cloud\.189\.cn|yun\.139\.com|115\.com|drive\.google\.com|onedrive\.live\.com|1drv\.ms|dropbox\.com|pikpak\.com)/i.test(t))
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
    } catch (e) {
      if (current !== generation.current) return;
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
        setConnDetail("程序的后台部分没有启动成功。可以试试：1) 完全关闭本程序后重新打开；2) 重启电脑；3) 看是否被杀毒软件拦截。还不行就点「复制诊断信息」发给维护者求助。");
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
        if (active) { stopStream.current?.(); setConn("unreachable"); setConnDetail("和后台部分的连接断开了，你的文件不会丢。可以试试：完全关闭本程序后重新打开；还不行就点「复制诊断信息」求助。"); }
      }
    };
    void sync();
    const timer = stream !== "connected" ? window.setInterval(sync, 5000) : undefined;
    return () => { active = false; window.clearInterval(timer); };
  }, [conn, stream]);

  const connection = <section className="card connect-card">
    <h2>{conn === "checking" ? "正在连接本地服务…" : conn === "unauthorized" ? "需要本地连接密钥" :
      conn === "not_configured" ? "尚未设置工作区" : "未连接到本地服务"}</h2>
    {conn !== "checking" && <>
      <p>{connDetail}</p>
      {runtime === "browser" && <TokenForm onSaved={connect} />}
      <button onClick={connect}>重试连接</button>
      <button onClick={() => void navigator.clipboard?.writeText(
        `GG-Agent 诊断信息\n状态: ${conn}\n运行方式: ${runtime || "未知"}\n详情: ${connDetail}\n时间: ${new Date().toISOString()}`)}>
        复制诊断信息
      </button>
      {conn === "not_configured" && <p className="muted">工作区就是存放下载和解压游戏的文件夹，建议选空间大的磁盘。设置方法见 README「三步上手」。</p>}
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
      {page === "设置" && <SettingsPage status={status} events={events} runtime={runtime} stream={stream} onReconnect={connect} />}
    </>}
  </AppShell><TranslateOverlay /></>;
}

function TokenForm({ onSaved }: { onSaved: () => void }) {
  const [value, setValue] = useState(getToken());
  return (
    <div className="row">
      <SecretField label="本地连接密钥" value={value} onChange={setValue} />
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
                else if (p.login === "openlist") { setPanSel(p.id); setQrMsg(`${p.name}经 OpenList 中转登录，配置好中转层后在这里获取凭证；未配置时贴分享链接可先试。`); }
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
        <h2>解析汉化补丁</h2>
        <p className="muted">粘贴分享文案，提取补丁链接。在线搜索暂不可用。</p>
        <textarea rows={4} placeholder="粘贴补丁分享文案" value={text} onChange={(e) => { setText(e.target.value); setParsed(null); }} />
        <div className="row">
          <input placeholder="本体版本（可选，如 v1.0）" value={version} onChange={(e) => setVersion(e.target.value)} />
          <button onClick={() => api.parseShare(text, version || undefined).then(setParsed).catch((e) => setError(errorText(e)))}>
            解析
          </button>
        </div>
        {parsed && (
          <div className="mono">
            {parsed.urls.length ? parsed.urls.map((u: string) => <div key={u}>{sourceName(u)}</div>) : <div>未找到网盘链接。</div>}
            {parsed.pwd && <SecretField label="提取码" value={parsed.pwd} allowCopy onChange={pwd => setParsed({ ...parsed, pwd })} />}
          </div>
        )}
      </section>
      <section className="card">
        <h2>实时翻译 · 引擎检测</h2>
        <div className="row">
          <select aria-label="选择游戏" value={game} onChange={(e) => setGame(e.target.value)}>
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
              {engine.engine === "unknown" && "（暂未识别）"}
            </p>
            <p className="warn-text">{engine.detail}</p>
            <details><summary>查看翻译配置摘要</summary>
              <p>翻译服务：{engine.luna_config_preview.translate.backend} · 模型：{engine.luna_config_preview.translate.model}</p>
              <p>语言：{engine.luna_config_preview.translate.source_lang} → {engine.luna_config_preview.translate.target_lang}</p>
            </details>
          </div>
        )}
        <ErrorBox error={error} />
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
    <p className="muted">清理和卸载的文件先隔离在这里（保留 {list?.retain_days ?? 30} 天，可复原），
      过了保留期的清理是真删。删除、恢复前都会让你核对范围。</p>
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
                <td className="mono">{entry.original ?? entry.name}{entry.conflict && <span className="error">（原位置已有同名文件）</span>}</td>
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
      <section className="card">
        <h2>空间占用</h2>
        <div className="row">
          <button onClick={() => run(async () => { await api.scan(); reload(); })}>扫描游戏区</button>
          {storage && <span className="muted">工作区共 {formatBytes(storage.total_bytes)}</span>}
        </div>
        {storage && (
          <div className="zones">
            {Object.entries(storage.zones).map(([name, size]: [string, number]) => (
              <div key={name}>
                <span>{name === ".quarantine" ? "隔离区" : name}</span>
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
        {prelaunch && <PrelaunchReportView report={prelaunch} onClose={() => setPrelaunch(null)} />}
        {uninstall && <SafetyConfirmModal kind="uninstall" scope={uninstall} onClose={() => setUninstall(null)}
          onConfirm={async planId => {
            const receipt = await api.uninstallConfirm(planId);
            const done = await api.uninstallExecute(planId, receipt.confirmation_token);
            setNotice(`已把 ${done.game} 移入隔离区：${done.quarantined_to}`);
            setUninstall(null);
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

function SettingsPage({ status, events, runtime, stream, onReconnect }: {
  status: SidecarStatus | null; events: Pick<SidecarEvent, "kind" | "ts">[];
  runtime: string; stream: StreamState | "off"; onReconnect: () => void;
}) {
  return (
    <>
      <section className="card">
        <h2>本地服务</h2>
        {status ? (
          <>
            <p>
              版本 <code>{status.version}</code> · 平台 <code>{status.platform}</code> · 运行方式{" "}
              <code>{runtime || "?"}</code> · 事件流 <code>{stream}</code>
            </p>
            <p className="mono">工作区：{status.workspace}{getBase() && ` · 地址：${getBase()}`}</p>
            <h3>能力</h3>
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
              <li>M4 数据修改：后端还没有实现，这一轮没接，也没放假页面。</li>
            </ul>
          </>
        ) : (
          <p className="muted">本地服务未连接。</p>
        )}
        {runtime === "browser" && <TokenForm onSaved={onReconnect} />}
      </section>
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
