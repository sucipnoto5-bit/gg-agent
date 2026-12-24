### Added
- DeepSeek Harness（DSH）接入为第四个 ACP 内核（issue #114）：内核发现
  认 `dsh --profile acp`（DSH 自带的标准 ACP v1 服务端，npm
  `@deepseek-ai/dsh`），与 codex-acp / claude-agent-acp / gemini 同一套
  流程；建会话时 GGA 的 `gg-agent` MCP 声明照常挂上。
- `docs/agent-integration.md`：Agent 接入体系（ACP 内核 + MCP 工具 +
  权限卡）与 DSH 的两条接入路线（GGA 调 DSH / DSH 挂 GGA 的 MCP）、
  测试就绪清单；附无 key 实测（会话建立成功，prompt 报缺
  `DEEPSEEK_API_KEY`，协议链路全通）。
- `docs/license-audit.md`：issue #114 涉及项目的许可证逐项核对
  （DSH/Hermes Agent/hermes-webui 为 MIT、AionUi 为 Apache-2.0、
  Hermes-CN-Desktop 为 PolyForm Noncommercial 不可复用代码、
  DeepSeek-Windows-App 仅说明页），与 GGA 的使用边界。

### Changed
- `agent/README.md` 内核清单补 `dsh --profile acp`。
