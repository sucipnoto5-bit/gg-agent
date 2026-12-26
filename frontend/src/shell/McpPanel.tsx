import { useEffect, useState } from "react";
import { api, request } from "../api";
import { ActionPlanCard } from "../components";
import type { ActionPlan } from "../types/api";
import { useT } from "../i18n";

export type McpServer = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  default_enabled: boolean;
  builtin: boolean;
  installed?: boolean;
  license: string;
  note: string;
};

/** 内置 MCP 开关（#101）：安装即带，用户可逐个关；第三方标注下载与许可证。 */
export function McpPanel() {
  const t = useT();
  const [servers, setServers] = useState<McpServer[] | null>(null);
  const [error, setError] = useState("");
  const [plans, setPlans] = useState<ActionPlan[]>([]);
  const [busyPlan, setBusyPlan] = useState("");
  useEffect(() => {
    let active = true;
    request<{ servers: McpServer[] }>("GET", "/api/agent/mcp-servers")
      .then(data => { if (active) setServers(data.servers); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : t("读取 MCP 列表失败")); });
    api.actionPlans()
      .then(data => { if (active) setPlans(data.plans); })
      .catch(() => { /* 待确认计划读不到不挡 MCP 列表 */ });
    return () => { active = false; };
  }, [t]);
  async function toggle(server: McpServer) {
    try {
      const data = await request<{ servers: McpServer[] }>(
        "POST", "/api/agent/mcp-servers/toggle",
        { id: server.id, enabled: !server.enabled },
      );
      setServers(data.servers);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("切换失败"));
    }
  }
  async function confirmPlan(planId: string) {
    setBusyPlan(planId);
    try {
      const { confirmation_token } = await api.actionConfirm(planId);
      await api.actionExecute(planId, confirmation_token);
      setPlans(prev => prev.filter(plan => plan.plan_id !== planId));
    } catch (e) {
      setError(e instanceof Error ? e.message : t("切换失败"));
    } finally {
      setBusyPlan("");
    }
  }
  if (error) return <p role="alert">{error}</p>;
  if (!servers) return <p>{t("正在读取内置 MCP…")}</p>;
  return <div>
    <h2>{t("内置 MCP")}</h2>
    <p>{t("Agent 会话启动时挂载已启用项。破坏性操作仍需你确认。")}</p>
    {plans.map(plan => (
      <ActionPlanCard
        key={plan.plan_id}
        plan={plan}
        busy={busyPlan === plan.plan_id}
        onConfirm={confirmPlan}
        onCancel={() => setPlans(prev => prev.filter(p => p.plan_id !== plan.plan_id))}
      />
    ))}
    <ul>
      {servers.map(server => <li key={server.id}>
        <label>
          <input
            type="checkbox"
            checked={server.enabled}
            disabled={server.installed === false}
            onChange={() => void toggle(server)}
            aria-label={t("启用 {name}", { name: server.name })}
          />
          <strong>{server.name}</strong>
        </label>
        <div>{server.description}</div>
        <small>{server.builtin ? t("随安装包内置") : t("第三方")} · {server.license}
          {server.installed === false ? ` · ${t("未安装")}` : ""}
          {` · ${server.default_enabled ? t("默认开") : t("默认关")}`}
          {server.note ? ` · ${server.note}` : ""}</small>
      </li>)}
    </ul>
  </div>;
}
