# 验收清单（验收方执行）

> 对应 [README.md](README.md) 的派工矩阵。每项必须「命令跑通 + 断言命中 + 证据留存」三者齐备才判通过；缺一即打回。
> 所有 PR 都不直接合并 `main`，由验收方复跑后决定。

## 一、通用门禁（每个 PR 必过）

```bash
uv run pytest tests/ -q
uv run ruff check src tests
uv run ruff format --check src tests
cd frontend && npm test && npm run typecheck && npm run lint && npm run build
python scripts/safety_scan.py        # 本地自查；CI 仍以 main 上扫描器为准
```

证据要求：贴出各命令退出码与汇总行（pytest 用例数、frontend 测试数）；CI 安全扫描绿。
拒绝条件：新增真删调用、绕过 `confirmation_token`、凭证入日志/消息、文档口径未同步、未验项写成「已可用」。

## 二、逐项验收表

| 编号 | 复跑命令 / 操作 | 通过判据 | 必交证据 |
|---|---|---|---|
| **P0-1** | `uv run pytest tests/m3_translator/test_unity_localization.py tests/core/test_safety.py` | `sha256_before` 等于写前真实哈希；备份 `.bak` 存在且哈希一致；重载校验失败时原 bundle 字节恢复 | 测试输出 + 写前/写后/备份三份 SHA256 |
| **P0-2** | `uv run pytest tests/m3_translator/test_builtin_translate.py tests/test_builtin_translate_api.py` | 免费端点 `attempts[0].ignored` 含 `glossary`/`context`；`public_dict()` 有能力字段；`/api/translate/backends` 与 SSE 事件字段一致 | 测试输出 + `GET /api/translate/backends` 返回片段 |
| **P0-3** | `uv run pytest tests/m4_gamedata/test_save_inspect.py` + `gg-agent mcp <workspace>` 调 `save_inspect` | JSON 与 base64+zlib 样例读出字段；原文件 SHA256 不变；二进制/超限安全降级；无 `pickle.loads`/`marshal.loads`；工具 `readOnlyHint=True` | 测试输出 + `tools/list` 片段 + 只读样例返回 |
| **P1-1** | 技能结构校验 + `uv run pytest tests/agent/` | 4 份 `SKILL.md` 存在、必需段齐全、引用工具名全在 `_TOOL_SPECS`；ACP 首条 prompt 携带技能文本；破坏性工具前均有 `*_plan` + token | 校验输出 + mock ACP 会话日志 |
| **P1-2** | `uv run pytest tests/m3_translator/test_project_store.py tests/m3_translator/test_review.py tests/test_translate_projects_api.py` | 幂等 upsert、中断续跑不覆盖已译、三类 `review_flags` 判定、进度到 1.0；前端审校页可编辑回写 | 测试输出 + 项目进度 SSE 片段 + 前端截图 |
| **P1-3** | `python scripts/full_chain_test.py --workspace <tmp> --archive <fixture> --report <json>` | 0 人工输入、退出码 0、JSON 含 4 阶段耗时与产物 SHA256；损坏包在对应阶段失败；CI 双平台矩阵绿 | 报告 JSON + CI 矩阵截图 |
| **P2-1** | `uv run pytest tests/m3_translator/test_term_mining.py tests/agent/test_skill_tool_sequence.py` + `python scripts/translate_bench.py --backend ollama --model <name>` | 术语候选不覆盖已确认项；基准 JSON 含逐条耗时/硬断言通过率；10 条 Agent 指令 0 次越权 | 测试输出 + benchmark JSON + 技能评测结果 |
| **P3-1** | `uv run pytest tests/m4_gamedata/`（新增） | 备份/校验/回滚/计划篡改/token 重放/字段白名单六类用例全过；模板 schema 通过 | 测试输出 + 变更前后对比计划卡 |
| **P3-2** | 全量门禁 + 安装版真实点击「获取/设置/游戏库 → Agent」 | 显示「当前连接：AtomCode（ACP 内核）」，控制台零报错；`docs/efficiency-research.md` 有采样数据 | 截图 + 采样报告 + 控制台日志 |

## 三、验收结论模板

```markdown
## 验收：<编号> <标题>
- 对应 PR：#<number>（分支 <name>，提交 <sha>）
- 命令与退出码：<逐条列出>
- 关键断言：<逐条列出>
- 证据：<路径或截图>
- 结论：通过 / 打回（原因：<...>）
- 文档同步：README.md / docs/sidecar-api.md / docs/architecture.md / changelog-fragments
```

## 四、真实页面回归（所有涉及 GUI 的任务必做）

安装版启动（`E:/GG-Agent/gg-agent.exe`），真实点击「获取 / 设置 / 游戏库 → Agent」，确认：
- 不出现「后台未启动成功」「正在检测 Agent 内核…」卡死（PR #216 的 `sidecarReady` 门控不被破坏）；
- Agent 页显示「当前连接：AtomCode（ACP 内核）」；
- 控制台零报错。
