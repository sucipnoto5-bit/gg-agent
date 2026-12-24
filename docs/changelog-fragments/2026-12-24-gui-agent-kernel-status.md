### Added
- Agent 页内核状态与切换（issue #141/#114）：
  - 输入框下方明确显示「当前连接：内核名（ACP 内核）」；本机有多个可用
    内核（codex / claude / gemini / dsh）时给下拉选择，切换会关闭当前
    ACP 会话、下一条消息用新内核建会话，历史消息保留。
  - 未接模型时不再只有一句「本地指令」：输入区上方列出「还没接入 AI
    模型」的下一步——现在能用的固定指令、每个内核的安装命令
    （`install_hint` 原样来自后端，不编路径）、装好后点「新对话」或
    刷新即可。
- 新增 `availableKernels` / `kernelConnectionLabel` / `kernelSetupSteps`
  文案纯函数与逐状态测试。

### Changed
- DESIGN_SYSTEM「Agent 与后台任务」补内核状态说明，新增两张预览图
  （`docs/ui/agent-kernel-status.jpg`、`docs/ui/agent-kernel-guide.jpg`）。
