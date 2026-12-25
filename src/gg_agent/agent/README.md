# GG-Agent Agent 编排层

## 职责

整个产品的"大脑"：任务规划、路线决策、用户确认、操作日志、安全护栏调度。

- 任务规划：把用户意图（"帮我汉化这个/game"）分解为模块调用序列
- 路线决策：M3 的引擎检测→翻译路线选择；M1 的直链/转存模式选择
- 用户确认：所有破坏性操作（删除/修改/覆盖）必须经用户确认
- 操作日志：所有模块动作落 core.oplog，可审计可撤销

## 设计原则

Agent 只做编排和决策，**不亲自实现任何底层能力**——解压调 7-Zip，翻译调 Ollama/ATT，
下载调 aria2/Playwright，修改调 CE 封装。Agent 的价值在"知道该调什么、按什么顺序调、
什么时候停下来问用户"。
## ACP 可插拔内核（issue #56）

不自研 LLM loop。gg-agent 做 ACP（Agent Client Protocol）客户端，
插拔用户本机已装的内核，工作方式类似 Claude Code / Codex：

- 内核发现：`codex-acp`（@agentclientprotocol/codex-acp）、
  `claude-agent-acp`（@agentclientprotocol/claude-agent-acp）、
  `gemini --acp`、`dsh --profile acp`（DeepSeek Harness 自带的标准
  ACP v1 服务端，npm `@deepseek-ai/dsh`）；`GG_AGENT_ACP_KERNEL` 指定优先，
  `GG_AGENT_ACP_CMD` 自定义命令。没装任何内核时明说并降级
  确定性流水线（本地指令），不假装有模型。
- 工具经 MCP 暴露给内核（`session/new` 的 mcpServers 指向
  `gg-agent mcp <workspace>`）；cleanup 仍是计划+已确认计划。
- 卸载残留排查：`uninstall_scan`（规则+手动候选）与 `uninstall_inspect`
  （只看候选目录顶层结构）都是只读工具；侧车 `/api/uninstall/ai-plan`
  用临时只读会话（`mcp --read-only`、拒绝 fs 写入、权限只放行白名单只读工具）
  让 AI 给出候选，结果仍须用户确认后走卸载计划/隔离区，AI 不能直接删除。
- 权限不自批：`session/request_permission` 转前端权限卡片，
  用户批准/拒绝；fs 读写限工作区内，不开放 terminal。
- 侧车端点：`GET /api/agent/kernels`、`POST /api/agent/sessions`、
  `POST /api/agent/sessions/{id}/prompt|permission|cancel|close`、
  `GET /api/agent/sessions/{id}?after_seq=`；流式更新经 `/events`
  SSE 广播 `kind=agent`，事件带序号可补齐。会话只存内存不落盘。
