import { renderToStaticMarkup as render } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { AgentWorkspace, useAgentSession } from "../src/shell/AgentWorkspace";
import { KernelInstallModal } from "../src/shell/KernelInstallModal";
import type { KernelProbeState } from "../src/shell/model";
import type { AgentKernel } from "../src/types/api";

const kernel: AgentKernel = {
  id: "claude",
  title: "Claude Code",
  command: ["claude-agent-acp"],
  available: false,
  path: null,
  install_hint: "npm install -g @agentclientprotocol/claude-agent-acp（并登录 Claude Code）",
  install: [["npm", "install", "-g", "@agentclientprotocol/claude-agent-acp"]],
  login: {
    kind: "browser",
    command: ["claude", "auth", "login"],
    hint: "会打开浏览器完成 Anthropic 登录；登录完成后自动继续。",
  },
};

function Workspace({ kernels, error, checking }: KernelProbeState) {
  const session = useAgentSession();
  return <AgentWorkspace jobs={[]} onJob={() => undefined} visible
    session={{ ...session, kernels, probeError: error, checkingKernels: checking }} />;
}

describe("内核探测提示", () => {
  it("超时和离线均不显示安装引导或无限检测，提供只读重试", () => {
    for (const error of ["timeout", "offline"] as const) {
      const html = render(<Workspace kernels={null} error={error} checking={false} />);
      expect(html).toContain(error === "timeout" ? "内核检测超时" : "未连接到本地服务");
      expect(html).toContain("不会安装内核、登录账号、创建会话或修改配置");
      expect(html).toContain('<button type="button">重试检测</button>');
      expect(html).not.toContain("正在检测 Agent 内核");
      expect(html).not.toContain("未检测到可用内核");
      expect(html).not.toContain("还没接入 AI 模型");
    }
  });

  it("重试期间保留下拉并禁用按钮；成功后清除超时和旧清单提示", () => {
    const kernels = { kernels: [{ ...kernel, available: true }], available: true, fallback: null };
    const retry = render(<Workspace kernels={kernels} error="timeout" checking />);
    expect(retry).toContain("已保留上次检测的清单");
    expect(retry).toContain("上次检测：Claude Code");
    expect(retry).toContain('aria-label="选择 Agent 内核"');
    expect(retry).toContain('<button type="button" disabled="">检测中…</button>');
    const success = render(<Workspace kernels={kernels} error={null} checking={false} />);
    expect(success).toContain("当前连接：Claude Code");
    expect(success).not.toContain("内核检测超时");
    expect(success).not.toContain("上次检测");
  });

  it("确实没检测到可用内核才显示安装引导", () => {
    const kernels = { kernels: [kernel], available: false, fallback: null };
    const html = render(<Workspace kernels={kernels} error={null} checking={false} />);
    expect(html).toContain("未检测到可用内核");
    expect(html).toContain(kernel.install_hint);
    expect(html).not.toContain("内核检测超时");
    expect(html).not.toContain("未连接到本地服务");
    expect(html).not.toContain("正在检测 Agent 内核");
  });
});

describe("未安装内核的安装弹窗", () => {
  it("确认态：说明要执行的命令与登录方式，有自动安装与取消", () => {
    const html = render(
      <KernelInstallModal kernel={kernel} onClose={() => undefined} onConnected={() => undefined} />,
    );
    expect(html).toContain("安装并连接 Claude Code");
    expect(html).toContain("是否自动安装并连接 Claude Code？");
    expect(html).toContain("npm install -g @agentclientprotocol/claude-agent-acp");
    expect(html).toContain("自动安装并连接");
    expect(html).toContain("取消");
    expect(html).toContain('aria-modal="true"');
  });

  it("没有一键安装命令时只给检查连接", () => {
    const manual: AgentKernel = {
      ...kernel,
      id: "atomcode",
      title: "AtomCode",
      install: [],
      install_hint: "安装 AtomCode CLI 后运行 atomcode login 登录",
    };
    const html = render(
      <KernelInstallModal kernel={manual} onClose={() => undefined} onConnected={() => undefined} />,
    );
    expect(html).toContain("检查连接");
    expect(html).not.toContain(">自动安装并连接</button>");
    expect(html).toContain("安装 AtomCode CLI 后运行 atomcode login 登录");
  });
});
