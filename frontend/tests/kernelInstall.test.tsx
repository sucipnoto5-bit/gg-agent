import { renderToStaticMarkup as render } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { KernelInstallModal } from "../src/shell/KernelInstallModal";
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
