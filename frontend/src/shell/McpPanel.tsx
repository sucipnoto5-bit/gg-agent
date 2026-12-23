import { useCallback, useEffect, useState } from "react";
import { request } from "../api";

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
  const [servers, setServers] = useState<McpServer[] | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    try {
      const data = await request<{ servers: McpServer[] }>("GET", "/api/agent/mcp-servers");
      setServers(data.servers);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "读取 MCP 列表失败");
    }
  }, []);
  useEffect(() => { void load(); }, [load]);
  async function toggle(server: McpServer) {
    try {
      const data = await request<{ servers: McpServer[] }>(
        "POST", "/api/agent/mcp-servers/toggle",
        { id: server.id, enabled: !server.enabled },
      );
      setServers(data.servers);
    } catch (e) {
      setError(e instanceof Error ? e.message : "切换失败");
    }
  }
  if (error) return <p role="alert">{error}</p>;
  if (!servers) return <p>正在读取内置 MCP…</p>;
  return <div>
    <h2>内置 MCP</h2>
    <p>Agent 会话启动时挂载已启用项。破坏性操作仍需你确认。</p>
    <ul>
      {servers.map(server => <li key={server.id}>
        <label>
          <input
            type="checkbox"
            checked={server.enabled}
            onChange={() => void toggle(server)}
            aria-label={`启用 ${server.name}`}
          />
          <strong>{server.name}</strong>
        </label>
        <div>{server.description}</div>
        <small>{server.builtin ? "随安装包内置" : "第三方"} · {server.license}
          {server.note ? ` · ${server.note}` : ""}</small>
      </li>)}
    </ul>
  </div>;
}
