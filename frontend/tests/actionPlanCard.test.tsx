import { renderToStaticMarkup as render } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ActionPlanCard } from "../src/components";
import type { ActionPlan } from "../src/types/api";

const plan: ActionPlan = {
  plan_id: "p1",
  action: "deploy",
  params: { extracted: "extracted/G", game_name: "G" },
  summary: "把 extracted/G 入库为 games/G（重名拒绝、不覆盖）",
  created: 0,
};

describe("ActionPlanCard（#179 计划卡）", () => {
  it("展示计划摘要与确认/取消，不展示 token", () => {
    const html = render(
      <ActionPlanCard plan={plan} onConfirm={vi.fn()} onCancel={vi.fn()} />,
    );
    expect(html).toContain("待确认的操作");
    expect(html).toContain("入库为 games/G");
    expect(html).toContain("确认执行");
    expect(html).toContain("取消");
    expect(html).not.toContain("confirmation_token");
    expect(html).toContain('data-action="deploy"');
  });
});
