import { Clock3, CircleCheck, LoaderCircle, MessageSquare, TriangleAlert } from "lucide-react";
import "./TaskStatusBadge.css";

const states = {
  idle: [Clock3, "排队中"],
  working: [LoaderCircle, "进行中"],
  needs_you: [MessageSquare, "等你处理"],
  blocked: [TriangleAlert, "暂时无法继续"],
  done: [CircleCheck, "已完成"],
} as const;

export type TaskState = keyof typeof states;
export interface TaskStatusBadgeProps { state: TaskState; label?: string }

export function TaskStatusBadge({ state, label }: TaskStatusBadgeProps) {
  const [Icon, text] = states[state];
  return (
    <span className="gga-status" data-state={state}>
      <Icon aria-hidden="true" size={15} />{label?.trim() || text}
    </span>
  );
}
