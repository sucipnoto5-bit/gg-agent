import { useCallback, useEffect, useRef, useState } from "react";
import { ExternalLink, Folder, RefreshCw, FileDown, Save, CheckCircle2 } from "lucide-react";
import { api, errorText, SidecarError, type Job } from "../api";
import { tZh, useT, type T } from "../i18n";
import { ExperimentalSection } from "./ExperimentalSection";
import { Panel } from "../shell/Panels";
import type {
  EngineTaskView,
  PanAccountView,
  PanDriveListResult,
  PanEntry,
  PanProviderInfo,
  PanSaveResult,
  PanShareOpenResult,
  SidecarStatus,
} from "../types/api";
import baiduIcon from "../assets/pan/baidu.svg";
import quarkIcon from "../assets/pan/quark.svg";
import pan123Icon from "../assets/pan/pan123.svg";
import aliyunIcon from "../assets/pan/aliyun.svg";
import ucIcon from "../assets/pan/uc.svg";
import tianyiIcon from "../assets/pan/tianyi.svg";
import yidongIcon from "../assets/pan/yidong.svg";
import pan115Icon from "../assets/pan/115.svg";
import xunleiIcon from "../assets/pan/xunlei.svg";
import gdriveIcon from "../assets/pan/gdrive.svg";
import onedriveIcon from "../assets/pan/onedrive.svg";
import dropboxIcon from "../assets/pan/dropbox.svg";
import megaIcon from "../assets/pan/mega.svg";
import pikpakIcon from "../assets/pan/pikpak.svg";
import telegramIcon from "../assets/pan/telegram.svg";

const PAN_ICONS: Record<string, string> = {
  baidu: baiduIcon,
  quark: quarkIcon,
  pan123: pan123Icon,
  aliyun: aliyunIcon,
  uc: ucIcon,
  tianyi: tianyiIcon,
  yidong: yidongIcon,
  "115": pan115Icon,
  xunlei: xunleiIcon,
  gdrive: gdriveIcon,
  onedrive: onedriveIcon,
  dropbox: dropboxIcon,
  mega: megaIcon,
  pikpak: pikpakIcon,
  telegram: telegramIcon,
};

function fmtSize(n?: number): string {
  if (n === undefined || n === null || n < 0) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function statusShort(a?: PanAccountView, t: T = tZh): string {
  if (!a) return t("加载中");
  if (a.provider === "mega") return t("免登录");
  if (a.expired) return t("已失效");
  if (a.loggedIn) return a.nickname ? t("已登录·{nickname}", { nickname: a.nickname }) : t("已登录");
  return t("未登录");
}

function dotClass(a?: PanAccountView): string {
  if (!a) return "dot-muted";
  if (a.provider === "mega") return "dot-free";
  if (a.expired) return "dot-warn";
  if (a.loggedIn) return "dot-ok";
  return "dot-muted";
}

// 引擎任务状态码 → 显示文案；状态码本身是数据标识符，不翻译
function engineTaskLabel(status: string, t: T = tZh): string {
  const map: Record<string, string> = {
    queued: t("排队中"),
    downloading: t("下载中"),
    paused: t("已暂停"),
    done: t("已完成"),
    completed: t("已完成"),
    failed: t("失败"),
    cancelled: t("已取消"),
    merging: t("合并中"),
    verifying: t("校验中"),
  };
  return map[status] || status;
}

interface PanHubProps {
  onJob?: (job: Job) => void;
  initialText?: string;
  status?: SidecarStatus | null;
  refreshKey?: number;
}

export function PanHub({ onJob, initialText, refreshKey }: PanHubProps) {
  const t = useT();
  const [providers, setProviders] = useState<PanProviderInfo[]>([]);
  const [accounts, setAccounts] = useState<Record<string, PanAccountView>>({});
  const [modalId, setModalId] = useState("");
  const [loadNote, setLoadNote] = useState("");

  // 分享解析/下载/转存状态
  const [shareText, setShareText] = useState(initialText || "");
  const [sharePwd, setSharePwd] = useState("");
  const [shareBusy, setShareBusy] = useState(false);
  const [shareError, setShareError] = useState("");
  const [shareErrUrl, setShareErrUrl] = useState("");
  const [shareRes, setShareRes] = useState<PanShareOpenResult | null>(null);
  const [viewEntries, setViewEntries] = useState<PanEntry[]>([]);
  const [dirStack, setDirStack] = useState<Array<{ dirId: string; name: string; entries: PanEntry[] }>>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [targetDir, setTargetDir] = useState("/GG-Agent转存"); // i18n:ignore 网盘内路径默认值，兼作数据标识符
  const [actionBusy, setActionBusy] = useState(false);
  const [saveResult, setSaveResult] = useState<PanSaveResult | null>(null);
  const [actionMsg, setActionMsg] = useState("");

  const [engineTasks, setEngineTasks] = useState<EngineTaskView[]>([]);

  const refreshAccounts = useCallback((force = false): Promise<void> => {
    return api
      .panAccounts(force)
      .then((r) => {
        const map: Record<string, PanAccountView> = {};
        for (const a of r.accounts) map[a.provider] = a;
        setAccounts(map);
      })
      .catch((e) => {
        setLoadNote(errorText(e));
      });
  }, []);

  useEffect(() => {
    let alive = true;
    api
      .panProviders()
      .then((r) => {
        if (alive) setProviders(r.providers);
      })
      .catch((e) => {
        if (alive) setLoadNote(errorText(e));
      });
    let attempt = 0;
    let retryTimer: number | undefined;
    const loadAccounts = () => {
      api
        .panAccounts(false)
        .then((r) => {
          if (!alive) return;
          const map: Record<string, PanAccountView> = {};
          for (const a of r.accounts) map[a.provider] = a;
          setAccounts(map);
          setLoadNote("");
        })
        .catch((e) => {
          if (!alive) return;
          // 引擎 / OpenList 刚拉起时第一次请求可能失败，自动重试几次，别让卡片一直「加载中」
          attempt += 1;
          if (attempt <= 6) {
            retryTimer = window.setTimeout(loadAccounts, 2500);
          } else {
            setLoadNote(t("账号状态加载失败：{message}", { message: errorText(e) }));
          }
        });
    };
    loadAccounts();
    return () => {
      alive = false;
      window.clearTimeout(retryTimer);
    };
  }, [refreshKey, t]);

  const [prevInitial, setPrevInitial] = useState(initialText);
  if (initialText !== prevInitial) {
    setPrevInitial(initialText);
    if (initialText) setShareText(initialText);
  }

  // 引擎下载队列进度：有任务时 3s 一刷
  useEffect(() => {
    let alive = true;
    const pull = () => {
      api
        .panEngineTasks()
        .then((r) => {
          if (alive) setEngineTasks(r.tasks || []);
        })
        .catch(() => undefined);
    };
    pull();
    const t = window.setInterval(pull, 3500);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
  }, []);

  const modalProvider = providers.find((p) => p.id === modalId) || null;

  const openShare = async (overrideText?: string, overridePwd?: string) => {
    const text = (overrideText ?? shareText).trim();
    const pwd = overridePwd !== undefined ? overridePwd : sharePwd.trim();
    if (!text) return;
    setShareBusy(true);
    setShareError("");
    setShareErrUrl("");
    setActionMsg("");
    setSaveResult(null);
    setDirStack([]);
    setSelected(new Set());
    try {
      const r = await api.panShareOpen(text, pwd);
      setShareRes(r);
      setViewEntries(r.entries || []);
      if (!r.needPassword && !r.needLogin) setSharePwd("");
    } catch (e) {
      setShareRes(null);
      setShareError(errorText(e));
      const detailUrl = e instanceof SidecarError ? String(e.details?.url || "") : "";
      setShareErrUrl(detailUrl && detailUrl.startsWith("http") ? detailUrl : "");
    } finally {
      setShareBusy(false);
    }
  };

  const enterDir = async (e: PanEntry) => {
    if (!shareRes) return;
    setShareBusy(true);
    setShareError("");
    try {
      const r = await api.panShareListDir(shareRes.sessionKey, e.id, e.name);
      setDirStack((st) => [...st, { dirId: e.id, name: e.name, entries: r.entries || [] }]);
      setViewEntries(r.entries || []);
      setSelected(new Set());
    } catch (err) {
      setShareError(errorText(err));
    } finally {
      setShareBusy(false);
    }
  };

  const backToLayer = (idx: number) => {
    // idx = -1 表示根目录
    if (idx === -1) {
      setDirStack([]);
      setViewEntries(shareRes?.entries || []);
    } else {
      const next = dirStack.slice(0, idx + 1);
      setDirStack(next);
      setViewEntries(next[next.length - 1].entries);
    }
    setSelected(new Set());
  };

  const toggleSelect = (id: string) => {
    setSelected((prev) => {
      const n = new Set(prev);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  };

  const allSelected = viewEntries.length > 0 && viewEntries.every((e) => selected.has(e.id));
  const selectedEntries = viewEntries.filter((e) => selected.has(e.id));

  const doDownload = async () => {
    if (!shareRes || !selectedEntries.length) return;
    setActionBusy(true);
    setShareError("");
    setShareErrUrl("");
    setActionMsg("");
    setSaveResult(null);
    try {
      const toSend = shareRes.route === "openlist" || shareRes.route === "aliyun" || shareRes.route === "uc"
        ? selectedEntries.filter((e) => !e.isDir)
        : selectedEntries;
      if (!toSend.length) {
        setShareError(t("直下模式请勾选文件（文件夹请进入后勾选文件，或点击「转存到我的网盘」）。"));
        return;
      }
      const r = await api.panShareDownload(shareRes.sessionKey, toSend);
      if (r.job) onJob?.(r.job);
      setActionMsg(
        r.detail ||
          (r.job
            ? t("已创建本地下载任务「{name}」，进度见下方任务列表（文件落在 downloads 目录）。", { name: r.job.label || r.job.kind || t("下载") })
            : t("已开始下载。")),
      );
      // 若是引擎队列下载，立即刷一次引擎任务列表
      if (r.route === "engine") {
        api.panEngineTasks().then((x) => setEngineTasks(x.tasks || [])).catch(() => undefined);
      }
    } catch (e) {
      setShareError(errorText(e));
    } finally {
      setActionBusy(false);
    }
  };

  const doSave = async () => {
    if (!shareRes || !selectedEntries.length) return;
    setActionBusy(true);
    setShareError("");
    setShareErrUrl("");
    setActionMsg("");
    setSaveResult(null);
    try {
      const r = await api.panShareSave(shareRes.sessionKey, selectedEntries, targetDir.trim() || "/GG-Agent转存"); // i18n:ignore 网盘内路径默认值
      setSaveResult(r);
      void refreshAccounts(true);
    } catch (e) {
      setShareError(errorText(e));
    } finally {
      setActionBusy(false);
    }
  };

  const activeAccountsCount = Object.values(accounts).filter((a) => a.loggedIn && a.provider !== "mega").length;

  return (
    <section className="card panhub" data-testid="pan-hub">
      <div className="row panhub-head">
        <h2>{t("网盘与 Telegram")}</h2>
        <span className="muted small">
          {t("已登录 {count} 个网盘 · 点图标登录/管理/浏览文件", { count: activeAccountsCount })}
        </span>
        <button className="small-btn" onClick={() => refreshAccounts(true)} title={t("向网盘重新校验登录状态")}>
          <RefreshCw size={14} /> {t("刷新校验状态")}
        </button>
      </div>
      <p className="muted small">
        {t("绿色点＝已登录可用，红色点＝登录失效需重登。支持登录、登录态校验、分享解析下载与转存到自己网盘。")}
      </p>
      {loadNote && <p className="pan-error">{loadNote}</p>}

      {/* #140：Telegram 渠道属实验功能，默认折叠不占新手主路径 */}
      {(() => {
        const core = providers.filter((p) => p.channel !== "telegram");
        const experimental = providers.filter((p) => p.channel === "telegram");
        const renderBtn = (p: PanProviderInfo) => {
          const acc = accounts[p.id];
          const titleText = p.note || t("{name}：{status}", { name: p.name, status: statusShort(acc, t) });
          return (
            <button
              key={p.id}
              className={`pan-btn panhub-item ${modalId === p.id ? "active" : ""}`}
              title={titleText}
              aria-label={t("{name} {status}", { name: p.name, status: statusShort(acc, t) })}
              onClick={() => setModalId(p.id)}
            >
              <span className="pan-icon-wrap">
                <img src={PAN_ICONS[p.id]} alt={p.name} />
                <i className={`pan-status-dot ${dotClass(acc)}`} />
              </span>
              <span>{p.name}</span>
              <small className="pan-substatus">{statusShort(acc, t).slice(0, 10)}</small>
            </button>
          );
        };
        return <>
          {core.length > 0 && <div className="pan-row">{core.map(renderBtn)}</div>}
          {experimental.length > 0 && (
            <ExperimentalSection storageKey="pan-telegram" title={t("Telegram 频道")}>
              <div className="pan-row">{experimental.map(renderBtn)}</div>
              <p className="muted small">{t("Telegram 渠道尚未完全稳定，登录与频道下载可能出现失败，失败不影响其他网盘使用。")}</p>
            </ExperimentalSection>
          )}
        </>;
      })()}

      {/* 分享解析、下载源、转存 */}
      <div className="panhub-share-box">
        <h3>{t("解析分享 · 下载源 · 转存到我的网盘")}</h3>
        <p className="muted small">
          {t("支持百度、夸克、123云盘、PikPak、Mega、阿里云盘、UC网盘、115、OneDrive、Google Drive、Dropbox 等分享链接。贴整段分享文案也行（提取码会自动识别，也可在下方手动补填）。")}
        </p>
        <textarea
          rows={2}
          placeholder={t("粘贴网盘分享链接或整段分享文案（例如 https://pan.quark.cn/s/xxx 提取码: 1234）")}
          value={shareText}
          onChange={(e) => setShareText(e.target.value)}
        />
        <div className="row panhub-share-actions">
          <input
            className="pwd-input"
            placeholder={t("提取码（链接没带或需要时填）")}
            value={sharePwd}
            onChange={(e) => setSharePwd(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void openShare();
            }}
          />
          <button className="primary" disabled={shareBusy || !shareText.trim()} onClick={() => openShare()}>
            {shareBusy ? t("解析中…") : t("解析分享")}
          </button>
          <input
            className="target-dir-input"
            placeholder={t("转存目标目录（网盘内路径）")}
            title={t("转存后文件保存在你网盘里的哪个目录")}
            value={targetDir}
            onChange={(e) => setTargetDir(e.target.value)}
          />
        </div>

        {shareError && (
          <div className="pan-error" role="alert">
            <div>{shareError}</div>
            {shareErrUrl && (
              <button
                className="small-btn"
                style={{ marginTop: 6 }}
                onClick={() => api.panOpenExternal(shareErrUrl).catch((e) => setShareError(errorText(e)))}
              >
                <ExternalLink size={13} /> {t("在浏览器打开分享链接")}
              </button>
            )}
          </div>
        )}

        {shareRes?.needPassword && (
          <div className="panhub-hint warn">
            {shareRes.wrongPassword
              ? t("提取码不对，请核对后重新输入上面的提取码再点「解析分享」。")
              : t("该分享需要提取码，请在上方填入提取码后点「解析分享」。")}
          </div>
        )}

        {shareRes?.needLogin && (
          <div className="panhub-hint warn">
            {shareRes.downloadNote}
            <div style={{ marginTop: 8 }}>
              <button className="primary small-btn" onClick={() => setModalId(shareRes.provider)}>
                {t("立即登录 {name}", { name: shareRes.providerName })}
              </button>
            </div>
          </div>
        )}

        {shareRes && !shareRes.needPassword && !shareRes.needLogin && (
          <div className="panhub-result">
            <div className="row panhub-result-head">
              <strong>{shareRes.title}</strong>
              <span className="pan-badge">{shareRes.providerName}</span>
              <span className="muted small">
                {t("{count} 项 · {route}", {
                  count: viewEntries.length,
                  route: shareRes.route === "engine" ? t("网盘引擎直连") : t("网盘通道"),
                })}
              </span>
            </div>

            <div className="panhub-breadcrumb row">
              <button className="link-btn" onClick={() => backToLayer(-1)}>
                {t("分享根目录")}
              </button>
              {dirStack.map((d, i) => (
                <span key={d.dirId + i}>
                  {" / "}
                  <button className="link-btn" onClick={() => backToLayer(i)}>
                    {d.name}
                  </button>
                </span>
              ))}
            </div>

            {shareRes.downloadNote && <p className="muted small">{shareRes.downloadNote}</p>}

            <div className="panhub-table-wrap">
              <table className="panhub-table">
                <thead>
                  <tr>
                    <th style={{ width: 34 }}>
                      <input
                        type="checkbox"
                        checked={allSelected}
                        onChange={() => {
                          if (allSelected) setSelected(new Set());
                          else setSelected(new Set(viewEntries.map((e) => e.id)));
                        }}
                      />
                    </th>
                    <th>{t("文件名")}</th>
                    <th style={{ width: 100 }}>{t("大小")}</th>
                  </tr>
                </thead>
                <tbody>
                  {viewEntries.map((e) => (
                    <tr key={e.id}>
                      <td>
                        <input
                          type="checkbox"
                          checked={selected.has(e.id)}
                          onChange={() => toggleSelect(e.id)}
                        />
                      </td>
                      <td className="pan-file-cell">
                        {e.isDir ? (
                          <button className="link-btn file-link" onClick={() => enterDir(e)} title={t("点击进入文件夹")}>
                            <Folder size={15} /> {e.name}
                          </button>
                        ) : (
                          <span>{e.name}</span>
                        )}
                      </td>
                      <td>{e.isDir ? t("目录") : fmtSize(e.size)}</td>
                    </tr>
                  ))}
                  {!viewEntries.length && (
                    <tr>
                      <td colSpan={3} className="muted">
                        {t("这个目录是空的")}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>

            <div className="row panhub-op-row">
              <button
                className="primary"
                disabled={actionBusy || !selectedEntries.length || !shareRes.canDownload}
                onClick={doDownload}
                title={shareRes.canDownload ? t("下载勾选的文件") : shareRes.downloadNote || t("当前通道不支持直接下载")}
              >
                <FileDown size={15} /> {t("下载选中到本地")}
              </button>
              {!shareRes.canDownload && !shareRes.canTransfer && shareRes.downloadNote && (
                <button className="primary" onClick={() => setModalId(shareRes.provider)}>
                  {t("立即登录 {name}", { name: shareRes.providerName })}
                </button>
              )}
              {shareRes.canTransfer && (
                <button className="primary" disabled={actionBusy || !selectedEntries.length} onClick={doSave}>
                  <Save size={15} /> {t("转存到我的{name}", { name: shareRes.providerName })}
                </button>
              )}
              <span className="muted small">
                {t("已选 {count} 项 · 转存目录：{dir}", {
                  count: selectedEntries.length,
                  dir: targetDir || "/GG-Agent转存", // i18n:ignore 网盘内路径默认值
                })}
              </span>
            </div>
            {shareRes.transferNote && <p className="muted small">{t("说明：{note}", { note: shareRes.transferNote })}</p>}
            {actionMsg && (
              <p className="panhub-ok" role="status">
                <CheckCircle2 size={15} /> {actionMsg}
              </p>
            )}
            {saveResult && (
              <div className={`panhub-save-report ${saveResult.errors.length ? "has-err" : "ok"}`}>
                <strong>{saveResult.message}</strong>
                {!!saveResult.saved.length && (
                  <ul>
                    {saveResult.saved.slice(0, 20).map((s, i) => (
                      <li key={i}>{s.path || s.name}</li>
                    ))}
                    {saveResult.saved.length > 20 && <li>{t("…共 {count} 项", { count: saveResult.saved.length })}</li>}
                  </ul>
                )}
                {!!saveResult.errors.length && (
                  <ul className="err-list">
                    {saveResult.errors.slice(0, 10).map((er, i) => (
                      <li key={i}>{er}</li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {!!engineTasks.length && (
        <details className="panhub-engine-queue" open>
          <summary>
            {t("网盘引擎下载队列（{count} 个进行中）", {
              count: engineTasks.filter((task) => task.status === "downloading" || task.status === "queued").length,
            })}
          </summary>
          <table className="panhub-table">
            <thead>
              <tr>
                <th>{t("任务")}</th>
                <th>{t("来源")}</th>
                <th>{t("进度")}</th>
                <th>{t("状态")}</th>
              </tr>
            </thead>
            <tbody>
              {engineTasks.slice(0, 30).map((task) => {
                const pct = task.size && task.size > 0 ? Math.min(100, Math.round(((task.downloaded || 0) / task.size) * 100)) : 0;
                return (
                  <tr key={task.id}>
                    <td>{task.name || task.id}</td>
                    <td>{task.provider || "—"}</td>
                    <td>
                      {task.size
                        ? t("{percent}%（{downloaded} / {size}）", {
                          percent: pct,
                          downloaded: fmtSize(task.downloaded),
                          size: fmtSize(task.size),
                        })
                        : "—"}
                    </td>
                    <td>
                      {engineTaskLabel(task.status || "", t)}
                      {task.error && <span className="pan-err-inline">（{task.error}）</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </details>
      )}

      {modalProvider &&
        (modalProvider.channel === "telegram" ? (
          <TelegramModal onClose={() => { setModalId(""); void refreshAccounts(false); }} />
        ) : (
          <ProviderModal
            provider={modalProvider}
            account={accounts[modalProvider.id]}
            onClose={() => {
              setModalId("");
              void refreshAccounts(false);
            }}
            onLoginSuccess={() => {
              void refreshAccounts(true);
            }}
            onJob={(j) => onJob?.(j)}
          />
        ))}
    </section>
  );
}

/* --------------------------------------------------------------------------
 * 单个网盘登录与管理弹窗
 * ------------------------------------------------------------------------ */
function ProviderModal({
  provider,
  account,
  onClose,
  onLoginSuccess,
  onJob,
}: {
  provider: PanProviderInfo;
  account?: PanAccountView;
  onClose: () => void;
  onLoginSuccess: () => void;
  onJob: (j: Job) => void;
}) {
  const t = useT();
  const modes = provider.login_modes || [];
  const [modeIdx, setModeIdx] = useState(0);
  const mode = modes[modeIdx];

  const [qr, setQr] = useState<{ id: string; image?: string; hint?: string; link?: string; link2?: string } | null>(null);
  const [qrState, setQrState] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [token, setToken] = useState("");
  const [form, setForm] = useState<Record<string, string>>({});
  const [forceForm, setForceForm] = useState(false);
  const [webLogin, setWebLogin] = useState<{ session: string; state: string; message?: string } | null>(null);
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const webTimerRef = useRef<number | undefined>(undefined);
  const webSessionRef = useRef<string>("");
  const webPollingRef = useRef(false);
  const unmountedRef = useRef(false);

  // 网盘内文件浏览状态
  const [driveData, setDriveData] = useState<PanDriveListResult | null>(null);
  const [driveSel, setDriveSel] = useState<Set<string>>(new Set());
  const [driveBusy, setDriveBusy] = useState(false);
  const [driveErr, setDriveErr] = useState("");

  const timerRef = useRef<number | undefined>(undefined);
  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      window.clearInterval(timerRef.current);
      window.clearInterval(webTimerRef.current);
      if (webSessionRef.current) {
        void api.panWebLoginCancel(webSessionRef.current).catch(() => undefined);
      }
    };
  }, []);

  const stopTimer = () => {
    window.clearInterval(timerRef.current);
    timerRef.current = undefined;
  };

  const stopWebTimer = () => {
    window.clearInterval(webTimerRef.current);
    webTimerRef.current = undefined;
  };

  const startWebLogin = async () => {
    setError("");
    setNotice("");
    setBusy(true);
    stopTimer();
    stopWebTimer();
    // 重复发起登录时先收掉上一次的浏览器会话，避免残留进程与回调抢占
    if (webSessionRef.current) {
      const prev = webSessionRef.current;
      webSessionRef.current = "";
      void api.panWebLoginCancel(prev).catch(() => undefined);
    }
    try {
      const r = await api.panWebLoginStart(provider.id, clientId.trim(), clientSecret.trim());
      // 组件在等待后端起浏览器期间卸载时，立刻收掉刚创建的会话，避免残留浏览器进程
      if (unmountedRef.current) {
        void api.panWebLoginCancel(r.session).catch(() => undefined);
        return;
      }
      webPollingRef.current = false;
      webSessionRef.current = r.session;
      setWebLogin({
        session: r.session,
        state: "waiting",
        message: r.redirectUri
          ? t("已打开官方授权页，回调地址：{url}，授权完成后会自动回传…", { url: r.redirectUri })
          : t("已打开浏览器，请在弹出的网页中登录…"),
      });
      let pollFailures = 0;
      webTimerRef.current = window.setInterval(() => {
        // 后端响应慢于轮询间隔时跳过本轮，避免重叠轮询把已确认的终态误报成 404
        if (webPollingRef.current) return;
        webPollingRef.current = true;
        api
          .panWebLoginPoll(r.session)
          .then((st) => {
            pollFailures = 0;
            if (st.state === "confirmed") {
              stopWebTimer();
              webSessionRef.current = "";
              const acc = (st.account || {}) as { nickname?: string };
              setWebLogin(null);
              setNotice(t("网页登录成功！已自动回传并校验登录态{suffix}", {
                suffix: acc.nickname ? t("（{nickname}）", { nickname: acc.nickname }) : "",
              }));
              onLoginSuccess();
            } else if (st.state === "failed" || st.state === "expired" || st.state === "cancelled") {
              stopWebTimer();
              webSessionRef.current = "";
              setWebLogin(null);
              if (st.state !== "cancelled") setError(st.message || t("网页登录未完成，请重试"));
            } else {
              setWebLogin({ session: r.session, state: st.state, message: st.message });
            }
          })
          .catch((e) => {
            // 单次轮询抖动不应中断 5 分钟授权窗口，连续失败才提示
            pollFailures += 1;
            if (pollFailures < 3) return;
            stopWebTimer();
            webSessionRef.current = "";
            setWebLogin(null);
            setError(errorText(e));
          })
          .finally(() => {
            webPollingRef.current = false;
          });
      }, 1500);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const cancelWebLogin = async () => {
    const sid = webSessionRef.current || webLogin?.session || "";
    stopWebTimer();
    webSessionRef.current = "";
    setWebLogin(null);
    if (sid) {
      await api.panWebLoginCancel(sid).catch(() => undefined);
    }
  };

  const startQr = async () => {
    setError("");
    setNotice("");
    setQrState("");
    setBusy(true);
    stopTimer();
    try {
      const r = await api.panQrStart(provider.id);
      setQr(r);
      setQrState("waiting");
      if (!r.image && (r.link || r.link2)) {
        setQrState("oauth");
      }
      if (mode?.auto_open && (r.link || r.link2)) {
        setQrState("oauth");
        void api.panOpenExternal(r.link || r.link2!).catch((e) => setError(errorText(e)));
      }
      timerRef.current = window.setInterval(() => {
        api
          .panQrPoll(provider.id, r.id)
          .then((s) => {
            if (s.state === "scanned") setQrState("scanned");
            else if (s.state === "confirmed") {
              stopTimer();
              setQrState("confirmed");
              const accObj = (s.account || {}) as { nickname?: string };
              setNotice(t("登录成功！{detail}", {
                detail: accObj.nickname ? t("账号：{nickname}", { nickname: accObj.nickname }) : t("新登录态已保存并生效"),
              }));
              onLoginSuccess();
            } else if (s.state === "expired" || s.state === "rejected") {
              stopTimer();
              setQrState(s.state);
            }
          })
          .catch((e) => setError(errorText(e)));
      }, 2500);
    } catch (e) {
      setError(errorText(e));
      setQr(null);
    } finally {
      setBusy(false);
    }
  };

  const doTokenLogin = async () => {
    if (!token.trim()) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const r = await api.panLoginToken(provider.id, token.trim());
      const accObj = (r.account || {}) as { nickname?: string };
      setNotice(t("登录成功并已验证！{suffix}", {
        suffix: accObj.nickname ? t("账号：{nickname}", { nickname: accObj.nickname }) : "",
      }));
      setToken("");
      onLoginSuccess();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const doFormLogin = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const r = await api.panLoginForm(provider.id, form);
      const accObj = (r.account || {}) as { nickname?: string };
      setNotice(r.account
        ? t("登录成功并验证通过！{nickname}", { nickname: String(accObj.nickname || "") })
        : t("登录成功"));
      setForceForm(false);
      onLoginSuccess();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const doLogout = async () => {
    setBusy(true);
    setError("");
    try {
      await api.panLogout(provider.id);
      setNotice(t("已退出登录并清除本地保存的凭证。"));
      setDriveData(null);
      onLoginSuccess();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const loadDrive = async (path = "") => {
    setDriveBusy(true);
    setDriveErr("");
    try {
      const r = await api.panDriveList(provider.id, path, true);
      setDriveData(r);
      setDriveSel(new Set());
    } catch (e) {
      setDriveErr(errorText(e));
    } finally {
      setDriveBusy(false);
    }
  };

  const downloadDriveSelected = async () => {
    if (!driveData) return;
    setDriveBusy(true);
    setDriveErr("");
    try {
      const entries = driveData.entries.filter((e) => driveSel.has(e.path) && !e.isDir);
      if (!entries.length) {
        setDriveErr(t("请先勾选要下载的文件（进入文件夹勾选文件，不直接下整个文件夹）。"));
        return;
      }
      const r = await api.panDriveDownload(provider.id, entries);
      if (r.job) onJob(r.job);
      setNotice(t("已加入下载任务，进度看下方「任务」列表。"));
    } catch (e) {
      setDriveErr(errorText(e));
    } finally {
      setDriveBusy(false);
    }
  };

  const showManage = account?.loggedIn && !forceForm && provider.id !== "mega";
  const isLogged = account?.loggedIn && !account.expired;

  const loginArea = (
        <div className="pan-login-area">
          {modes.length > 1 && (
            <div className="row pan-mode-tabs">
              {modes.map((m, i) => (
                <button
                  key={m.kind + i}
                  className={`small-btn ${modeIdx === i ? "active" : ""}`}
                  onClick={() => {
                    stopTimer();
                    setQr(null);
                    setQrState("");
                    setModeIdx(i);
                    setError("");
                  }}
                >
                  {m.label}
                </button>
              ))}
            </div>
          )}

          {mode?.kind === "qr" && (
            <div className="qr-dialog">
              <p className="muted">{mode.hint}</p>
              {!qr && (
                <button className="primary" disabled={busy} onClick={startQr}>
                  {busy
                    ? mode.auto_open
                      ? t("正在打开官方授权页…")
                      : t("正在获取二维码…")
                    : mode.auto_open
                      ? t("网页登录 {name}", { name: provider.name })
                      : t("获取{name}登录二维码", { name: provider.name })}
                </button>
              )}
              {qr && (
                <>
                  {!mode.auto_open && qr.image && (
                    <img src={qr.image} alt={t("扫码登录二维码")} width={220} height={220} />
                  )}
                  {qr.link && (
                    <button
                      className={mode.auto_open ? "small-btn" : "primary"}
                      onClick={() => api.panOpenExternal(qr.link!).catch((e) => setError(errorText(e)))}
                    >
                      <ExternalLink size={15} />
                      {mode.auto_open ? t("重新打开授权页") : t("在浏览器打开授权页（点我跳转）")}
                    </button>
                  )}
                  {qr.link2 && qr.link2 !== qr.link && (
                    <p className="muted small">
                      {t("备用短码/链接：")}
                      <button className="link-btn" onClick={() => api.panOpenExternal(qr.link2!).catch((e) => setError(errorText(e)))}>
                        {t("在浏览器打开")}
                      </button>
                    </p>
                  )}
                  <p>
                    {qrState === "waiting" && t("正在等待扫码…")}
                    {qrState === "oauth" &&
                      (mode.auto_open
                        ? t("已打开官方授权页，请在浏览器登录并点「授权」，完成后会自动回传…")
                        : t("已打开本机授权监听，请在浏览器或手机扫码完成授权，页面会自动更新…"))}
                    {qrState === "scanned" && t("已扫码，请在手机上点「确认登录」。")}
                    {qrState === "confirmed" && t("已登录成功！")}
                    {qrState === "expired" && t("二维码已过期，请重新出码。")}
                    {qrState === "rejected" && t("登录被拒绝，请重新出码。")}
                  </p>
                  {qr.hint && !qr.link && <p className="muted small">{qr.hint}</p>}
                  {(qrState === "expired" || qrState === "rejected") && (
                    <button className="primary" disabled={busy} onClick={startQr}>
                      {t("重新获取二维码")}
                    </button>
                  )}
                </>
              )}
            </div>
          )}

          {mode?.kind === "token" && (
            <div className="pan-form-col">
              <label>{mode.label}</label>
              <textarea
                rows={3}
                placeholder={mode.placeholder}
                value={token}
                onChange={(e) => setToken(e.target.value)}
              />
              {mode.help && <p className="muted small">{mode.help}</p>}
              <button className="primary" disabled={busy || !token.trim()} onClick={doTokenLogin}>
                {busy ? t("正在校验…") : t("验证并登录")}
              </button>
            </div>
          )}

          {mode?.kind === "form" && (
            <div className="pan-form-col">
              {mode.oauth_url && (
                <div>
                  <button
                    className="small-btn"
                    onClick={() => api.panOpenExternal(mode.oauth_url!).catch((e) => setError(errorText(e)))}
                  >
                    <ExternalLink size={14} /> {mode.oauth_label || t("打开官方授权工具")}
                  </button>
                </div>
              )}
              {(mode.fields || []).map((f) => (
                <div key={f.name} className="pan-field-item">
                  <label>
                    {f.label} {f.required && <span className="pan-req">*</span>}
                  </label>
                  {f.type === "textarea" ? (
                    <textarea
                      rows={3}
                      placeholder={f.placeholder}
                      value={form[f.name] || ""}
                      onChange={(e) => setForm((prev) => ({ ...prev, [f.name]: e.target.value }))}
                    />
                  ) : (
                    <input
                      type={f.type === "password" ? "password" : "text"}
                      placeholder={f.placeholder}
                      value={form[f.name] || ""}
                      onChange={(e) => setForm((prev) => ({ ...prev, [f.name]: e.target.value }))}
                    />
                  )}
                  {f.help && <p className="muted small">{f.help}</p>}
                </div>
              ))}
              <button className="primary" disabled={busy} onClick={doFormLogin}>
                {busy ? t("正在登录并校验网盘…") : t("登录并校验")}
              </button>
            </div>
          )}
        </div>
  );

  return (
    <Panel title={t("{name} · 登录与账号管理", { name: provider.name })} center wide onClose={onClose}>
      <div className="pan-modal-body">
        {/* 状态卡 */}
        <div className={`pan-account-card ${isLogged ? "is-on" : account?.expired ? "is-exp" : ""}`}>
          <div>
            <strong>
              {provider.id === "mega"
                ? t("免登录渠道")
                : isLogged
                  ? t("已登录{nickname}{vip}", {
                    nickname: account?.nickname ? t("：{nickname}", { nickname: account.nickname }) : "",
                    vip: account?.vip ? t("（{vip}）", { vip: account.vip }) : "",
                  })
                  : account?.expired
                    ? t("登录已失效，请重新登录")
                    : t("当前未登录")}
            </strong>
            {account?.note && <p className="muted small" style={{ margin: "4px 0 0" }}>{account.note}</p>}
          </div>
          {provider.id !== "mega" && isLogged && (
            <div className="row">
              {provider.channel === "openlist" && (
                <button className="small-btn" disabled={busy} onClick={() => loadDrive("")}>
                  {t("浏览我的网盘文件")}
                </button>
              )}
              <button className="small-btn" disabled={busy} onClick={() => setForceForm((v) => !v)}>
                {forceForm ? t("取消切换") : t("换号 / 重登")}
              </button>
              <button className="small-btn danger" disabled={busy} onClick={doLogout}>
                {t("退出登录")}
              </button>
            </div>
          )}
        </div>

        {provider.id === "mega" && (
          <div className="panhub-hint ok">
            {t("Mega 公开分享链接免登录直接下载：把")} <code>https://mega.nz/...</code>{" "}
            {t("链接粘贴到「解析分享」或上方「贴链接，点下载」即可，无需账号。")}
          </div>
        )}

        {provider.webLogin && (
          <div className="pan-web-login">
            <div className="pan-web-login-row">
              <div style={{ minWidth: 0 }}>
                <strong>{t("网页登录（自动回传）")}</strong>
                <p className="muted small" style={{ margin: "4px 0 0" }}>
                  {provider.webLogin.hint}。
                  {provider.webLogin.needsClient
                    ? t("会在默认浏览器打开官方授权页，授权完成后自动本地回调并回传凭证。")
                    : t("会弹出独立浏览器窗口，登录成功后自动回传凭证并关闭。")}
                </p>
              </div>
              {webLogin ? (
                <button className="small-btn" onClick={() => void cancelWebLogin()}>
                  {t("取消")}
                </button>
              ) : (
                <button
                  className="primary"
                  disabled={busy || (provider.webLogin.needsClient === true && !clientId.trim())}
                  onClick={() => void startWebLogin()}
                >
                  {provider.webLogin.label}
                </button>
              )}
            </div>
            {provider.webLogin.needsClient && (
              <div className="pan-oauth-client">
                <input
                  type="text"
                  placeholder="Client ID / App ID"
                  value={clientId}
                  onChange={(e) => setClientId(e.target.value)}
                />
                {provider.webLogin.needsSecret && (
                  <input
                    type="password"
                    placeholder="Client Secret"
                    value={clientSecret}
                    onChange={(e) => setClientSecret(e.target.value)}
                  />
                )}
                {provider.webLogin.clientHelp && (
                  <p className="muted small" style={{ margin: "2px 0 0" }}>
                    {provider.webLogin.clientHelp}。
                    {t("本地回调地址固定为")}
                    <code> http://127.0.0.1:53682/callback</code>
                    {t("（被占用时会自动换端口）。")}
                  </p>
                )}
              </div>
            )}
            {webLogin && (
              <p className="pan-web-login-status" role="status">
                {webLogin.message || t("等待网页登录…")}
              </p>
            )}
          </div>
        )}

        {notice && (
          <p className="panhub-ok" role="status">
            <CheckCircle2 size={15} /> {notice}
          </p>
        )}
        {error && (
          <div className="pan-error" role="alert">
            {error}
          </div>
        )}

        {/* 网盘文件浏览 */}
        {driveData && (
          <div className="pan-drive-browser">
            <div className="row">
              <strong>{t("我的网盘文件：/{path}", { path: driveData.path || "" })}</strong>
              {driveData.path && (
                <button
                  className="link-btn"
                  onClick={() => {
                    const parts = driveData.path.split("/").slice(0, -1);
                    void loadDrive(parts.join("/"));
                  }}
                >
                  {t("返回上级")}
                </button>
              )}
              <button className="link-btn" onClick={() => setDriveData(null)}>
                {t("关闭浏览")}
              </button>
            </div>
            {driveErr && <p className="pan-error">{driveErr}</p>}
            <div className="panhub-table-wrap">
              <table className="panhub-table">
                <tbody>
                  {driveData.entries.map((e) => (
                    <tr key={e.path}>
                      <td style={{ width: 30 }}>
                        {!e.isDir && (
                          <input
                            type="checkbox"
                            checked={driveSel.has(e.path)}
                            onChange={() => {
                              setDriveSel((prev) => {
                                const n = new Set(prev);
                                if (n.has(e.path)) n.delete(e.path);
                                else n.add(e.path);
                                return n;
                              });
                            }}
                          />
                        )}
                      </td>
                      <td>
                        {e.isDir ? (
                          <button className="link-btn" onClick={() => loadDrive(e.path)}>
                            <Folder size={14} /> {e.name}
                          </button>
                        ) : (
                          e.name
                        )}
                      </td>
                      <td style={{ width: 90 }}>{e.isDir ? t("目录") : fmtSize(e.size)}</td>
                    </tr>
                  ))}
                  {!driveData.entries.length && (
                    <tr>
                      <td className="muted">{t("（空目录）")}</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <button className="primary small-btn" disabled={driveBusy} onClick={downloadDriveSelected}>
              {t("下载勾选文件到本地")}
            </button>
          </div>
        )}

        {/* 登录区：有网页登录的网盘默认只露网页登录，其他方式收进「高级」折叠 */}
        {!showManage && provider.id !== "mega" && (
          provider.webLogin ? (
            <details className="pan-advanced-login">
              <summary>{t("其他登录方式（扫码 / 手动粘贴，备用）")}</summary>
              {loginArea}
            </details>
          ) : (
            loginArea
          )
        )}
      </div>
    </Panel>
  );
}

/* --------------------------------------------------------------------------
 * Telegram 登录与频道下载弹窗（对接 pan-engine tg* 协议）
 * ------------------------------------------------------------------------ */
type TgUser = { id?: number; username?: string; firstName?: string; lastName?: string; phone?: string };
type TgLoginState = {
  stage?: string;
  qr?: string;
  qrImage?: string;
  qrSeq?: number;
  expiresIn?: number;
  codeVia?: string;
  codeLen?: number;
  hint?: string;
  error?: string;
  user?: TgUser;
};
type TgStatus = {
  hasApi?: boolean;
  builtinApi?: boolean;
  customApi?: boolean;
  apiId?: number;
  loggedIn?: boolean;
  user?: TgUser;
  login?: string;
};

function TelegramModal({ onClose }: { onClose: () => void }) {
  const t = useT();
  const [status, setStatus] = useState<TgStatus>({});
  const [statusLoaded, setStatusLoaded] = useState(false);
  const [password, setPassword] = useState("");
  const [stage, setStage] = useState("");
  const [proxy, setProxy] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [loginState, setLoginState] = useState<TgLoginState | null>(null);
  const [tgUrl, setTgUrl] = useState("");
  const [tgItems, setTgItems] = useState<Array<{ id: string | number; name?: string; title?: string; size?: number }>>([]);
  const [tgSession, setTgSession] = useState("");
  const timerRef = useRef<number | undefined>(undefined);
  const autoStarted = useRef(false);

  const refresh = useCallback(() => {
    api
      .panTg({ action: "status" })
      .then((r) => {
        setStatus((r.status as TgStatus) || {});
        if (r.proxy) setProxy((prev) => prev || String(r.proxy));
      })
      .catch((e) => setErr(errorText(e)))
      .finally(() => setStatusLoaded(true));
  }, []);

  useEffect(() => {
    refresh();
    return () => window.clearInterval(timerRef.current);
  }, [refresh]);

  const handleLoginState = useCallback(
    (st: TgLoginState, fromPoll = false) => {
      if (!fromPoll) setLoginState(st);
      else setLoginState((prev) => ({ ...prev, ...st }));
      if (st.stage) setStage(st.stage);
      if (st.stage === "error") {
        window.clearInterval(timerRef.current);
        setLoginState(null);
        setMsg("");
        setErr(st.error || t("Telegram 登录失败，请重试"));
      } else if (st.stage === "done") {
        window.clearInterval(timerRef.current);
        setErr("");
        setMsg(t("Telegram 登录成功！"));
        setLoginState(null);
        refresh();
      } else if (st.stage === "password") {
        setMsg(t("该账号开启了两步验证，请输入两步验证密码。"));
      } else if (st.stage === "qr" && !fromPoll) {
        setMsg("");
      }
    },
    [refresh, t],
  );

  const call = async (body: { action: string; [key: string]: unknown }) => {
    setBusy(true);
    setErr("");
    // 90 秒硬超时：引擎连不上 Telegram（常见于代理未覆盖）时不再无限转圈
    const ac = new AbortController();
    const timer = window.setTimeout(() => ac.abort(), 90000);
    try {
      const r = await api.panTg(body, ac.signal);
      return r;
    } catch (e) {
      const aborted = e instanceof DOMException && e.name === "AbortError";
      setErr(aborted
        ? t("获取二维码超时：连不上 Telegram 服务器。检查顶部「网络代理设置」后点「获取登录二维码」重试。")
        : errorText(e));
      return null;
    } finally {
      window.clearTimeout(timer);
      setBusy(false);
    }
  };

  const sendPassword = async () => {
    const r = await call({ action: "password", password });
    if (r) {
      setPassword("");
      const st = (r.state as TgLoginState) || {};
      handleLoginState(st);
      if (st.stage !== "done" && st.stage !== "error") setMsg(t("已提交两步验证密码，请稍候…"));
    }
  };

  const startQr = async () => {
    autoStarted.current = true;
    window.clearInterval(timerRef.current);
    setErr("");
    setMsg("");
    setLoginState(null);
    setStage("");
    const r = await call({ action: "login_qr" });
    if (r) {
      const st = (r.state as TgLoginState) || {};
      handleLoginState(st);
      if (st.stage === "error") return;
      timerRef.current = window.setInterval(() => {
        api
          .panTg({ action: "login_state" })
          .then((s) => {
            const cur = (s.state as TgLoginState) || {};
            handleLoginState(cur, true);
          })
          .catch((e) => setErr(errorText(e)));
      }, 2000);
    }
  };

  useEffect(() => {
    if (statusLoaded && !status.loggedIn && status.hasApi && !autoStarted.current) {
      autoStarted.current = true;
      void startQr();
    }
    // startQr 由组件内状态驱动，只在状态首次加载后触发一次自动出码
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusLoaded, status.loggedIn, status.hasApi]);

  const logged = Boolean(status.loggedIn);
  const hasApi = Boolean(status.hasApi);
  const user = status.user;
  const userLabel = user
    ? [user.firstName, user.lastName].filter(Boolean).join(" ") ||
      (user.username ? `@${user.username}` : "")
    : "";

  return (
    <Panel title={t("Telegram 登录与频道文件")} center wide onClose={onClose}>
      <div className="pan-modal-body">
        <details className="download-advanced">
          <summary>{t("网络代理设置（已自动探测本机代理，一般无需填写）")}</summary>
          <div className="row">
            <input placeholder={t("例如 http://127.0.0.1:7897")} value={proxy} onChange={(e) => setProxy(e.target.value)} />
            <button
              className="small-btn"
              disabled={busy}
              onClick={() => call({ action: "config", proxy }).then((r) => setMsg(r
                ? t("代理已生效：{proxy}", { proxy: r.proxy ? String(r.proxy) : t("直连") })
                : t("代理配置已提交")))}
            >
              {t("保存代理")}
            </button>
          </div>
        </details>

        {msg && <p className="panhub-ok">{msg}</p>}
        {err && <p className="pan-error">{err}</p>}

        {!logged && (
          <div className="pan-login-area">
            <div className="pan-form-col">
              {loginState?.qrImage ? (
                <>
                  <img src={loginState.qrImage} alt={t("Telegram 登录二维码")} width={220} height={220} />
                  <p className="muted small">
                    {t("用已经登录 Telegram 的手机或电脑客户端扫码确认登录。")}
                    {loginState.expiresIn
                      ? t("二维码约 {seconds} 秒后自动刷新。", { seconds: loginState.expiresIn })
                      : t("过期后会自动刷新。")}
                  </p>
                  <div className="row">
                    <button className="small-btn" disabled={busy} onClick={startQr}>{t("重新获取二维码")}</button>
                  </div>
                </>
              ) : statusLoaded && !hasApi ? (
                <p className="muted small">{t("当前网盘引擎未内置 Telegram 登录能力，更新引擎后再试。")}</p>
              ) : (
                <button className="primary" disabled={busy} onClick={startQr}>
                  {busy ? t("正在获取登录二维码…") : t("获取登录二维码")}
                </button>
              )}
              {stage === "password" && (
                <div className="row">
                  <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder={t("两步验证密码")} />
                  <button className="primary small-btn" disabled={busy || !password} onClick={sendPassword}>{t("提交密码")}</button>
                </div>
              )}
            </div>
          </div>
        )}
        {logged && (
          <p className="muted small">
            {t("已登录 Telegram{suffix}", { suffix: userLabel ? t("：{name}", { name: userLabel }) : "" })}
            <button
              className="small-btn"
              style={{ marginLeft: 8 }}
              disabled={busy}
              onClick={async () => {
                await call({ action: "logout" });
                autoStarted.current = true;
                setLoginState(null);
                setStage("");
                setMsg("");
                refresh();
              }}
            >
              {t("退出登录")}
            </button>
          </p>
        )}

        <div className="panhub-share-box" style={{ marginTop: 12 }}>
          <h4>{t("t.me 频道/群组文件解析下载")}</h4>
          <div className="row">
            <input placeholder={t("https://t.me/频道名/消息号")} value={tgUrl} onChange={(e) => setTgUrl(e.target.value)} />
            <button
              className="primary small-btn"
              disabled={busy || !tgUrl.trim()}
              onClick={async () => {
                const r = await call({ action: "open", url: tgUrl.trim() });
                if (r) {
                  const scan = (r.scan as { items?: typeof tgItems }) || {};
                  setTgItems(scan.items || []);
                  setTgSession(String((r.opened as { sessionId?: string })?.sessionId || ""));
                }
              }}
            >
              {t("解析文件")}
            </button>
          </div>
          {!!tgItems.length && (
            <div style={{ marginTop: 8 }}>
              {tgItems.slice(0, 50).map((it) => (
                <label key={String(it.id)} style={{ display: "flex", gap: 8, padding: "3px 0" }}>
                  <input
                    type="checkbox"
                    onChange={(e) => {
                      setTgItems((prev) =>
                        prev.map((x) => (x.id === it.id ? ({ ...x, _sel: e.target.checked } as typeof x & { _sel?: boolean }) : x)),
                      );
                    }}
                  />
                  <span>{it.name || it.title || t("文件 {id}", { id: it.id })}（{fmtSize(it.size)}）</span>
                </label>
              ))}
              <button
                className="primary small-btn"
                style={{ marginTop: 8 }}
                disabled={busy}
                onClick={async () => {
                  const ids = tgItems.filter((x) => (x as { _sel?: boolean })._sel).map((x) => String(x.id));
                  if (!ids.length) return;
                  const r = await call({ action: "download", ids, sessionId: tgSession });
                  if (r) setMsg(String(r.detail || t("已提交 Telegram 下载任务")));
                }}
              >
                {t("下载勾选文件")}
              </button>
            </div>
          )}
        </div>
      </div>
    </Panel>
  );
}
