import { TaskStatusBadge, type TaskState } from "./TaskStatusBadge";
import { tZh, useT, type T } from "../i18n";
import type { PrelaunchReport, Severity } from "../types/api";
import "./PrelaunchReport.css";

function severityLabel(severity: Severity, t: T = tZh): string {
  return {
    error: t("硬伤"),
    warning: t("警告"),
    info: t("提示"),
    ok: t("没事"),
  }[severity];
}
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
  const t = useT();
  // 硬伤和警告排前面，没事的折起来——体检是来找问题的，不是来表扬的。
  const order: Severity[] = ["error", "warning", "info"];
  const shown = report.checks
    .filter((c) => c.severity !== "ok")
    .sort((a, b) => order.indexOf(a.severity) - order.indexOf(b.severity));
  const fine = report.checks.filter((c) => c.severity === "ok");
  return (
    <div className="gga-prelaunch">
      <h3>
        {t("启动前体检：{game}", { game: report.game })}
        {report.main_exe && (
          <span className="muted">
            {" "}· {report.main_exe}
            {report.bits ? t(" · {bits} 位", { bits: report.bits }) : ""} · {report.engine}
          </span>
        )}
      </h3>
      <p role="status" data-severity={report.overall}>{report.summary}</p>
      <p className="muted">{report.checked_path}{t("（只读检查，没动任何文件）")}</p>
      {shown.length > 0 && (
        <ul>
          {shown.map((c) => (
            <li key={c.id}>
              <TaskStatusBadge state={SEVERITY_STATE[c.severity]} label={severityLabel(c.severity, t)} />
              <strong>{c.title}</strong>
              {!c.verified && <span className="muted">{t("（这台机器上查不了）")}</span>}
              <div>{c.message}</div>
              {c.suggestion && <div className="muted">{t("怎么办：{suggestion}", { suggestion: c.suggestion })}</div>}
            </li>
          ))}
        </ul>
      )}
      {fine.length > 0 && (
        <details>
          <summary>{t("没事的 {count} 项", { count: fine.length })}</summary>
          <ul>
            {fine.map((c) => (
              <li key={c.id}>
                <TaskStatusBadge state="done" label={severityLabel("ok", t)} />
                <strong>{c.title}</strong>
                <div className="muted">{c.message}</div>
              </li>
            ))}
          </ul>
        </details>
      )}
      <details>
        <summary>{t("体检看不到、要真机确认的 {count} 项", { count: report.manual_checks.length })}</summary>
        <ul>
          {report.manual_checks.map((m) => (
            <li key={m.title}>
              <strong>{m.title}</strong>
              <div className="muted">{m.detail}</div>
            </li>
          ))}
        </ul>
      </details>
      {onClose && <button onClick={onClose}>{t("关闭体检")}</button>}
    </div>
  );
}
