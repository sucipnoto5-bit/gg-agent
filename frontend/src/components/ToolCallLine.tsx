import { ChevronRight } from "lucide-react";
import "./ToolCallLine.css";

/** 调用方按允许字段生成的脱敏短句；不接收事件、命令参数或任意渲染节点。 */
export interface ToolCallLineProps {
  summary: string;
  details?: string | readonly string[];
}

export function ToolCallLine({ summary, details }: ToolCallLineProps) {
  if (!details?.length) return <div className="gga-tool">{summary}</div>;
  return (
    <details className="gga-tool">
      <summary><ChevronRight aria-hidden="true" size={16} />{summary}</summary>
      <div>{typeof details === "string" ? details : details.join("\n")}</div>
    </details>
  );
}
