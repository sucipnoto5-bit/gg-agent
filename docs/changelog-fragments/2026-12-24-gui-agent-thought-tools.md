### Added
- Agent 对话显示内核的思考过程、工具调用与上下文用量（补全 #141 的显面）：
  - 从同一路 ACP `session/update` 事件累积 `agent_thought_chunk`、
    `tool_call` / `tool_call_update`、`usage_update`、`agent_message_chunk`；
    SSE 断线走轮询补齐时同样生效，未知更新忽略不打断文本流。
  - 思考折成「思考过程」`<details>`；工具调用逐条列名与状态
    （`mcp__gg-agent__library_games` 显示为 `gg-agent · library_games`，
    状态 pending/进行中/已完成/失败）；末尾一行「上下文用量 x / y」。
  - 新增 `applyAgentUpdate` / `emptyAgentStream` / `agentToolName` /
    `agentToolStatusLabel` / `agentUsageLine` 纯函数与逐项测试。

### Changed
- DESIGN_SYSTEM「Agent 与后台任务」补思考/工具/用量说明，新增预览图
  `docs/ui/agent-thought-tools.jpg`。
