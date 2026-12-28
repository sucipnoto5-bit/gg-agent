# GG-Agent 修复派工包（Fix Backlog）

> 基线：`main` = `0359cad`，本地 PR #216（`fix/tauri-sidecar-init-race`，`d6e48f8`，未合并）。
> 用途：按模块派给对应开发者修复；完成后由验收方按 [ACCEPTANCE.md](ACCEPTANCE.md) 逐项验收。
> 口径：所有位置与行为以**实际代码**为准，文档与代码冲突处在本包内显式标出。

## 目录

| 文件 | 内容 | 建议接手人 |
|---|---|---|
| [README.md](README.md) | 工作流全景、派工矩阵、通用红线与验收流程 | 所有人 |
| [P0-correctness-safety.md](P0-correctness-safety.md) | P0-1 Unity 写回护栏 / P0-2 翻译后端一致性 / P0-3 存档只读解析 | 后端（M3 / M4）+ 安全护栏 |
| [P1-skills-ir-automation.md](P1-skills-ir-automation.md) | P1-1 技能包 / P1-2 翻译 IR 与审校 / P1-3 真机验收自动化 | Agent 编排 + 前端 + 测试 |
| [P2-model-quality.md](P2-model-quality.md) | P2 术语自动挖掘与模型质量基准 | M3 翻译 + 评测 |
| [P3-m4-architecture.md](P3-m4-architecture.md) | P3 M4 内存/存档写入 + 架构增量优化 | M4 + 架构 |
| [ACCEPTANCE.md](ACCEPTANCE.md) | 逐项验收命令、断言、证据要求、拒绝条件 | 验收方 |

## 一、整体工作流与三环节定位

`贴入分享文案 → [M1 下载] → M2 魔数认包/嵌套解压/密码库 → M5 入库登记与启动前体检 → M3 翻译接线 → M5 安全清理/隔离区`。
外部由 ACP 内核 + 19 个 MCP 工具驱动；破坏性动作统一「计划卡 → 本地一次性确认 token → 执行」两段门。

- **下载环节**：仅作为 M1 入口，把资源落到 `downloads/` 四区供 M2 消费；三通道已在前序验收，本包不展开。
- **翻译（M3）**：内置轻量翻译层 + Luna WS 原文消费 + 剪贴板 + 悬浮窗 + 离线补丁写回已接通；IR 表空置、免费后端不一致、真机 HOOK 未验。
- **中途数据修改**：指 M4 运行时内存修改（**零实现**）；流程中途的静态写回（Ren'Py / Unity Localization / XUnity）已有部分实现，其中 Unity 写回有护栏与哈希缺陷。
- **存档数据修改（M4）**：仅多位置探测 + zip 备份打包 + 三段式恢复；**内容只读解析与字段级写入均未实现**。

## 二、派工矩阵（按优先级）

| 编号 | 任务 | 优先级 | 主责模块 | 依赖 | 阻塞级别 |
|---|---|---|---|---|---|
| P0-1 | Unity Localization 写回接入 `guarded_write` + 修复写前哈希 | P0 | `m3_translator` / `core.safety` | 无 | 写回会破坏原 bundle 且不可回滚 |
| P0-2 | 翻译免费后端术语表/上下文一致性 | P0 | `m3_translator` / `server.py` | 无 | 用户术语表失效、译名漂移 |
| P0-3 | 存档只读解析（.es3 / RPG Maker JSON 系） | P0 | `m4_gamedata` / `m5_library` | 无 | ADR-0002 决策三承诺的 MVP 边界未交付 |
| P1-1 | `skills/` 技能剧本包 | P1 | `agent` | 19 MCP 工具（已就绪） | 无技能层，Agent 靠模型自由发挥 |
| P1-2 | 翻译 IR 持久化 + 批量翻译 + 审校 | P1 | `m3_translator` / 前端 | P0-2 | 翻译项目不可续跑、不可审校 |
| P1-3 | 真机验收自动化（全链路脚本参数化） | P1 | 测试 / CI | 无 | 验收效率第一瓶颈 |
| P2-1 | 术语自动挖掘 + 模型质量基准与路由 | P2 | `m3_translator` | P1-2 | 机翻质量不可量化 |
| P3-1 | M4 内存修改 + 存档字段级写入 + 模板库 | P3 | `m4_gamedata` | P0-3 | 阶段 4 范围 |
| P3-2 | 架构增量优化（基于真机采样） | P3 | 架构 / 侧车 | P1-3 | 维持现架构，不提前重写 |

## 三、通用红线（所有任务必须遵守）

1. **零真删**：清理/卸载一律移入自建隔离区（`core.safety.recycle`），禁止 `unlink`/`os.remove`/`shutil.rmtree` 真删；CI `safety_scan` 会拦。
2. **写入四步**：任何覆盖写必须「写前备份 → 原子写入 → SHA256 校验 → 失败回滚」，走 `core.safety.guarded_write` / `rollback`。
3. **确认门**：破坏性操作只有「出计划」与「执行已确认计划」两条路；确认 token 本地生成、一次性、绑定计划哈希；外部 Agent 不得绕过。
4. **凭证卫生**：网盘登录态/解压密码/API key 只加密落本机，不进日志、任务记录、SSE 事件、错误消息；不要在本包任何文件里写明文凭证。
5. **不夸大验收**：未真机验证的项标「未验」，不得写入 README「已可用」；GPL/AGPL 组件一律外部进程调用或只连本地实例。
6. **文档口径同步**：改完成后同步 `README.md` 功能矩阵、`docs/sidecar-api.md`、`docs/architecture.md`、对应 `docs/changelog-fragments/`。

## 四、提交与验收流程

```
开发者：按任务文档实现 + 补测试 + 跑全量门禁 → 提 PR（不直接合并 main）
验收方：按 ACCEPTANCE.md 逐项复跑命令、核对证据 → 通过才合并
```

全量门禁（在仓库根执行）：

```bash
uv run pytest tests/ -q
uv run ruff check src tests
uv run ruff format --check src tests
cd frontend && npm test && npm run typecheck && npm run lint && npm run build
```

> 安全扫描由 CI 从 `main` 取扫描器执行，PR 不得自改绿；本地可先跑 `python scripts/safety_scan.py` 自查。
