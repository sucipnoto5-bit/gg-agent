import { renderToStaticMarkup as render } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  FourStepWriteTracker, FriendlyEmptyState, GameCoverCard, PrelaunchReportView, SafetyConfirmModal, SecretField,
  Skeleton, TaskStatusBadge, ToolCallLine,
} from "../src/components";
import type { CleanupPlan, Game, Job, PrelaunchReport, UninstallPlan } from "../src/types/api";
import { GameDetails } from "../src/shell/Collection";
import { Tasks } from "../src/shell/Panels";

const cleanup: CleanupPlan = {
  plan_id: "c1", items: [{ path: "downloads/item", size: 2048, zone: "downloads" }], total_bytes: 2048, detail: "",
};
const uninstall: UninstallPlan = {
  plan_id: "u1", game: "目标目录", path: "games/target", file_count: 2, size_bytes: 10,
  saves_kept: ["backups/save"], blocked_by_saves: ["games/target/save"], detail: "",
};

describe("工作台原语", () => {
  it("五态同时提供图标与短句，允许外部回执覆盖排队文案", () => {
    for (const [state, label] of [
      ["idle", "排队中"], ["working", "进行中"], ["needs_you", "等你处理"],
      ["blocked", "暂时无法继续"], ["done", "已完成"],
    ] as const) {
      const html = render(<TaskStatusBadge state={state} />);
      expect(html).toContain(`data-state="${state}"`);
      expect(html).toContain("<svg");
      expect(html).toContain(label);
    }
    expect(render(<TaskStatusBadge state="idle" label="已提交，等待文件" />)).toContain("已提交，等待文件");
  });

  it("标题生成稳定且可区分的缺图封面；隐私模式不输出标题、路径和图源", () => {
    const base = { title: "甲", subtitle: "路径", onClick: vi.fn() };
    const art = render(<GameCoverCard {...base} selected />);
    expect(art).toContain('aria-pressed="true"');
    expect(art).toContain("gga-landscape");
    expect(art).not.toContain("<img");
    const tone = (html: string) => html.match(/--cover-color:[\d ]+/)?.[0];
    expect(tone(art)).not.toBe(tone(render(<GameCoverCard {...base} title="乙" />)));
    expect(render(<GameCoverCard {...base} cover="blob:local" />)).toContain('src="blob:local"');
    expect(render(<GameCoverCard {...base} cover="blob:local" privacy />)).not.toMatch(/甲|路径|blob:local/);
  });

  it("只渲染受控凭据控件，不在 HTML 保存凭据；复制必须显式启用", () => {
    const props = { label: "口令", value: "private-value", onChange: vi.fn() };
    const html = render(<SecretField {...props} />);
    expect(html).toContain('type="password"');
    expect(html).not.toMatch(/private-value|复制口令/);
    expect(render(<SecretField {...props} allowCopy />)).toContain("复制口令");
  });

  it("计划先展示明确范围并禁用执行，空范围、未知路径和存档阻断只允许返回", () => {
    const controls = { onConfirm: vi.fn(), onClose: vi.fn() };
    const preview = render(<SafetyConfirmModal {...controls} kind="cleanup" scope={cleanup} />);
    expect(preview).toContain("downloads/item");
    expect(preview).toContain("2.0 KB");
    expect(preview).toContain('type="checkbox"');
    expect(preview).toMatch(/<button[^>]*disabled="">确认清理/);
    for (const items of [[], [{ ...cleanup.items[0], path: null }]]) {
      expect(render(<SafetyConfirmModal {...controls} kind="cleanup" scope={{ ...cleanup, items }} />))
        .not.toContain('type="checkbox"');
    }
    const blocked = render(<SafetyConfirmModal {...controls} kind="uninstall" scope={uninstall} />);
    expect(blocked).toContain("games/target/save");
    expect(blocked).toContain("backups/save");
    expect(blocked).toContain("存档仍在卸载范围内");
    expect(blocked.match(/<button/g)).toHaveLength(1);
    expect(blocked).toContain("返回");
    expect(render(<SafetyConfirmModal {...controls} kind="uninstall" scope={uninstall} privacy />))
      .not.toMatch(/games\/|目标目录|backups\/|checkbox/);
    expect(render(<SafetyConfirmModal {...controls} kind="cleanup" scope={cleanup} open={false} />)).toBe("");
    expect(controls.onConfirm).not.toHaveBeenCalled();
  });

  it("卸载确认允许明确勾选游戏内存档，并列出外部关联目录", () => {
    const scope: UninstallPlan = {
      ...uninstall,
      include_saves: true,
      external_items: [{
        path: "D:/GameData",
        absolute_path: "D:/GameData",
        kind: "external",
        reason: "规则探测",
        hidden: true,
        file_count: 3,
        size_bytes: 2048,
      }],
    };
    const html = render(<SafetyConfirmModal kind="uninstall" scope={scope} onConfirm={vi.fn()} onClose={vi.fn()} />);
    expect(html).not.toContain("存档仍在卸载范围内");
    expect(html).toContain("将随游戏一并移入隔离区的游戏内存档");
    expect(html).toContain("D:/GameData");
    expect(html).toContain("（隐藏目录）");
    expect(html).toContain("确认卸载");
    expect(html).toContain('type="checkbox"');
  });

  it("隔离区恢复与过期清理沿用同一确认框，文案写清动作和后果", () => {
    const plan = {
      plan_id: "q1", items: [{ path: "extracted/.quarantine/2026-12-22/a.txt", size: 1024, zone: "downloads" as const }],
      total_bytes: 1024, detail: "恢复到原位置",
    };
    const restore = render(<SafetyConfirmModal kind="restore" scope={plan} onConfirm={vi.fn()} onClose={vi.fn()} />);
    expect(restore).toContain("不会覆盖");
    expect(restore).toContain("恢复到原位置");
    expect(restore).toContain("确认恢复");
    expect(restore).toContain('type="checkbox"');
    const purge = render(<SafetyConfirmModal kind="purge" scope={plan} onConfirm={vi.fn()} onClose={vi.fn()} />);
    expect(purge).toContain("无法恢复");
    expect(purge).toContain("确认永久删除");
    expect(purge).toContain("同意永久删除");
    const empty = render(<SafetyConfirmModal kind="purge" scope={{ ...plan, items: [] }} onConfirm={vi.fn()} onClose={vi.fn()} />);
    expect(empty).toContain("没有可处理的文件");
    expect(empty).not.toContain('type="checkbox"');
  });

  it("细节默认折叠且仅转义文本；四步演示不提供执行入口或成功标志", () => {
    const tool = render(<ToolCallLine summary="已读取计划" details={["两项", "<b>范围</b>"]} />);
    expect(tool).toContain("<details");
    expect(tool).not.toMatch(/ open|<b>/);
    expect(tool).toContain("&lt;b&gt;");
    const tracker = render(<FourStepWriteTracker />);
    expect(tracker).toMatch(/演示.*备份.*写入.*SHA256 校验.*失败回滚/);
    expect(tracker).not.toMatch(/<button|done|已完成/);
  });

  it("空态只提供已绑定的动作，骨架默认不打扰读屏", () => {
    const empty = { title: "暂未登记", description: "可以扫描工作区", actionLabel: "扫描" };
    expect(render(<FriendlyEmptyState {...empty} />)).not.toContain("<button");
    expect(render(<FriendlyEmptyState {...empty} onAction={vi.fn()} />)).toContain("<button");
    expect(render(<Skeleton />)).toContain('aria-hidden="true"');
    expect(render(<Skeleton label="正在连接" />)).toContain('role="status"');
  });

  it("体检报告：硬伤排在警告前，没事的折叠，没有执行入口", () => {
    const check = (id: string, severity: "error" | "warning" | "ok", title: string) =>
      ({ id, severity, title, message: `${title}的说明`, suggestion: "", evidence: {}, verified: true });
    const report: PrelaunchReport = {
      game: "games/示例", game_dir: "games/示例", checked_path: "/ws/games/示例", path_basis: "actual",
      engine: "unknown", main_exe: "Game.exe", bits: null, arch: null, overall: "error", summary: "有 1 项硬伤",
      counts: { ok: 1, info: 0, warning: 1, error: 1 }, blockers: ["a"],
      checks: [check("c", "ok", "没事的项"), check("w", "warning", "警告项"), check("a", "error", "硬伤项")],
      manual_checks: [{ title: "杀软隔离", detail: "静态检查看不到" }], read_only: true,
    };
    const html = render(<PrelaunchReportView report={report} />);
    expect(html.indexOf("硬伤项")).toBeLessThan(html.indexOf("警告项"));
    expect(html.indexOf("警告项")).toBeLessThan(html.indexOf("没事的项"));
    expect(html).toContain("没事的 1 项");
    expect(html).toContain("要真机确认的 1 项");
    expect(html).toContain('data-state="blocked"');
    expect(html).toContain('data-state="needs_you"');
    expect(html).not.toMatch(/<button|data-state="working"/);
    expect(render(<PrelaunchReportView report={report} onClose={vi.fn()} />)).toContain("关闭体检");
  });
});

describe("任务中心抽屉", () => {
  const base = {
    id: "1", kind: "extract", label: "解压任务", progress: null, message: "", result: null, error: null,
    created_at: 1, updated_at: 1,
  };
  it("运行中给取消、结束的任务给重试；已请求取消只显示状态，完成的没有入口", () => {
    const running = { ...base, status: "running" } as Job;
    const requested = { ...running, id: "4", cancel_requested: true } as Job;
    const failed = { ...base, id: "2", status: "failed" } as Job;
    const cancelled = { ...base, id: "5", status: "cancelled" } as Job;
    const done = { ...base, id: "3", status: "done" } as Job;
    const html = render(
      <Tasks jobs={[running, requested, failed, cancelled, done]} onChange={vi.fn()} privacy={false} total={5} />,
    );
    expect(html.match(/取消任务/g)).toHaveLength(1);
    expect(html.match(/>重试</g)).toHaveLength(2); // 失败和已取消各一个
    expect(html).toContain("正在取消");
    expect(html).toContain("已取消");
    expect(html).toContain("已结束");
    expect(html).toContain("解压 · ");
    expect(html).toContain("共 5 条任务记录");
    expect(html).not.toContain("解压密码");
  });
  it("等密码的解压任务重试时才出现密码框；隐私模式看不清对象，不给取消和重试", () => {
    const locked = {
      ...base, status: "failed", error: { code: "password_required", message: "内部事件文本" },
    } as Job;
    expect(render(<Tasks jobs={[locked]} onChange={vi.fn()} privacy={false} />)).toContain("解压密码");
    const hidden = render(<Tasks jobs={[locked, { ...base, status: "running" } as Job]} onChange={vi.fn()} privacy />);
    expect(hidden).not.toContain("取消任务");
    expect(hidden).not.toMatch(/>重试<\/button>/); // 提示语里的「重试」二字不算入口
    expect(hidden).toContain("退出后再取消或重试");
  });
  it("游戏详情有资料编辑入口，表单默认收起，不预填进 DOM 之外的状态", () => {
    const game = {
      name: "demo", path: "games/demo", title: null, maker: null, release_date: null, tags: [], memo: null,
      exists: true, size_bytes: 1, version: null, save_path: null,
      cover: { source: "placeholder", path: null, data_url: null, format: null, width: null, height: null, aspect_ratio: null, size_bytes: null },
    } as unknown as Game;
    const html = render(<GameDetails game={game} onManage={vi.fn()} />);
    expect(html).toContain("编辑资料");
    expect(html).not.toContain("保存资料");
  });
  it("一键启动：默认只有入口，不直接亮确认按钮", () => {
    const game = {
      name: "demo", path: "games/demo", title: null, maker: null, release_date: null, tags: [], memo: null,
      exists: true, size_bytes: 1, version: null, save_path: null,
      cover: { source: "placeholder", path: null, data_url: null, format: null, width: null, height: null, aspect_ratio: null, size_bytes: null },
    } as unknown as Game;
    const html = render(<GameDetails game={game} onManage={vi.fn()} />);
    expect(html).toContain("启动游戏");
    expect(html).not.toContain("确认启动");
    expect(html).not.toContain("启动计划");
  });
  it("VNDB 匹配与补丁检查默认只有入口，结果面板和表单不预展开", () => {
    const game = {
      name: "demo", path: "games/demo", title: null, maker: null, release_date: null, tags: [], memo: null,
      exists: true, size_bytes: 1, version: null, save_path: null,
      cover: { source: "placeholder", path: null, data_url: null, format: null, width: null, height: null, aspect_ratio: null, size_bytes: null },
    } as unknown as Game;
    const html = render(<GameDetails game={game} onManage={vi.fn()} />);
    expect(html).toContain("匹配 VNDB");
    expect(html).toContain("补丁兼容检查");
    expect(html).not.toContain("在 VNDB 打开");
    expect(html).not.toContain("本体发行版");
    expect(html).not.toContain("检查兼容");
  });
});
