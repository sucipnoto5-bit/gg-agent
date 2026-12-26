import { useEffect, useState } from "react";
import { api, errorText } from "../api";
import { useT } from "../i18n";
import type { McpPlanCard } from "../types/api";
import { planCardTitle, planConfirmLabel, planExpiryLine } from "./model";

const POLL_MS = 3000;
const COPIED_RESET_MS = 1600;

export type PlanCardHandlers = {
  onConfirm: (plan: McpPlanCard) => void;
  onCancel: (plan: McpPlanCard) => void;
  onCopy: (plan: McpPlanCard, code: string) => void;
};

/** 单张确认卡（纯展示，状态都从父级来）：静态渲染可直接测。 */
export function PlanCard({ plan, code, busy, error, copied, onConfirm, onCancel, onCopy }: {
  plan: McpPlanCard; code: string; busy: boolean; error: string; copied: boolean;
} & PlanCardHandlers) {
  const t = useT();
  // 后端列表带 confirmed 的（刷新后回来）与本地刚拿到确认码的都算已确认态
  const done = plan.confirmed || Boolean(code);
  return <article className="agent-plan-card" onKeyDown={e => {
    // 焦点在卡内按 Esc＝取消该卡（零写入语义），与「取消」按钮同一条路
    if (e.key === "Escape" && !done && !busy) { e.preventDefault(); onCancel(plan); }
  }}>
    <header className="agent-plan-head">
      <strong>{planCardTitle(plan.kind, t)}</strong>
      {plan.needs_password && <span className="agent-plan-flag">{t("需要密码")}</span>}
    </header>
    <p className="agent-plan-summary">{plan.summary}</p>
    {plan.fields.length > 0 && <dl className="agent-plan-fields">
      {plan.fields.map(f => <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}
    </dl>}
    {plan.warnings.length > 0 && <ul className="agent-plan-warnings">
      {plan.warnings.map((w, i) => <li key={i}>{w}</li>)}
    </ul>}
    <details className="agent-plan-detail">
      <summary>{t("详情")}</summary>
      <p><code>{plan.plan_id}</code></p>
      <p>{t("有效期：{time}", { time: planExpiryLine(plan.expires, t) })}</p>
    </details>
    {error && <p className="agent-plan-error" role="alert">{error}</p>}
    {done ? <div className="agent-plan-code" role="status" aria-live="polite">
      <p>{t("已确认，等待发给 Agent")}</p>
      {code && <div className="agent-plan-code-row">
        <code className="agent-plan-code-value">{code}</code>
        <button onClick={() => onCopy(plan, code)}>{copied ? t("已复制") : t("复制")}</button>
      </div>}
      <p className="muted">{t("把确认码发给 Agent，它会带着码完成执行；确认码一次性")}</p>
    </div> : <div className="choices agent-plan-actions">
      <button autoFocus disabled={busy} onClick={() => onCancel(plan)}>{t("取消")}</button>
      <button className="primary" disabled={busy} onClick={() => onConfirm(plan)}>{planConfirmLabel(plan.kind, t)}</button>
    </div>}
  </article>;
}

/** 卡片组区块（纯展示）：plans 为空整块不渲染，状态播报走常驻 aria-live。 */
export function AgentPlanCardsSection({ plans, codes, busy, errors, copied, notice, onConfirm, onCancel, onCopy }: {
  plans: McpPlanCard[];
  codes: Record<string, string>;
  busy: Record<string, boolean>;
  errors: Record<string, string>;
  copied: string | null;
  notice: string;
} & PlanCardHandlers) {
  const t = useT();
  if (!plans.length) return null;
  return <section className="agent-plan-cards">
    <h2>{t("Agent 想请你确认")}</h2>
    <p className="agent-plan-status" role="status" aria-live="polite">{notice}</p>
    {plans.map(plan => <PlanCard key={plan.plan_id} plan={plan}
      code={codes[plan.plan_id] ?? ""} busy={Boolean(busy[plan.plan_id])}
      error={errors[plan.plan_id] ?? ""} copied={copied === plan.plan_id}
      onConfirm={onConfirm} onCancel={onCancel} onCopy={onCopy} />)}
  </section>;
}

/** 「Agent 想请你确认」卡片组：仅 Agent 页可见时每 3 秒轮询（组件只在侧车已连接时挂载）。 */
export function AgentPlanCards({ visible }: { visible: boolean }) {
  const t = useT();
  const [plans, setPlans] = useState<McpPlanCard[] | null>(null);
  const [codes, setCodes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [copied, setCopied] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [tick, setTick] = useState(0);
  // 取消/出错后立刻补一轮：列表以服务端为准，本地只做即时反馈
  const refresh = () => setTick(v => v + 1);

  useEffect(() => {
    if (!visible) return;
    let active = true;
    const load = () => api.agentMcpPlans()
      .then(data => { if (active) setPlans(data.plans); })
      .catch(() => undefined); // 轮询失败不打扰：下一轮或重连后再看
    void load();
    const timer = window.setInterval(load, POLL_MS);
    return () => { active = false; window.clearInterval(timer); };
  }, [visible, tick]);

  async function confirmPlan(plan: McpPlanCard) {
    if (busy[plan.plan_id]) return;
    setBusy(m => ({ ...m, [plan.plan_id]: true }));
    try {
      const r = await api.agentMcpPlanConfirm(plan.plan_id);
      setCodes(m => ({ ...m, [plan.plan_id]: r.confirmation_code }));
      setNotice(t("已确认，等待发给 Agent"));
    } catch (e) {
      // 404 计划没了 / 409 已执行过：卡内说明原因，并刷新列表以服务端为准
      setErrors(m => ({ ...m, [plan.plan_id]: errorText(e) }));
      refresh();
    } finally {
      setBusy(m => ({ ...m, [plan.plan_id]: false }));
    }
  }

  async function cancelPlan(plan: McpPlanCard) {
    if (busy[plan.plan_id]) return;
    setBusy(m => ({ ...m, [plan.plan_id]: true }));
    try {
      await api.agentMcpPlanCancel(plan.plan_id);
      setPlans(old => (old ?? []).filter(p => p.plan_id !== plan.plan_id));
      setNotice(t("已取消该计划"));
    } catch {
      // 取消失败多半是计划已过期/已执行，刷新后以服务端为准
    } finally {
      setBusy(m => ({ ...m, [plan.plan_id]: false }));
      refresh();
    }
  }

  async function copyCode(plan: McpPlanCard, code: string) {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(plan.plan_id);
      window.setTimeout(() => setCopied(cur => (cur === plan.plan_id ? null : cur)), COPIED_RESET_MS);
    } catch {
      // 剪贴板不可用时静默：码就在卡上，可手动选中复制
    }
  }

  return <AgentPlanCardsSection plans={plans ?? []} codes={codes} busy={busy} errors={errors}
    copied={copied} notice={notice}
    onConfirm={p => void confirmPlan(p)} onCancel={p => void cancelPlan(p)}
    onCopy={(p, code) => void copyCode(p, code)} />;
}
