### Added
- ACP 新增两个内置内核适配：腾讯 CodeBuddy（`codebuddy --acp`）与 AtomCode
  （`atomcode acp --no-telemetry`）；模型列表兼容 `models` 与 `configOptions`
  两种返回，AtomCode 切模型自动回退 `session/set_config_option`。
- Agent 窗口支持模型下拉切换（`POST /api/agent/sessions/{id}/model`），CodeBuddy
  触发 429 配额限流时自动切换轻量候选模型并推送 `model_changed`。
- 窗口内换内核支持上下文交接（`handoff`）：前端 `buildKernelHandoff` 汇总已完成
  对话与工具轨迹（默认预算 12000 字、跳过悬挂占位轮、超预算省略最早轮），随新会话
  首轮 prompt 一次性注入；`user` 事件只存干净原话并记 `handoff_chars`。
- 文档 `docs/agent-handoff-testing.md`：换内核交接质量规则、自动化用例索引、
  CodeBuddy ↔ AtomCode 双向界面验收步骤与 API 核验脚本。

### Fixed
- 前端不再吞 `turn_failed` 错误，轮询只在 prompt 已下发且会话非 running/starting
  时收尾；CodeBuddy 子进程过滤 WorkBuddy 宿主注入的内部环境变量。
