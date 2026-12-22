import type { ReactNode } from "react";
import "./FriendlyEmptyState.css";

export interface FriendlyEmptyStateProps {
  title: string;
  description: string;
  icon?: ReactNode;
  action?: ReactNode;
  actionLabel?: string;
  onAction?: () => void;
}

export function FriendlyEmptyState({ title, description, icon, action, actionLabel, onAction }: FriendlyEmptyStateProps) {
  return (
    <div className="gga-empty">
      {icon && <span aria-hidden="true">{icon}</span>}
      <strong>{title}</strong>
      <p>{description}</p>
      {action ?? (onAction && actionLabel && <button type="button" onClick={onAction}>{actionLabel}</button>)}
    </div>
  );
}
