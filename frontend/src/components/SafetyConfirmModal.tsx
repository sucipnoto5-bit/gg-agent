import { useEffect, useId, useRef, useState } from "react";
import { Archive, TriangleAlert } from "lucide-react";
import { formatBytes } from "../api";
import type { CleanupPlan, UninstallPlan } from "../types/api";
import "./SafetyConfirmModal.css";

export type SafetyConfirmModalProps = (
  | { kind: "cleanup"; scope: CleanupPlan }
  | { kind: "uninstall"; scope: UninstallPlan }
  // 隔离区两种确认：恢复（移回原位置）与过期清理（真删，不进回收站）。
  // scope 复用 CleanupPlan 形状，detail 由调用方写清动作与后果。
  | { kind: "restore"; scope: CleanupPlan }
  | { kind: "purge"; scope: CleanupPlan }
) & {
  open?: boolean;
  title?: string;
  /** 当前选择的版本键；范围变化后必须以新的 plan_id 重新预览。 */
  scopeKey?: string;
  blockedReason?: string;
  busy?: boolean;
  privacy?: boolean;
  onConfirm: (planId: string) => void | Promise<void>;
  onClose: () => void;
};

const kinds = {
  cleanup: { label: "清理", note: "所列内容将移入隔离区，可复原。隔离区不是系统回收站。", agree: "我已核对上述范围，同意移入隔离区" },
  uninstall: { label: "卸载", note: "所列内容将移入隔离区，可复原。隔离区不是系统回收站。", agree: "我已核对上述范围，同意移入隔离区" },
  restore: { label: "恢复", note: "所列内容将移回原位置；原位置已有同名文件时会拒绝，不会覆盖。", agree: "我已核对上述范围，同意恢复到原位置" },
  purge: { label: "永久删除", note: "所列内容将从隔离区直接删除，不进回收站，删除后无法恢复。", agree: "我已核对上述范围，同意永久删除" },
} as const;

function scopeProblem(props: SafetyConfirmModalProps) {
  if (!props.scope.plan_id.trim()) return "计划无效，请返回重新预览。";
  if (props.kind === "uninstall") {
    if (props.scope.blocked_by_saves.length) return "存档仍在卸载范围内。请先移出存档，再重新预览。";
    if (!props.scope.path?.trim() || !props.scope.game.trim()) return "无法辨认卸载目录，请返回检查。";
  } else {
    if (!props.scope.items.length) {
      return props.kind === "cleanup" ? "没有可清理的文件，请返回重新选择。" : "没有可处理的文件，请返回重新选择。";
    }
    if (props.scope.items.some((item) => !item.path?.trim())) return "有文件路径无法辨认，请返回检查。";
  }
  return props.blockedReason;
}

function ScopeSummary(props: SafetyConfirmModalProps) {
  if (props.kind !== "uninstall") {
    const { items, total_bytes } = props.scope;
    return (
      <>
        <strong>范围 · {items.length} 项 · {formatBytes(total_bytes)}</strong>
        {props.scope.detail && <div className="gga-safety-detail">{props.scope.detail}</div>}
        <ul>{items.map((item) => (
          <li key={`${item.zone}/${item.path}`}>{item.path || "未知路径"} · {formatBytes(item.size)}</li>
        ))}</ul>
      </>
    );
  }
  const { game, path, file_count, size_bytes, saves_kept, blocked_by_saves } = props.scope;
  return (
    <>
      <strong>卸载游戏 · {game}</strong>
      <div>目录：{path || "未知"}</div>
      <div>{file_count} 个文件 · {formatBytes(size_bytes)}</div>
      {saves_kept.length > 0 && <div>保留的存档：{saves_kept.join("、")}</div>}
      {blocked_by_saves.length > 0 && <div>受影响的存档：{blocked_by_saves.join("、")}</div>}
      {!saves_kept.length && !blocked_by_saves.length && <div>未识别到存档位置，请自行核对。</div>}
    </>
  );
}

export function SafetyConfirmModal(props: SafetyConfirmModalProps) {
  if (props.open === false) return null;
  return <PlanDialog key={`${props.kind}:${props.scope.plan_id}`} {...props} />;
}

function PlanDialog(props: SafetyConfirmModalProps) {
  const { title, scope, scopeKey, privacy, onConfirm, onClose } = props;
  const dialog = useRef<HTMLDialogElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  const id = useId();
  // 每次新计划重建弹窗，同一计划只认首次预览的范围。
  const [preview, setPreview] = useState<string | null>(() => JSON.stringify([scopeKey, scope]));
  // 只允许有效计划变为失效；改回先前的选择也不能使它重新生效。
  if (preview !== null && preview !== JSON.stringify([scopeKey, scope])) setPreview(null);
  const [checked, setChecked] = useState(false);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const busy = pending || !!props.busy;
  const { label, note, agree } = kinds[props.kind];
  const problem = privacy ? "请先退出隐私模式，再核对操作范围。"
    : preview === null ? "范围已改变，请返回重新生成计划。" : scopeProblem(props);
  if (checked && (problem || busy)) setChecked(false);

  useEffect(() => {
    const node = dialog.current!;
    const opener = document.activeElement;
    node.showModal();
    back.current?.focus();
    return () => {
      node.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);

  async function confirm() {
    if (busy || problem || !checked || dialog.current?.closest('[data-privacy="on"]')) return;
    setChecked(false);
    setPending(true);
    setFailed(false);
    try {
      await onConfirm(scope.plan_id);
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  }

  return (
    <dialog ref={dialog} className="gga-safety" aria-labelledby={id} aria-describedby={`${id}-note`}
      aria-busy={busy} onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}
      onKeyDown={(event) => { if (event.key === "Escape") event.stopPropagation(); }}>
      <h2 id={id}><Archive aria-hidden="true" size={20} />{!privacy && title || `确认${label}`}</h2>
      <p id={`${id}-note`}>{note}</p>
      {!privacy && <div className="gga-safety-scope" tabIndex={0}><ScopeSummary {...props} /></div>}
      {problem ? (
        <p role="alert"><TriangleAlert size={18} aria-hidden="true" />{problem}</p>
      ) : (
        <label><input type="checkbox" checked={checked} disabled={busy}
          onChange={(event) => setChecked(event.target.checked)} />{agree}</label>
      )}
      {failed && <p role="alert">未能确认执行结果，请返回核对后重新预览。</p>}
      <div className="gga-safety-actions">
        <button ref={back} type="button" disabled={busy} onClick={onClose}>返回</button>
        {!problem && <button type="button" disabled={!checked || busy} onClick={confirm}>
          {busy ? "执行中…" : `确认${label}`}
        </button>}
      </div>
    </dialog>
  );
}
