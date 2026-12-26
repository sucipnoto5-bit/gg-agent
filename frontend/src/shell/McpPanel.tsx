import { useEffect, useState } from "react";
import { request } from "../api";
import { useT } from "../i18n";
import { ExperimentalSection } from "../components/ExperimentalSection";

export type McpServer = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  default_enabled: boolean;
  builtin: boolean;
  license: string;
  note: string;
};

/** 内置 MCP 开关（#101）：安装即带，用户可逐个关；第三方标注下载与许可证。 */
export function McpPanel() {
  const t = useT();
  const [servers, setServers] = useState<McpServer[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    request<{ servers: McpServer[] }>("GET", "/api/agent/mcp-servers")
      .then(data => { if (active) setServers(data.servers); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : t("读取 MCP 列表失败")); });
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
  if (error) return <p role="alert">{error}</p>;
  if (!servers) return <p>{t("正在读取内置 MCP…")}</p>;
  // #140：MCP/ACP 属实验功能，默认折叠，状态记忆在 localStorage。
  return <ExperimentalSection storageKey="mcp-servers" title={t("内置 MCP / ACP")}>
    <p>{t("Agent 会话启动时挂载已启用项。破坏性操作仍需你确认。")}</p>
    <ul>
      {servers.map(server => <li key={server.id}>
        <label>
          <input
            type="checkbox"
            checked={server.enabled}
            onChange={() => void toggle(server)}
            aria-label={t("启用 {name}", { name: server.name })}
          />
          <strong>{server.name}</strong>
        </label>
        <div>{server.description}</div>
        <small>{server.builtin ? t("随安装包内置") : t("第三方")} · {server.license}
          {server.note ? ` · ${server.note}` : ""}</small>
      </li>)}
    </ul>
  </ExperimentalSection>;
}
