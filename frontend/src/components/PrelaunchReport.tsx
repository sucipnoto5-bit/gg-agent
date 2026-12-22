import { TaskStatusBadge, type TaskState } from "./TaskStatusBadge";
import type { PrelaunchReport, Severity } from "../types/api";
import "./PrelaunchReport.css";

const SEVERITY_LABEL: Record<Severity, string> = {
  error: "硬伤",
  warning: "警告",
  info: "提示",
  ok: "没事",
};
// 体检结论借任务五态的图标和颜色：硬伤=无法继续，警告=等你处理，提示=排队中。
const SEVERITY_STATE: Record<Severity, TaskState> = {
  error: "blocked",
  warning: "needs_you",
  info: "idle",
  ok: "done",
};

/** 启动前体检的报告。只有只读结论，不提供任何执行入口。 */
export interface PrelaunchReportProps {
  report: PrelaunchReport;
  onClose?: () => void;
}

export function PrelaunchReportView({ report, onClose }: PrelaunchReportProps) {
  // 硬伤和警告排前面，没事的折起来——体检是来找问题的，不是来表扬的。
  const order: Severity[] = ["error", "warning", "info"];
  const shown = report.checks
    .filter((c) => c.severity !== "ok")
    .sort((a, b) => order.indexOf(a.severity) - order.indexOf(b.severity));
  const fine = report.checks.filter((c) => c.severity === "ok");
  return (
    <div className="gga-prelaunch">
      <h3>
        启动前体检：{report.game}
        {report.main_exe && (
          <span className="muted">
            {" "}· {report.main_exe}
            {report.bits ? ` · ${report.bits} 位` : ""} · {report.engine}
          </span>
        )}
      </h3>
      <p role="status" data-severity={report.overall}>{report.summary}</p>
      <p className="muted">{report.checked_path}（只读检查，没动任何文件）</p>
      {shown.length > 0 && (
        <ul>
          {shown.map((c) => (
            <li key={c.id}>
              <TaskStatusBadge state={SEVERITY_STATE[c.severity]} label={SEVERITY_LABEL[c.severity]} />
              <strong>{c.title}</strong>
              {!c.verified && <span className="muted">（这台机器上查不了）</span>}
              <div>{c.message}</div>
              {c.suggestion && <div className="muted">怎么办：{c.suggestion}</div>}
            </li>
          ))}
        </ul>
      )}
      {fine.length > 0 && (
        <details>
          <summary>没事的 {fine.length} 项</summary>
          <ul>
            {fine.map((c) => (
              <li key={c.id}>
                <TaskStatusBadge state="done" label={SEVERITY_LABEL.ok} />
                <strong>{c.title}</strong>
                <div className="muted">{c.message}</div>
              </li>
            ))}
          </ul>
        </details>
      )}
      <details>
        <summary>体检看不到、要真机确认的 {report.manual_checks.length} 项</summary>
        <ul>
          {report.manual_checks.map((m) => (
            <li key={m.title}>
              <strong>{m.title}</strong>
              <div className="muted">{m.detail}</div>
            </li>
          ))}
        </ul>
      </details>
      {onClose && <button onClick={onClose}>关闭体检</button>}
    </div>
  );
}
