import { useState } from "react";
import { api } from "../api";
import { useT } from "../i18n";
import type { ExtractJob, PasswordShare, PwdLibraryStatus } from "../types/api";
import { pwdLibraryErrorText, setPwdLibrary, usePwdLibrary } from "./pwdLibrary";

// 社区密码库在界面上的三块：解压结果卡片、缺密码的首次提示、密码库里的设置。
// 每块都是「钩子管状态和按钮要做的事，组件只管画」：单测没有 DOM，直接调钩子返回的处理函数。

type Busy = "" | "share" | "remember";

export type PasswordShareState = {
  share: PasswordShare | null;
  busy: Busy;
  /** 点过「存进本机密码库」：按钮收起，只留说明。 */
  remembered: boolean;
  /** 社区密码库的开关。关着就不给「分享密码」按钮：开关关着的时候不该有东西往网上发。 */
  libraryOn: boolean;
  notice: string;
  error: string;
};

/** 结果卡片：回执从任务结果起步，之后靠自己记——任务列表里的那个对象不会自己变。
 *  存进本机密码库后调 onRemembered：侧车会广播 passwords 事件，这里显式重拉一遍是保险。 */
export function usePasswordShare(job: ExtractJob, onRemembered?: () => void) {
  const t = useT();
  const prefs = usePwdLibrary();
  const [share, setShare] = useState<PasswordShare | null>(() => job.result?.password_share ?? null);
  const [busy, setBusy] = useState<Busy>("");
  const [remembered, setRemembered] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  async function act(which: Exclude<Busy, "">, run: () => Promise<void>) {
    setBusy(which);
    setError("");
    // 分享不动「已存进本机」那句：两件事都做成时两句都留着
    if (which === "remember") setNotice("");
    try {
      await run();
    } catch (e) {
      setError(pwdLibraryErrorText(e, t));
    } finally {
      setBusy("");
    }
  }
  const markShared = () => setShare((prev) => (prev ? { ...prev, shared: true, auto: false } : prev));
  const shareNow = () => act("share", async () => {
    await api.shareJobPassword(job.id);
    markShared();
  });
  const rememberNow = () => act("remember", async () => {
    const { entry_id, site_pattern } = await api.rememberJobPassword(job.id);
    setRemembered(true);
    setNotice(t("密码已存进本机密码库（#{id}），站点模式是 {pattern}；以后同名的包会先试它。", {
      id: entry_id, pattern: site_pattern,
    }));
    onRemembered?.();
  });
  return {
    share, busy, remembered, libraryOn: prefs.enabled, notice, error, shareNow, rememberNow,
    // 「打开并分享」：先打开开关（自动分享那次没跑），再把这个任务的密码分享出去
    openAndShare: () => act("share", async () => {
      setPwdLibrary({ enabled: true, prompted: true });
      await api.shareJobPassword(job.id);
      markShared();
    }),
    notNow: () => setPwdLibrary({ prompted: true }),
  };
}

export function PasswordShareView({ state, ask, handlers }: {
  state: PasswordShareState;
  /** 还没问过用户要不要分享：卡片先问一句（「打开并分享」/「暂不」），问过就只剩两个按钮。 */
  ask: boolean;
  handlers: { share: () => void; remember: () => void; openAndShare: () => void; notNow: () => void };
}) {
  const t = useT();
  const { share, busy, remembered, libraryOn, notice, error } = state;
  // 没回执（解压时没用密码）、或者侧车那份短期凭据已经不在：不画
  if (!share) return null;
  if (share.shared) {
    return (
      <>
        {notice && <p className="ok">{notice}</p>}
        <p className="ok">{share.auto ? t("密码已自动分享到社区密码库。") : t("密码已分享到社区密码库。")}</p>
      </>
    );
  }
  if (!share.offer) return null;
  if (ask) {
    return (
      <div className="plan">
        <strong>{t("要把这个包的密码分享给其他玩家吗？")}</strong>
        <p className="muted">
          {t("打开后，资源站写在分享文案、压缩包注释里的公开密码会在解压成功后自动分享；自己手输的密码要另外打开「我手输的密码也自动分享」才会分享。")}
        </p>
        <div className="task-actions">
          <button className="primary" disabled={busy !== ""} onClick={handlers.openAndShare}>
            {busy === "share" ? t("分享中…") : t("打开并分享")}
          </button>
          <button disabled={busy !== ""} onClick={handlers.notNow}>{t("暂不")}</button>
        </div>
        {error && <p role="alert">{error}</p>}
      </div>
    );
  }
  // 库关着：「分享密码」不画，只留存本机；存过库之后一个按钮都不剩，整块操作区也不画
  const showShare = libraryOn;
  const showRemember = !remembered;
  return (
    <div className="plan">
      {notice
        ? <p className="ok">{notice}</p>
        : (
          <p className="muted">
            {showShare
              ? t("这次解压用的密码可以分享到社区密码库，或存进本机密码库。")
              : t("社区密码库没打开，这个密码不会发出去；可以先存进本机密码库。")}
          </p>
        )}
      {showShare && share.reason === "typed_off" && (
        <p className="muted">{t("这是你手输的密码，没有自动分享；要自动分享手输的密码，得在密码库里打开「我手输的密码也自动分享」。")}</p>
      )}
      {showShare && share.reason === "no_endpoint" && (
        <p className="muted">{t("社区密码库还没有配置端点，分享不了；配置好以后再试。")}</p>
      )}
      {(showShare || showRemember) && (
        <div className="task-actions">
          {showShare && (
            <button disabled={busy !== ""} onClick={handlers.share}>
              {busy === "share" ? t("分享中…") : t("分享密码")}
            </button>
          )}
          {showRemember && (
            <button disabled={busy !== ""} onClick={handlers.remember}>
              {busy === "remember" ? t("保存中…") : t("存进本机密码库")}
            </button>
          )}
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function PasswordShareCard({ job, ask, onRemembered }: {
  job: ExtractJob; ask: boolean; onRemembered?: () => void;
}) {
  const { shareNow, rememberNow, openAndShare, notNow, ...state } = usePasswordShare(job, onRemembered);
  return <PasswordShareView state={state} ask={ask} handlers={{ share: shareNow, remember: rememberNow, openAndShare, notNow }} />;
}

/** 缺密码那张卡的两个按钮：「打开」打开社区密码库并算问过，「暂不」只算问过。 */
export function pwdLibraryPromptActions() {
  return {
    open: () => setPwdLibrary({ enabled: true, prompted: true }),
    notNow: () => setPwdLibrary({ prompted: true }),
  };
}

/** 缺密码时的首次提示：请人打开社区密码库。只问一次。 */
export function PwdLibraryPromptCard() {
  const t = useT();
  const { open, notNow } = pwdLibraryPromptActions();
  return (
    <div className="plan">
      <strong>{t("这个包需要密码，本机没有找到。")}</strong>
      <p className="muted">{t("打开社区密码库后，解压时会先试其他玩家分享的密码。打开后重新点「开始解压」，或者点下面任务的「重试」。")}</p>
      <div className="task-actions">
        <button className="primary" onClick={open}>{t("打开")}</button>
        <button onClick={notNow}>{t("暂不")}</button>
      </div>
    </div>
  );
}

export function usePwdLibrarySettings(status: PwdLibraryStatus | undefined) {
  const prefs = usePwdLibrary();
  const t = useT();
  const origin = { env: t("环境变量"), config: t("配置文件"), none: "" }[status?.source ?? "none"];
  return {
    prefs,
    origin,
    // 没配端点就直说：这时打开开关也不会有任何东西联网
    unconfigured: !!status && !status.endpoint ? t("还没配置端点，不会有任何东西联网。") : "",
    // 动过开关就算问过了，首次提示不再弹
    toggleEnabled: (enabled: boolean) => setPwdLibrary({ enabled, prompted: true }),
    toggleShareTyped: (shareTyped: boolean) => setPwdLibrary({ shareTyped }),
  };
}

/** 密码库卡片底部的「社区密码库」分组：端点状态加两个开关。 */
export function PwdLibrarySettings({ status }: { status?: PwdLibraryStatus }) {
  const t = useT();
  const { prefs, origin, unconfigured, toggleEnabled, toggleShareTyped } = usePwdLibrarySettings(status);
  return (
    <fieldset className="pwd-library">
      <legend>{t("社区密码库")}</legend>
      {status && (
        <p className="muted">
          {unconfigured
            || <>{t("端点：")}<code>{status.endpoint}</code>{origin && t(" · 来自{origin}", { origin })}</>}
        </p>
      )}
      <label>
        <input type="checkbox" checked={prefs.enabled} onChange={(e) => toggleEnabled(e.target.checked)} />
        {t("打开社区密码库")}
      </label>
      <p className="muted">
        {t("打开后，本机找不到密码时会去查其他玩家分享的密码；解压成功后，资源站写在分享文案、压缩包注释里的密码会自动分享出去。发出去的只有压缩包指纹和密码，不带文件名。")}
      </p>
      <label>
        <input
          type="checkbox"
          checked={prefs.shareTyped}
          disabled={!prefs.enabled}
          onChange={(e) => toggleShareTyped(e.target.checked)}
        />
        {t("我手输的密码也自动分享")}
      </label>
      <p className="muted">{t("只对资源站公开发布的密码打开；自己的私密压缩包请保持关闭。")}</p>
    </fieldset>
  );
}
