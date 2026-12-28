import { useEffect, useState } from "react";
import { api, request } from "../api";
import { ActionPlanCard } from "../components";
import type { ActionPlan } from "../types/api";
import { useT } from "../i18n";
import { ExperimentalSection } from "../components/ExperimentalSection";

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

/** 技能剧本（skills/ 目录）：只编排工具调用顺序，不赋权（P1-1）。 */
type SkillDef = { id: string; name: string; description: string };
// 描述是中文键，显示处经 t() 翻译（多语言硬门禁要求界面文案都走译文表）。
const SKILLS: SkillDef[] = [
  { id: "computer-control", name: "computer-control", description: "受控操作电脑的剧本：每一步先说明再执行，破坏性动作等你确认" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "download-extract-library", name: "download-extract-library", description: "下载→解压→入库→启动前体检剧本" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "translate", name: "translate", description: "侦察→取原文→译→装回→复核的游戏翻译剧本" }, // i18n:ignore 中文键，显示处经 t() 翻译
  { id: "troubleshoot", name: "troubleshoot", description: "启动失败/报错的排查剧本：先收集证据再动手" }, // i18n:ignore 中文键，显示处经 t() 翻译
];

const SKILLS_STORAGE_KEY = "gga.skills.enabled";

function readEnabledSkills(): string[] {
  try {
    const raw = window.localStorage.getItem(SKILLS_STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (Array.isArray(parsed)) return parsed.filter((x): x is string => typeof x === "string");
  } catch { /* 无痕模式等读不到就用默认全开 */ }
  return SKILLS.map(s => s.id);
}

function writeEnabledSkills(ids: string[]) {
  try {
    window.localStorage.setItem(SKILLS_STORAGE_KEY, JSON.stringify(ids));
  } catch { /* 存不进去就只用本次会话内状态 */ }
}

/** 内置 MCP 开关（#101）：安装即带，用户可逐个关；第三方标注下载与许可证。 */
export function McpPanel() {
  const t = useT();
  const [servers, setServers] = useState<McpServer[] | null>(null);
  const [error, setError] = useState("");
  const [enabledSkills, setEnabledSkills] = useState<string[]>(() => readEnabledSkills());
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
  function toggleSkill(skill: SkillDef) {
    const next = enabledSkills.includes(skill.id)
      ? enabledSkills.filter(id => id !== skill.id)
      : [...enabledSkills, skill.id];
    setEnabledSkills(next);
    writeEnabledSkills(next);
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
  // #140：MCP/ACP 属实验功能，默认折叠，状态记忆在 localStorage。
  // #179：待确认的计划卡放在折叠区外，显眼可点。
  return <>
    {plans.map(plan => (
      <ActionPlanCard
        key={plan.plan_id}
        plan={plan}
        busy={busyPlan === plan.plan_id}
        onConfirm={confirmPlan}
        onCancel={() => setPlans(prev => prev.filter(p => p.plan_id !== plan.plan_id))}
      />
    ))}
    <ExperimentalSection storageKey="mcp-servers" title={t("内置 MCP / ACP")}>
      <p>{t("Agent 会话启动时挂载已启用项。破坏性操作仍需你确认。")}</p>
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
    </ExperimentalSection>
    <ExperimentalSection storageKey="skills" title={t("技能剧本")}>
      <p>{t("已启用技能会作为剧本注入 Agent 会话首条消息：规定工具调用顺序与确认时机。技能只编排不赋权，破坏性操作仍走计划卡 + 本地确认。后端开关文件为工作区 .gg-agent/skills.json。")}</p>
      <ul>
        {SKILLS.map(skill => <li key={skill.id}>
          <label>
            <input
              type="checkbox"
              checked={enabledSkills.includes(skill.id)}
              onChange={() => toggleSkill(skill)}
              aria-label={t("启用 {name}", { name: skill.name })}
            />
            <strong>{skill.name}</strong>
          </label>
          <div>{t(skill.description)}</div>
        </li>)}
      </ul>
    </ExperimentalSection>
  </>;
}
