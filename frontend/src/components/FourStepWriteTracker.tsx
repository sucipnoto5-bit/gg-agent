import "./FourStepWriteTracker.css";

/** M4 只展示流程；可传入说明，不能传入虚构的执行状态。 */
export interface FourStepWriteTrackerProps {
  steps?: Partial<Record<"backup" | "write" | "verify" | "rollback", string>>;
}

const stages = [
  ["backup", "备份"], ["write", "写入"], ["verify", "SHA256 校验"], ["rollback", "失败回滚"],
] as const;

export function FourStepWriteTracker({ steps }: FourStepWriteTrackerProps) {
  return (
    <div className="gga-write-preview">
      <strong>存档写入流程 · 演示</strong>
      <span>写入功能尚未接入，不会更改存档。</span>
      <ol>
        {stages.map(([key, label]) => (
          <li key={key}>{label}{steps?.[key] && <span>{steps[key]}</span>}</li>
        ))}
      </ol>
    </div>
  );
}
