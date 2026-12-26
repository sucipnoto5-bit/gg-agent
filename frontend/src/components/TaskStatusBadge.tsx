import { Clock3, CircleCheck, LoaderCircle, MessageSquare, TriangleAlert } from "lucide-react";
import { useT } from "../i18n";
import "./TaskStatusBadge.css";

const icons = {
  idle: Clock3,
  working: LoaderCircle,
  needs_you: MessageSquare,
  blocked: TriangleAlert,
  done: CircleCheck,
} as const;

export type TaskState = keyof typeof icons;
export interface TaskStatusBadgeProps { state: TaskState; label?: string }

export function TaskStatusBadge({ state, label }: TaskStatusBadgeProps) {
  const t = useT();
  const texts = {
    idle: t("排队中"),
    working: t("进行中"),
    needs_you: t("等你处理"),
    blocked: t("暂时无法继续"),
    done: t("已完成"),
  } as const;
  const Icon = icons[state];
  return (
    <span className="gga-status" data-state={state}>
      <Icon aria-hidden="true" size={15} />{label?.trim() || texts[state]}
    </span>
  );
}
