import { fileURLToPath } from "node:url";
import { renderToStaticMarkup as render } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AgentPlanCards, AgentPlanCardsSection, PlanCard } from "../src/shell/AgentPlanCards";
import { planCardTitle, planConfirmLabel, planExpiryLine } from "../src/shell/model";
import type { McpPlanCard } from "../src/types/api";
import { tZh } from "../src/i18n";
import { scan } from "../scripts/i18n-scan.mjs";

const { apiPlans, apiConfirm, apiCancel } = vi.hoisted(() => ({
  apiPlans: vi.fn(),
  apiConfirm: vi.fn(),
  apiCancel: vi.fn(),
}));

// 静态渲染不跑 effect，轮询不会真的发出；mock 只为模块能加载
vi.mock("../src/api", () => ({
  api: {
    agentMcpPlans: apiPlans,
    agentMcpPlanConfirm: apiConfirm,
    agentMcpPlanCancel: apiCancel,
  },
  errorText: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}));

const base = new Date(2026, 0, 15, 10, 30, 0).getTime();
const plan: McpPlanCard = {
  plan_id: "plan-1",
  kind: "download",
  summary: "从网盘下载《海风来信》到下载区",
  fields: [
    { label: "落盘位置", value: "downloads/haifeng.zip" },
    { label: "体积", value: "1.2 GB" },
  ],
  warnings: ["会覆盖同名文件"],
  needs_password: false,
  created: Math.floor(base / 1000),
  expires: Math.floor((base + 3600_000) / 1000),
  confirmed: false,
};
const extractPlan: McpPlanCard = {
  ...plan,
  plan_id: "plan-2",
  kind: "extract",
  summary: "解压 haifeng.zip 到 games/海风来信",
  fields: [{ label: "条目数", value: "412" }],
  warnings: [],
  needs_password: true,
};

const noop = { onConfirm: () => undefined, onCancel: () => undefined, onCopy: () => undefined };

// 冻结时间：卡内的有效期按真实 Date.now() 判断是否过期，不冻结断言会随日期漂移
beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(base);
});
afterEach(() => vi.useRealTimers());

function card(overrides: Partial<Parameters<typeof PlanCard>[0]> = {}) {
  return <PlanCard plan={plan} code="" busy={false} error="" copied={false} {...noop} {...overrides} />;
}

describe("MCP 计划确认卡", () => {
  it("有计划时渲染区块与卡片：summary、fields、warnings、有效期都出现", () => {
    const html = render(
      <AgentPlanCardsSection plans={[plan]} codes={{}} busy={{}} errors={{}} copied={null}
        notice="" {...noop} />,
    );
    expect(html).toContain("Agent 想请你确认");
    expect(html).toContain("Agent 想下载，请确认");
    expect(html).toContain(plan.summary);
    expect(html).toContain("downloads/haifeng.zip");
    expect(html).toContain("1.2 GB");
    expect(html).toContain("会覆盖同名文件");
    expect(html).toContain("有效期：11:30");
    expect(html).toContain("plan-1");
    expect(html).toContain('aria-live="polite"');
    expect(html).toContain("取消");
    expect(html).toContain("确认并下载");
    expect(html).toContain("autofocus"); // 默认焦点落在取消
  });

  it("三种 kind 的标题与确认按钮各有文案；未知 kind 回落通用文案", () => {
    expect(planCardTitle("download")).toBe("Agent 想下载，请确认");
    expect(planCardTitle("extract")).toBe("Agent 想解压，请确认");
    expect(planCardTitle("deploy")).toBe("Agent 想入库，请确认");
    expect(planCardTitle("wipe_disk")).toBe("Agent 想执行操作，请确认");
    expect(planConfirmLabel("download")).toBe("确认并下载");
    expect(planConfirmLabel("extract")).toBe("确认并解压");
    expect(planConfirmLabel("deploy")).toBe("确认并入库");
    expect(planConfirmLabel("wipe_disk")).toBe("确认执行");
    const extractHtml = render(card({ plan: extractPlan }));
    expect(extractHtml).toContain("Agent 想解压，请确认");
    expect(extractHtml).toContain("确认并解压");
    expect(extractHtml).toContain("需要密码");
    const deployHtml = render(card({ plan: { ...plan, kind: "deploy" } }));
    expect(deployHtml).toContain("Agent 想入库，请确认");
    expect(deployHtml).toContain("确认并入库");
  });

  it("warnings 为空不渲染警示区块", () => {
    const html = render(card({ plan: extractPlan }));
    expect(html).not.toContain("agent-plan-warnings");
    expect(html).not.toContain("会覆盖同名文件");
  });

  it("无计划（或还没轮询到）整块不渲染", () => {
    const empty = render(
      <AgentPlanCardsSection plans={[]} codes={{}} busy={{}} errors={{}} copied={null}
        notice="" {...noop} />,
    );
    expect(empty).toBe("");
    const beforeFirstPoll = render(<AgentPlanCards visible={true} />);
    expect(beforeFirstPoll).toBe("");
  });

  it("确认态：显示确认码与复制按钮，按钮短暂变已复制；动作按钮不再出现", () => {
    const html = render(card({ code: "GG-4F2A" }));
    expect(html).toContain("已确认，等待发给 Agent");
    expect(html).toContain("GG-4F2A");
    expect(html).toContain("复制");
    expect(html).toContain("确认码一次性");
    expect(html).not.toContain("确认并下载");
    expect(html).not.toContain(">取消</button>");
    const copied = render(card({ code: "GG-4F2A", copied: true }));
    expect(copied).toContain("已复制");
  });

  it("后端列表已标记 confirmed 的卡也进入确认态（刷新后码尚未到手时不显示空码行）", () => {
    const html = render(card({ plan: { ...plan, confirmed: true } }));
    expect(html).toContain("已确认，等待发给 Agent");
    expect(html).not.toContain("GG-4F2A");
    expect(html).not.toContain("确认并下载");
  });

  it("confirm 的 404/409 错误文本显示在卡内（role=alert），请求进行中按钮禁用", () => {
    const html = render(card({ error: "[plan_not_found] 计划不存在或已过期" }));
    expect(html).toContain("plan_not_found");
    expect(html).toContain('role="alert"');
    const busyHtml = render(card({ busy: true }));
    expect(busyHtml).toContain("disabled");
  });

  it("有效期纯函数：未过期格式化 HH:MM，已过期直接说明", () => {
    expect(planExpiryLine(Math.floor((base + 3600_000) / 1000), tZh, base)).toBe("11:30");
    expect(planExpiryLine(Math.floor(base / 1000), tZh, base)).toBe("已过期");
  });

  it("多语言硬门禁：新文件的中文文案全部包了 t()", () => {
    const out = scan(fileURLToPath(new URL("../src", import.meta.url)));
    const mine = out.untranslated.filter(u =>
      u.file === "shell/AgentPlanCards.tsx" || u.file === "shell/model.ts");
    expect(mine.map(u => `${u.file}:${u.line} [${u.kind}] ${u.text}`)).toEqual([]);
    const missing = out.missingT.filter(u =>
      u.file === "shell/AgentPlanCards.tsx" || u.file === "shell/model.ts");
    expect(missing).toEqual([]);
  });
});
