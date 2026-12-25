import { useCallback, useEffect, useRef, useState } from "react";
import { ExternalLink, Folder, RefreshCw, FileDown, Save, CheckCircle2 } from "lucide-react";
import { api, errorText, SidecarError, type Job } from "../api";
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

function statusShort(a?: PanAccountView): string {
  if (!a) return "加载中";
  if (a.provider === "mega") return "免登录";
  if (a.expired) return "已失效";
  if (a.loggedIn) return a.nickname ? `已登录·${a.nickname}` : "已登录";
  return "未登录";
}

function dotClass(a?: PanAccountView): string {
  if (!a) return "dot-muted";
  if (a.provider === "mega") return "dot-free";
  if (a.expired) return "dot-warn";
  if (a.loggedIn) return "dot-ok";
  return "dot-muted";
}

const ENGINE_TASK_STATUS: Record<string, string> = {
  queued: "排队中",
  downloading: "下载中",
  paused: "已暂停",
  done: "已完成",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  merging: "合并中",
  verifying: "校验中",
};

interface PanHubProps {
  onJob?: (job: Job) => void;
  initialText?: string;
  status?: SidecarStatus | null;
  refreshKey?: number;
}

export function PanHub({ onJob, initialText, refreshKey }: PanHubProps) {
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
  const [targetDir, setTargetDir] = useState("/GG-Agent转存");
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
            setLoadNote(`账号状态加载失败：${errorText(e)}`);
          }
        });
    };
    loadAccounts();
    return () => {
      alive = false;
      window.clearTimeout(retryTimer);
    };
  }, [refreshKey]);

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
        setShareError("直下模式请勾选文件（文件夹请进入后勾选文件，或点击「转存到我的网盘」）。");
        return;
      }
      const r = await api.panShareDownload(shareRes.sessionKey, toSend);
      if (r.job) onJob?.(r.job);
      setActionMsg(
        r.detail ||
          (r.job
            ? `已创建本地下载任务「${r.job.label || r.job.kind || "下载"}」，进度见下方任务列表（文件落在 downloads 目录）。`
            : "已开始下载。"),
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
      const r = await api.panShareSave(shareRes.sessionKey, selectedEntries, targetDir.trim() || "/GG-Agent转存");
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
        <h2>网盘与 Telegram</h2>
        <span className="muted small">
          已登录 {activeAccountsCount} 个网盘 · 点图标登录/管理/浏览文件
        </span>
        <button className="small-btn" onClick={() => refreshAccounts(true)} title="向网盘重新校验登录状态">
          <RefreshCw size={14} /> 刷新校验状态
        </button>
      </div>
      <p className="muted small">
        绿色点＝已登录可用，红色点＝登录失效需重登。支持登录、登录态校验、分享解析下载与转存到自己网盘。
      </p>
      {loadNote && <p className="pan-error">{loadNote}</p>}

      <div className="pan-row">
        {providers.map((p) => {
          const acc = accounts[p.id];
          const titleText = p.note || `${p.name}：${statusShort(acc)}`;
          return (
            <button
              key={p.id}
              className={`pan-btn panhub-item ${modalId === p.id ? "active" : ""}`}
              title={titleText}
              aria-label={`${p.name} ${statusShort(acc)}`}
              onClick={() => setModalId(p.id)}
            >
              <span className="pan-icon-wrap">
                <img src={PAN_ICONS[p.id]} alt={p.name} />
                <i className={`pan-status-dot ${dotClass(acc)}`} />
              </span>
              <span>{p.name}</span>
              <small className="pan-substatus">{statusShort(acc).slice(0, 10)}</small>
            </button>
          );
        })}
      </div>

      {/* 分享解析、下载源、转存 */}
      <div className="panhub-share-box">
        <h3>解析分享 · 下载源 · 转存到我的网盘</h3>
        <p className="muted small">
          支持百度、夸克、123云盘、PikPak、Mega、阿里云盘、UC网盘、115、OneDrive、Google Drive、Dropbox 等分享链接。
          贴整段分享文案也行（提取码会自动识别，也可在下方手动补填）。
        </p>
        <textarea
          rows={2}
          placeholder="粘贴网盘分享链接或整段分享文案（例如 https://pan.quark.cn/s/xxx 提取码: 1234）"
          value={shareText}
          onChange={(e) => setShareText(e.target.value)}
        />
        <div className="row panhub-share-actions">
          <input
            className="pwd-input"
            placeholder="提取码（链接没带或需要时填）"
            value={sharePwd}
            onChange={(e) => setSharePwd(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void openShare();
            }}
          />
          <button className="primary" disabled={shareBusy || !shareText.trim()} onClick={() => openShare()}>
            {shareBusy ? "解析中…" : "解析分享"}
          </button>
          <input
            className="target-dir-input"
            placeholder="转存目标目录（网盘内路径）"
            title="转存后文件保存在你网盘里的哪个目录"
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
                <ExternalLink size={13} /> 在浏览器打开分享链接
              </button>
            )}
          </div>
        )}

        {shareRes?.needPassword && (
          <div className="panhub-hint warn">
            {shareRes.wrongPassword ? "提取码不对，请核对后重新输入上面的提取码再点「解析分享」。" : "该分享需要提取码，请在上方填入提取码后点「解析分享」。"}
          </div>
        )}

        {shareRes?.needLogin && (
          <div className="panhub-hint warn">
            {shareRes.downloadNote}
            <div style={{ marginTop: 8 }}>
              <button className="primary small-btn" onClick={() => setModalId(shareRes.provider)}>
                立即登录 {shareRes.providerName}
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
                {viewEntries.length} 项 · {shareRes.route === "engine" ? "网盘引擎直连" : "网盘通道"}
              </span>
            </div>

            <div className="panhub-breadcrumb row">
              <button className="link-btn" onClick={() => backToLayer(-1)}>
                分享根目录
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
                    <th>文件名</th>
                    <th style={{ width: 100 }}>大小</th>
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
                          <button className="link-btn file-link" onClick={() => enterDir(e)} title="点击进入文件夹">
                            <Folder size={15} /> {e.name}
                          </button>
                        ) : (
                          <span>{e.name}</span>
                        )}
                      </td>
                      <td>{e.isDir ? "目录" : fmtSize(e.size)}</td>
                    </tr>
                  ))}
                  {!viewEntries.length && (
                    <tr>
                      <td colSpan={3} className="muted">
                        这个目录是空的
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
                title={shareRes.canDownload ? "下载勾选的文件" : shareRes.downloadNote || "当前通道不支持直接下载"}
              >
                <FileDown size={15} /> 下载选中到本地
              </button>
              {!shareRes.canDownload && !shareRes.canTransfer && shareRes.downloadNote && (
                <button className="primary" onClick={() => setModalId(shareRes.provider)}>
                  立即登录 {shareRes.providerName}
                </button>
              )}
              {shareRes.canTransfer && (
                <button className="primary" disabled={actionBusy || !selectedEntries.length} onClick={doSave}>
                  <Save size={15} /> 转存到我的{shareRes.providerName}
                </button>
              )}
              <span className="muted small">
                已选 {selectedEntries.length} 项 · 转存目录：{targetDir || "/GG-Agent转存"}
              </span>
            </div>
            {shareRes.transferNote && <p className="muted small">说明：{shareRes.transferNote}</p>}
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
                    {saveResult.saved.length > 20 && <li>…共 {saveResult.saved.length} 项</li>}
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
          <summary>网盘引擎下载队列（{engineTasks.filter((t) => t.status === "downloading" || t.status === "queued").length} 个进行中）</summary>
          <table className="panhub-table">
            <thead>
              <tr>
                <th>任务</th>
                <th>来源</th>
                <th>进度</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {engineTasks.slice(0, 30).map((t) => {
                const pct = t.size && t.size > 0 ? Math.min(100, Math.round(((t.downloaded || 0) / t.size) * 100)) : 0;
                return (
                  <tr key={t.id}>
                    <td>{t.name || t.id}</td>
                    <td>{t.provider || "—"}</td>
                    <td>
                      {t.size ? `${pct}%（${fmtSize(t.downloaded)} / ${fmtSize(t.size)}）` : "—"}
                    </td>
                    <td>
                      {ENGINE_TASK_STATUS[t.status || ""] || t.status}
                      {t.error && <span className="pan-err-inline">（{t.error}）</span>}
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

  // 网盘内文件浏览状态
  const [driveData, setDriveData] = useState<PanDriveListResult | null>(null);
  const [driveSel, setDriveSel] = useState<Set<string>>(new Set());
  const [driveBusy, setDriveBusy] = useState(false);
  const [driveErr, setDriveErr] = useState("");

  const timerRef = useRef<number | undefined>(undefined);
  useEffect(() => {
    return () => {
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
    try {
      const r = await api.panWebLoginStart(provider.id, clientId.trim(), clientSecret.trim());
      webSessionRef.current = r.session;
      setWebLogin({
        session: r.session,
        state: "waiting",
        message: r.redirectUri
          ? `已打开官方授权页，回调地址：${r.redirectUri}，授权完成后会自动回传…`
          : "已打开浏览器，请在弹出的网页中登录…",
      });
      webTimerRef.current = window.setInterval(() => {
        api
          .panWebLoginPoll(r.session)
          .then((st) => {
            if (st.state === "confirmed") {
              stopWebTimer();
              webSessionRef.current = "";
              const acc = (st.account || {}) as { nickname?: string };
              setWebLogin(null);
              setNotice(`网页登录成功！已自动回传并校验登录态${acc.nickname ? `（${acc.nickname}）` : ""}`);
              onLoginSuccess();
            } else if (st.state === "failed" || st.state === "expired" || st.state === "cancelled") {
              stopWebTimer();
              webSessionRef.current = "";
              setWebLogin(null);
              if (st.state !== "cancelled") setError(st.message || "网页登录未完成，请重试");
            } else {
              setWebLogin({ session: r.session, state: st.state, message: st.message });
            }
          })
          .catch((e) => {
            stopWebTimer();
            webSessionRef.current = "";
            setWebLogin(null);
            setError(errorText(e));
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
      timerRef.current = window.setInterval(() => {
        api
          .panQrPoll(provider.id, r.id)
          .then((s) => {
            if (s.state === "scanned") setQrState("scanned");
            else if (s.state === "confirmed") {
              stopTimer();
              setQrState("confirmed");
              const accObj = (s.account || {}) as { nickname?: string };
              setNotice(`登录成功！${accObj.nickname ? `账号：${accObj.nickname}` : "新登录态已保存并生效"}`);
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
      setNotice(`登录成功并已验证！${accObj.nickname ? `账号：${accObj.nickname}` : ""}`);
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
      setNotice(r.account ? `登录成功并验证通过！${String(accObj.nickname || "")}` : "登录成功");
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
      setNotice("已退出登录并清除本地保存的凭证。");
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
        setDriveErr("请先勾选要下载的文件（进入文件夹勾选文件，不直接下整个文件夹）。");
        return;
      }
      const r = await api.panDriveDownload(provider.id, entries);
      if (r.job) onJob(r.job);
      setNotice("已加入下载任务，进度看下方「任务」列表。");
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
                  {busy ? "正在获取二维码…" : `获取${provider.name}登录二维码`}
                </button>
              )}
              {qr && (
                <>
                  {qr.image && <img src={qr.image} alt="扫码登录二维码" width={220} height={220} />}
                  {qr.link && (
                    <button className="primary" onClick={() => api.panOpenExternal(qr.link!).catch((e) => setError(errorText(e)))}>
                      <ExternalLink size={15} /> 在浏览器打开授权页（点我跳转）
                    </button>
                  )}
                  {qr.link2 && qr.link2 !== qr.link && (
                    <p className="muted small">
                      备用短码/链接：
                      <button className="link-btn" onClick={() => api.panOpenExternal(qr.link2!).catch((e) => setError(errorText(e)))}>
                        在浏览器打开
                      </button>
                    </p>
                  )}
                  <p>
                    {qrState === "waiting" && "正在等待扫码…"}
                    {qrState === "oauth" && "已打开本机授权监听，请在浏览器或手机扫码完成授权，页面会自动更新…"}
                    {qrState === "scanned" && "已扫码，请在手机上点「确认登录」。"}
                    {qrState === "confirmed" && "已登录成功！"}
                    {qrState === "expired" && "二维码已过期，请重新出码。"}
                    {qrState === "rejected" && "登录被拒绝，请重新出码。"}
                  </p>
                  {qr.hint && !qr.link && <p className="muted small">{qr.hint}</p>}
                  {(qrState === "expired" || qrState === "rejected") && (
                    <button className="primary" disabled={busy} onClick={startQr}>
                      重新获取二维码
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
                {busy ? "正在校验…" : "验证并登录"}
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
                    <ExternalLink size={14} /> {mode.oauth_label || "打开官方授权工具"}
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
                {busy ? "正在登录并校验网盘…" : "登录并校验"}
              </button>
            </div>
          )}
        </div>
  );

  return (
    <Panel title={`${provider.name} · 登录与账号管理`} center wide onClose={onClose}>
      <div className="pan-modal-body">
        {/* 状态卡 */}
        <div className={`pan-account-card ${isLogged ? "is-on" : account?.expired ? "is-exp" : ""}`}>
          <div>
            <strong>
              {provider.id === "mega"
                ? "免登录渠道"
                : isLogged
                  ? `已登录${account?.nickname ? `：${account.nickname}` : ""}${account?.vip ? `（${account.vip}）` : ""}`
                  : account?.expired
                    ? "登录已失效，请重新登录"
                    : "当前未登录"}
            </strong>
            {account?.note && <p className="muted small" style={{ margin: "4px 0 0" }}>{account.note}</p>}
          </div>
          {provider.id !== "mega" && isLogged && (
            <div className="row">
              {provider.channel === "openlist" && (
                <button className="small-btn" disabled={busy} onClick={() => loadDrive("")}>
                  浏览我的网盘文件
                </button>
              )}
              <button className="small-btn" disabled={busy} onClick={() => setForceForm((v) => !v)}>
                {forceForm ? "取消切换" : "换号 / 重登"}
              </button>
              <button className="small-btn danger" disabled={busy} onClick={doLogout}>
                退出登录
              </button>
            </div>
          )}
        </div>

        {provider.id === "mega" && (
          <div className="panhub-hint ok">
            Mega 公开分享链接免登录直接下载：把 <code>https://mega.nz/...</code> 链接粘贴到「解析分享」或上方「贴链接，点下载」即可，无需账号。
          </div>
        )}

        {provider.webLogin && (
          <div className="pan-web-login">
            <div className="pan-web-login-row">
              <div style={{ minWidth: 0 }}>
                <strong>网页登录（自动回传）</strong>
                <p className="muted small" style={{ margin: "4px 0 0" }}>
                  {provider.webLogin.hint}。
                  {provider.webLogin.needsClient
                    ? "会在默认浏览器打开官方授权页，授权完成后自动本地回调并回传凭证。"
                    : "会弹出独立浏览器窗口，登录成功后自动回传凭证并关闭。"}
                </p>
              </div>
              {webLogin ? (
                <button className="small-btn" onClick={() => void cancelWebLogin()}>
                  取消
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
                    {provider.webLogin.clientHelp}。本地回调地址固定为
                    <code> http://127.0.0.1:53682/callback</code>（被占用时会自动换端口）。
                  </p>
                )}
              </div>
            )}
            {webLogin && (
              <p className="pan-web-login-status" role="status">
                {webLogin.message || "等待网页登录…"}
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
              <strong>我的网盘文件：/{driveData.path || ""}</strong>
              {driveData.path && (
                <button
                  className="link-btn"
                  onClick={() => {
                    const parts = driveData.path.split("/").slice(0, -1);
                    void loadDrive(parts.join("/"));
                  }}
                >
                  返回上级
                </button>
              )}
              <button className="link-btn" onClick={() => setDriveData(null)}>
                关闭浏览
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
                      <td style={{ width: 90 }}>{e.isDir ? "目录" : fmtSize(e.size)}</td>
                    </tr>
                  ))}
                  {!driveData.entries.length && (
                    <tr>
                      <td className="muted">（空目录）</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <button className="primary small-btn" disabled={driveBusy} onClick={downloadDriveSelected}>
              下载勾选文件到本地
            </button>
          </div>
        )}

        {/* 登录区：有网页登录的网盘默认只露网页登录，其他方式收进「高级」折叠 */}
        {!showManage && provider.id !== "mega" && (
          provider.webLogin ? (
            <details className="pan-advanced-login">
              <summary>其他登录方式（扫码 / 手动粘贴，备用）</summary>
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
  const [status, setStatus] = useState<TgStatus>({});
  const [tab, setTab] = useState<"phone" | "qr">("phone");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [stage, setStage] = useState("");
  const [proxy, setProxy] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [loginState, setLoginState] = useState<TgLoginState | null>(null);
  const [apiId, setApiId] = useState("");
  const [apiHash, setApiHash] = useState("");
  const [apiBusy, setApiBusy] = useState(false);
  const [tgUrl, setTgUrl] = useState("");
  const [tgItems, setTgItems] = useState<Array<{ id: string | number; name?: string; title?: string; size?: number }>>([]);
  const [tgSession, setTgSession] = useState("");
  const timerRef = useRef<number | undefined>(undefined);

  const refresh = useCallback(() => {
    api
      .panTg({ action: "status" })
      .then((r) => setStatus((r.status as TgStatus) || {}))
      .catch((e) => setErr(errorText(e)));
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
        setMsg("");
        setErr(st.error || "Telegram 登录失败，请重试");
      } else if (st.stage === "done") {
        window.clearInterval(timerRef.current);
        setErr("");
        setMsg("Telegram 登录成功！");
        setLoginState(null);
        refresh();
      } else if (st.stage === "password") {
        setMsg("该账号开启了两步验证，请输入两步验证密码。");
      } else if (st.stage === "qr" && !fromPoll) {
        setMsg("请用手机 Telegram 扫描下方二维码；二维码过期后会自动刷新。");
      } else if (st.stage === "code" && !fromPoll) {
        setMsg("验证码已发送（通常发到已登录的 Telegram App 里），填入后点「提交验证码」。");
      }
    },
    [refresh],
  );

  const saveApi = async () => {
    const idNum = Number(apiId.trim());
    if (!Number.isInteger(idNum) || idNum <= 0) {
      setErr("api_id 应该是纯数字（在 my.telegram.org → API development tools 申请）");
      return;
    }
    const hash = apiHash.trim();
    if (!/^[0-9a-fA-F]{32}$/.test(hash)) {
      setErr("api_hash 应该是 32 位字母数字（在 my.telegram.org 复制完整）");
      return;
    }
    setApiBusy(true);
    setErr("");
    try {
      const r = await api.panTg({ action: "set_api", apiId: idNum, apiHash: hash });
      setStatus((r.status as TgStatus) || {});
      setApiHash("");
      setMsg("Telegram API 凭据已保存，可以开始登录了。");
      refresh();
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setApiBusy(false);
    }
  };

  const call = async (body: { action: string; [key: string]: unknown }) => {
    setBusy(true);
    setErr("");
    try {
      const r = await api.panTg(body);
      return r;
    } catch (e) {
      setErr(errorText(e));
      return null;
    } finally {
      setBusy(false);
    }
  };

  const sendCode = async () => {
    const r = await call({ action: "send_code", phone });
    if (r) {
      const st = (r.state as TgLoginState) || {};
      handleLoginState(st);
    }
  };

  const signIn = async () => {
    const r = await call({ action: "sign_in", code: code.trim() });
    if (r) {
      const st = (r.state as TgLoginState) || {};
      handleLoginState(st);
    }
  };

  const sendPassword = async () => {
    const r = await call({ action: "password", password });
    if (r) {
      setPassword("");
      const st = (r.state as TgLoginState) || {};
      handleLoginState(st);
      if (st.stage !== "done" && st.stage !== "error") setMsg("已提交两步验证密码，请稍候…");
    }
  };

  const startQr = async () => {
    window.clearInterval(timerRef.current);
    setErr("");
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

  const logged = Boolean(status.loggedIn);
  const hasApi = Boolean(status.hasApi);
  const user = status.user;
  const userLabel = user
    ? [user.firstName, user.lastName].filter(Boolean).join(" ") ||
      (user.username ? `@${user.username}` : "")
    : "";

  return (
    <Panel title="Telegram 登录与频道文件" center wide onClose={onClose}>
      <div className="pan-modal-body">
        <div className="pan-account-card">
          <div>
            <strong>
              {logged
                ? `已登录 Telegram 账号${userLabel ? `：${userLabel}` : ""}`
                : "未登录（公开频道可免登录直下）"}
            </strong>
            <p className="muted small">
              API 配置：
              {hasApi
                ? status.customApi
                  ? `已配置自定义凭据（api_id ${status.apiId ?? ""}）`
                  : "已就绪（内置）"
                : "未配置"}
              {" "}· 阶段：{stage || status.login || "—"}
            </p>
          </div>
          <div className="row">
            <button className="small-btn" onClick={refresh}>刷新状态</button>
            {logged && (
              <button
                className="small-btn danger"
                onClick={async () => {
                  await call({ action: "logout" });
                  refresh();
                }}
              >
                退出登录
              </button>
            )}
          </div>
        </div>

        <details className="download-advanced">
          <summary>网络代理设置（连接不上 Telegram 时配置）</summary>
          <div className="row">
            <input placeholder="例如 http://127.0.0.1:7890 或 socks5://127.0.0.1:1080" value={proxy} onChange={(e) => setProxy(e.target.value)} />
            <button className="small-btn" disabled={busy} onClick={() => call({ action: "config", proxy }).then(() => setMsg("代理配置已提交"))}>
              保存代理
            </button>
          </div>
        </details>

        {msg && <p className="panhub-ok">{msg}</p>}
        {err && <p className="pan-error">{err}</p>}

        {!hasApi && (
          <div className="pan-web-login" style={{ marginTop: 10 }}>
            <div className="pan-web-login-row">
              <div style={{ minWidth: 0 }}>
                <strong>填写 Telegram API 凭据</strong>
                <p className="muted small" style={{ margin: "4px 0 0" }}>
                  Telegram 客户端登录需要你自己的 api_id / api_hash（到 my.telegram.org → API development tools 免费申请）。
                  凭据只保存在本机 pan-engine 里，不会回显、不进日志。
                </p>
              </div>
            </div>
            <div className="row" style={{ gap: 8, flexWrap: "wrap", marginTop: 8 }}>
              <input
                placeholder="api_id（纯数字）"
                value={apiId}
                onChange={(e) => setApiId(e.target.value)}
                style={{ maxWidth: 160 }}
              />
              <input
                placeholder="api_hash（32 位字母数字）"
                value={apiHash}
                onChange={(e) => setApiHash(e.target.value)}
                style={{ maxWidth: 300 }}
              />
              <button
                className="primary small-btn"
                disabled={apiBusy || !apiId.trim() || !apiHash.trim()}
                onClick={() => void saveApi()}
              >
                {apiBusy ? "保存中…" : "保存 API 凭据"}
              </button>
            </div>
          </div>
        )}

        {!logged && (
          <div className="pan-login-area">
            <div className="row pan-mode-tabs">
              <button className={`small-btn ${tab === "phone" ? "active" : ""}`} onClick={() => setTab("phone")}>手机号验证码登录</button>
              <button className={`small-btn ${tab === "qr" ? "active" : ""}`} onClick={() => setTab("qr")}>扫码授权登录</button>
            </div>
            {tab === "phone" ? (
              <div className="pan-form-col">
                <label>手机号（含国家区号，如 +8613800138000）</label>
                <div className="row">
                  <input value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+8613800138000" />
                  <button className="primary small-btn" disabled={busy || !hasApi || !phone.trim()} onClick={sendCode}>
                    发送验证码
                  </button>
                </div>
                {!hasApi && <p className="muted small">先在上方保存 API 凭据，再发送验证码。</p>}
                {(stage === "code" || code) && (
                  <div className="row">
                    <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="输入收到的验证码" />
                    <button className="primary small-btn" disabled={busy || !code.trim()} onClick={signIn}>提交验证码</button>
                  </div>
                )}
                {(stage === "password" || password) && (
                  <div className="row">
                    <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="两步验证密码" />
                    <button className="primary small-btn" disabled={busy || !password} onClick={sendPassword}>提交密码</button>
                  </div>
                )}
              </div>
            ) : (
              <div className="pan-form-col">
                {loginState?.qrImage ? (
                  <>
                    <img src={loginState.qrImage} alt="Telegram 登录二维码" width={220} height={220} />
                    <p className="muted small">
                      {stage === "done"
                        ? "已登录成功！"
                        : `用手机 Telegram 扫码并在手机上确认登录。${
                            loginState.expiresIn ? `二维码约 ${loginState.expiresIn} 秒后自动刷新。` : "过期后会自动刷新。"
                          }`}
                    </p>
                    <div className="row">
                      <button className="small-btn" disabled={busy} onClick={startQr}>重新获取二维码</button>
                    </div>
                  </>
                ) : (
                  <button className="primary" disabled={busy || !hasApi} onClick={startQr}>
                    {busy ? "正在连接 Telegram 获取二维码…" : "开始扫码授权登录"}
                  </button>
                )}
                {!hasApi && <p className="muted small">先在上方保存 API 凭据，再获取登录二维码。</p>}
                {stage === "password" && (
                  <div className="row">
                    <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="两步验证密码" />
                    <button className="primary small-btn" disabled={busy || !password} onClick={sendPassword}>提交密码</button>
                  </div>
                )}
                <p className="muted small">扫码登录状态：{stage || "未开始"}</p>
              </div>
            )}
          </div>
        )}

        <div className="panhub-share-box" style={{ marginTop: 12 }}>
          <h4>t.me 频道/群组文件解析下载</h4>
          <div className="row">
            <input placeholder="https://t.me/频道名/消息号" value={tgUrl} onChange={(e) => setTgUrl(e.target.value)} />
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
              解析文件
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
                  <span>{it.name || it.title || `文件 ${it.id}`}（{fmtSize(it.size)}）</span>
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
                  if (r) setMsg(String(r.detail || "已提交 Telegram 下载任务"));
                }}
              >
                下载勾选文件
              </button>
            </div>
          )}
        </div>
      </div>
    </Panel>
  );
}
