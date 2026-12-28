import { Check, ShieldCheck, X } from "lucide-react";
import { useT } from "../i18n";
import type { ActionPlan } from "../types/api";
import "./ActionPlanCard.css";

/** #179 写操作计划卡：Agent 先出计划，用户看清 summary 再确认；
 * 确认才发放一次性 token 并执行，取消则什么都不发生。 */
export type ActionPlanCardProps = {
  plan: ActionPlan;
  busy?: boolean;
  onConfirm: (planId: string) => void | Promise<void>;
  onCancel: () => void;
};

export function ActionPlanCard({ plan, busy, onConfirm, onCancel }: ActionPlanCardProps) {
  const t = useT();
  return (
    <div className="action-plan-card" data-action={plan.action}>
      <p className="action-plan-head">
        <ShieldCheck size={16} aria-hidden />
        {t("待确认的操作")}
      </p>
      <p className="action-plan-summary">{plan.summary}</p>
      <p className="action-plan-note">
        {t("确认后才会执行；确认凭证只能用一次，计划内容改动会失效。")}
      </p>
      <div className="choices">
        <button
          type="button"
          className="primary"
          disabled={busy}
          onClick={() => void onConfirm(plan.plan_id)}
        >
          <Check size={16} aria-hidden />
          {t("确认执行")}
        </button>
        <button type="button" disabled={busy} onClick={onCancel}>
          <X size={16} aria-hidden />
          {t("取消")}
        </button>
      </div>
    </div>
  );
}
