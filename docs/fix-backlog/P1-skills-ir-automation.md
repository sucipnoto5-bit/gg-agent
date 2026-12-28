# P1：技能层、翻译 IR 与验收自动化

> 目标：把已就绪的工具面编排成可复用的任务剧本，把一次性翻译变成可续跑、可审校的项目，把人工真机验收变成脚本。

---

## P1-1：落地 `skills/` 技能剧本包

**主责**：`agent` 编排 + 文档 ｜ **优先级**：P1 ｜ **依赖**：19 个 MCP 工具（已就绪）

### 当前状态
- `src/gg_agent/agent/mcp_server.py` 已暴露 19 个工具（第 38-403 行 `_TOOL_SPECS`），含中英描述、逐参数 `description`、MCP 标准注解（`readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`）。
- `src/gg_agent/agent/mcp_registry.py:33-53` 仅有 1 个内置 MCP server（`gg-agent`），`mcp_extra.py` 提供 fetch/fs 两个自研轻量工具；ACP 内核可插拔 6 个（codex/claude/gemini/dsh/codebuddy/atomcode）。
- `docs/architecture.md:125`「Claude Code 风格 Agent loop + 自定义 skills 体系」与 `docs/git-workflow.md:195` `gg-agent-skills` 均为规划，仓库**没有 `skills/` 目录或任何 `SKILL.md`**。
- `docs/reference-projects.md:99` 重点参考 ATT 的 `skills/translate-with-att/SKILL.md`（AGPL-3.0，只参考设计，不抄代码）。

### 缺口
1. Agent 面对 19 个工具缺少「什么场景按什么顺序调、何时停下去问用户」的剧本，完全依赖内核模型自由发挥。
2. 确认门、四区工作区、存档保护等规则散落在代码与文档，没有随任务下发给内核的标准化入口。
3. 开发者无法为每个业务域独立演化提示词与工具组合。

### 实现方案
1. 新建 `skills/` 目录（MIT，自研，不引入 ATT 代码），按域提供 `SKILL.md`：

| 技能文件 | 覆盖范围 | 强制调用的工具序列 |
|---|---|---|
| `skills/translate-with-gga/SKILL.md` | 侦察→规则→译→审→验收 | `translate_status` → `localize_preview` / `unity_localize_preview` → 内置翻译层或外部译文 → `localize_apply` / `unity_localize_apply` → 复核占位符与字数 |
| `skills/archive-to-library/SKILL.md` | 贴链接到入库 | `download_plan` → 用户确认 → `download_execute` → `extract_plan` → 确认 → `extract_execute` → `deploy_plan` → 确认 → `deploy_execute` → 启动前体检 |
| `skills/safe-cleanup/SKILL.md` | 清理与卸载 | `cleanup_plan` / `quarantine_list` → 用户确认 → `cleanup_execute`（只进隔离区，存档在删除面必拒） |
| `skills/save-inspect/SKILL.md` | 存档只读检查与备份 | `save_locations` → `save_inspect`（P0-3）→ `save_backup`（三段式） |

2. 每份 `SKILL.md` 固定结构：`name`、`description`（触发条件）、`prerequisites`、`workflow`（有序步骤 + 每步工具名与参数示例）、`safety_rules`（确认门/零真删/凭证不入对话）、`failure_modes`（人话提示与降级路径）、`acceptance`（完成判据）。
3. 入口接线：由 `src/gg_agent/agent/acp.py` 在 `session/new` 后、首条 prompt 前，按当前工作区加载已启用技能，经 ACP `session/prompt` 的上下文前缀注入（复用 `build_handoff_prompt` 的包装方式，不新增侧车 HTTP 端点）；或作为 MCP resource 暴露并在 `docs/agent-integration.md` 说明启用条件。
4. 设置页（`frontend/src/shell/McpPanel.tsx`）增加技能列表开关，复用 `ExperimentalSection` 与 `localStorage` 记忆；后端开关跟随 `.gg-agent/mcp.json` 或同级 `.gg-agent/skills.json`，不得把技能内容写进游戏目录。
5. 明确边界：**技能只编排，不赋权**；技能不得绕过 `confirmation_token` 与 `core.safety`。

### 验收标准
- 4 份 `SKILL.md` 均存在且通过结构校验（脚本或 pytest 检查必需段与引用的工具名都存在于 `_TOOL_SPECS`）。
- ACP 会话启动后，模型可见技能内容；用 `tests/agent/mock_acp_agent.py` 断言首条 prompt 携带技能文本且不含明文凭证。
- 任一技能的执行路径中，破坏性工具调用前必须经过对应 `*_plan` + `confirmation_token`。
- `docs/agent-integration.md` 与 `docs/git-workflow.md` 同步技能目录说明。

---

## P1-2：翻译 IR 持久化、批量翻译与审校

**主责**：`m3_translator` + 前端 ｜ **优先级**：P1 ｜ **依赖**：P0-2

### 当前状态
- `src/gg_agent/core/db.py:97-119` 已建 `translate_projects(id, game_id, route, engine_detected, status, progress, created_at)` 与 `translate_units(id, project_id, scope, group_ordinal, unit_ordinal, src_text, tgt_text, review_flags)`，含唯一约束索引 `idx_units_project`；`tests/core/test_db.py:95-105` 只测了唯一约束。
- **两张表无任何业务代码读写**；`TranslatorService` 目前只做单句翻译 + `translate_cache` 原文哈希缓存，无项目、无批量、无审校。
- `renpy_patch.py` 与 `unity_localization.py` 的预览/写回均是一次性 `translations` 字典，靠 MCP 工具调用方自己保存。

### 缺口
1. 翻译中途断电/换模型后无法续跑，已译条目与未译条目无持久化。
2. 无 `review_flags`（占位符损坏、长度警告、未翻、术语冲突）落库，AI 机翻无法标「待校对」。
3. 前端「翻译工坊」只有来源开关、后端配置与悬浮窗，没有项目/条目级审校界面。

### 实现方案
1. 新增 `src/gg_agent/m3_translator/project_store.py`（薄 SQLite 层，复用 `core.db.connect` 的单连接复用与串行锁）：
   - `create_project(game_id, route, engine_detected)` / `get_project(id)` / `list_projects()`；
   - `upsert_units(project_id, units: list[dict])`：按 `scope/group_ordinal/unit_ordinal` 幂等写入原文，已存在译文不覆盖；
   - `save_translations(project_id, translations: dict[str, str], backend: str)`：写 `tgt_text` 与 `review_flags`；
   - `pending_units(project_id, limit)`：查 `tgt_text IS NULL` 或 `review_flags` 含 `needs_review` 的条目；
   - `update_progress(project_id)`：按已译/总数更新 `status` 与 `progress`。
2. `review_flags` 规则落 `m3_translator/review.py`：
   - 占位符集合不一致（复用 `unity_localization.validate_text` 的 `_PLACEHOLDER` / `_TAG` 口径，抽到公共模块）；
   - 译文长度超过原文 2 倍或低于 0.3 倍（按语种调优）；
   - 命中 `translate_glossary` 的源词未按目标译法出现；
   - 后端 `attempts` 带 `ignored` 时标 `context_or_glossary_ignored`。
3. 批量翻译编排：复用 `TranslatorService.translate()`（锁外网络请求已修），逐批（默认 20 条）调用并写库；支持 `cancel`（`core.cancel` 协作式取消），中断后 `status='interrupted'` 可续跑；`progress` 经 SSE `publish_event("translate_project", ...)` 推送。
4. 侧车端点：`GET/POST /api/translate/projects`、`GET /api/translate/projects/<id>/units`、`POST /api/translate/projects/<id>/run`、`POST /api/translate/projects/<id>/review`；在 `docs/sidecar-api.md` 补齐契约。
5. 前端在「翻译工坊」增加项目列表 + 原文/译文/标记三栏审校，支持编辑译文并回写 `review_flags`；保留 `TranslateOverlay` 不受影响。

### 验收标准
- `tests/m3_translator/test_project_store.py`：幂等 upsert、续跑不覆盖已译、唯一约束冲突处理、进度计算。
- `tests/m3_translator/test_review.py`：占位符损坏/长度异常/术语冲突三类 flag 的确定性判定。
- `tests/test_translate_projects_api.py`：建项目 → 导入 20 条 → 翻译中断 → 续跑 → 审校改译 → 进度 1.0。
- 前端新增组件测试 + `npm run typecheck` / `npm run lint` / `npm run build` 通过。

---

## P1-3：真机验收自动化（验收效率第一瓶颈）

**主责**：测试 + CI ｜ **优先级**：P1 ｜ **依赖**：无

### 当前状态
- `docs/efficiency-research.md:24-30` 明确「GUI 真机交互链路未自动化」是当前第一瓶颈，Luna HOOK 选进程、游戏对话推进仍人工。
- `scripts/full_chain_test.py` 是**硬编码样例**：`Workspace("E:/gg-tools/ws-selftest")`、固定压缩包名 `给我记住！厕所的花子.zip`、10 秒 `time.sleep` 后 `terminate`，不可参数化、不产结构化结果。
- `scripts/luna_realgame_test.py` 已具探活 + WS 采集部分；`tests/fixtures/make_fixtures.py` 已有合成样本生成器。
- CI 目前只有 `windows-latest`（`docs/efficiency-research.md:48` 提双平台矩阵待做）。

### 缺口
1. 换工作区/样本要改脚本源码，无法复跑 #40 验收清单。
2. 无结构化报告（每步耗时、产物哈希、失败码），无法对比回归。
3. Luna HOOK 判定虽有 `assess_hook()`（`luna_ws.py:133-165`），但未接入自动验收脚本。

### 实现方案
1. 把 `scripts/full_chain_test.py` 改为 CLI（argparse）：`--workspace`、`--archive`、`--game-name`、`--skip-launch`、`--report <json>`、`--timeout`；每步写 `{"stage", "ok", "elapsed_ms", "detail", "artifacts"}` 到报告文件，任一阶段失败退出码非 0 并写明阶段名。
2. 复用 `tests/fixtures/make_fixtures.py` 生成可重复样例（合成 zip/加密包/分卷/CP932 文件名），不依赖个人机器上的特定游戏文件；真实游戏样本通过参数显式传入，不进仓库。
3. 接入 `LunaWsConsumer` + `assess_hook()`：启动后 15s 窗口内自动判定 `hook_ok` / `hook_silent` / `service_off`，输出降级建议；HOOK 选进程仍保留人工边界，但脚本给出明确提示与下一步。
4. `Tauri` 构建接入 `Swatinem/rust-cache`；CI 增双平台矩阵（windows-latest + ubuntu-latest，GUI 真机项在 Linux 标 skip 而非假绿）。
5. 验收脚本加入 `docs/agent-handoff-testing.md` 与 `docs/efficiency-research.md` 的「验收提效清单」对照。

### 验收标准
- 用合成样例在干净临时工作区跑 `python scripts/full_chain_test.py --workspace <tmp> --archive <fixture> --report <json>`，全程 0 人工输入、退出码 0、报告含 4 阶段记录与产物 SHA256。
- 故意传损坏包/缺卷/错误密码时，脚本在对应阶段失败并给出人话原因，不误报成功。
- CI 双平台矩阵跑通；`Tauri` 缓存命中可见。
