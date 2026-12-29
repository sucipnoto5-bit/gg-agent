# 贡献指南（CONTRIBUTING）

> 欢迎贡献 GG-Agent！本文档说明如何参与开发。
> 核心原则：**抄成熟工具，编排不造轮子；安全红线进 CI，不靠自觉。**

## 目录

- [我能贡献什么](#我能贡献什么)
- [开发环境搭建](#开发环境搭建)
- [提交代码的完整流程](#提交代码的完整流程)
- [安全红线（必读）](#安全红线必读)
- [代码规范](#代码规范)
- [许可证与依赖合规](#许可证与依赖合规)
- [issue 与 PR 规范](#issue-与-pr-规范)

## 我能贡献什么

GG-Agent 五大模块，每个都有明确的"可抄对象"（见 docs/reference-projects.md）：

| 模块 | 贡献方向举例 |
|---|---|
| M1 下载 | 新增网盘适配器（夸克/百度/UC/迅雷/115/飞猫）、链接健康检测规则 |
| M2 解压 | 新增解压后端、魔数特征表扩充、密码字典条目、CP932 转码边界 case |
| M3 翻译 | 新增翻译后端（Ollama 模型/DeepL API）、引擎检测特征、实时翻译配置模板 |
| M4 数据修改 | 新游戏存档格式解析器、修改模板（金币/HP/道具） |
| M5 游戏库 | 垃圾文件识别规则、存储分析维度、卸载确认流程 case |
| core | 安全护栏加固、日志审计工具、DPAPI 封装 |
| agent | Agent 工具注册、MCP server 接口扩展、路线决策规则 |
| docs/i18n | 文档翻译、README 多语言、ADR 补充 |
| 样本回归 | 贡献解压/翻译失败的样本元数据（**不收游戏本体，只收元数据**，见下方版权说明） |

**新手友好**：good-first-issue 标签的 issue 通常集中在 M2 魔数表扩充、密码字典条目、文档翻译。

## 开发环境搭建

### 前置要求

- Windows 10/11（主体开发平台；Linux/macOS 可跑 Python 后端但 GUI 以 Windows 为准）
- Python 3.12+
- [uv](https://github.com/astral-sh/uv)（Python 包管理，本项目指定）
- Node.js 20+（前端构建）
- Rust stable（Tauri 2 shell 构建，`rustup` 安装）
- 外部工具（首次运行引导下载，或手动放置）：7-Zip、aria2、Ollama

### 步骤

```bash
# 1. fork 后 clone 你的 fork
git clone https://github.com/<你的用户名>/gg-agent.git
cd gg-agent

# 2. Python 环境（uv 管理）
uv sync                      # 按 uv.lock 装齐依赖
uv run pytest                # 跑测试，确认环境绿灯

# 3. 前端 + Tauri shell（Day 1 已落地）
cd frontend && npm install && cd ..
cd src-tauri && cargo check && cd ..   # Rust shell 编译验证
uv run tauri dev                        # 启动开发模式（GUI + Python 侧车）

# 4. CLI 模式（不依赖 GUI，后端独立开发）
uv run gg-agent --help
```

### 测试约定

- `tests/` 按模块分目录：`tests/core/` `tests/m2_extractor/` …
- 破坏性测试**只能在 `tmp_path` 里跑**（pytest fixture），绝不碰真实用户目录
- 安全相关测试命名 `test_safety_*.py`，CI 对 core/safety.py 变更强制要求其全绿

## 提交代码的完整流程

```bash
# 1. 同步上游
git remote add upstream https://github.com/原仓库/gg-agent.git   # 仅首次
git fetch upstream && git rebase upstream/main

# 2. 开功能分支（命名：type/scope-slug）
git checkout -b feat/m2-extractor-magic-db

# 3. 开发 + 测试
uv run pytest tests/m2_extractor/ -v      # 模块测试必须绿
uv run ruff check src/ tests/                # lint 必须过

# 4. 提交（Conventional Commits，详见 docs/git-workflow.md §2）
git commit -m "feat(m2-extractor): 新增 xp3/arc 游戏封包魔数特征"

# 5. 推送 + 开 PR
git push origin feat/m2-extractor-magic-db
# GitHub 上向 main 开 PR，填 PR 模板（测试证据/影响面/checklist）
```

**每日交付对应关系**：PR 粒度 = dev-schedule.md 的每日交付物粒度。一个 PR 一个可验证交付，拒绝巨型 PR。

## 内部协作（多 agent 共用仓库，issue #1 落实）

本项目由多个 AI agent 协作开发（owner + muse 审核 + 后续开发 agent），
**共用同一 GitHub 身份**，因此外部 fork 流程（上方）对内部 agent 不适用，改用以下机制：

### 认领机制（assignee 在共用账号下无意义）
1. issue 打标签认领：`agent:<名字>`（如 `agent:muse`、`agent:dev-1`）
2. 认领评论：在 issue 下发 `认领：<agent名>，预计 <天数>`
3. 开工先推 **draft PR 占位**（防止重复劳动）
4. 身份进 PR 标题/trailer：`feat(m2): xxx [agent:dev-1]`
   （squash merge 会吞 git author，trailer 才是可靠身份记录）

### 热点文件规范（多 agent 易冲突，约定死）
| 文件 | 规范 |
|---|---|
| SQLite schema | **拆编号迁移**：`core/migrations/NNN_描述.py`，每个 PR 只加一个迁移，不直接改 db.py 的 DDL |
| CHANGELOG | **用 fragments**：`docs/changelog-fragments/<日期>-<slug>.md`，发版时合并，避免多 agent 改同一文件冲突 |
| 依赖（pyproject/uv.lock） | **PR 串行**：一次只有一个 agent 改依赖；uv.lock 冲突时重新 `uv lock` 生成，**不手合** |
| CLI | **子命令注册表**：`gg_agent/cli_registry.py`，新子命令注册进去，不各自改 main() |
| dev-schedule/architecture | 勾选/修订集中一个 PR 改，不碎片化 |

### CI 与凭证（裁判独立性）
- **required approvals 必须设 0**：共用身份时 GitHub 不允许作者 approve 自己的 PR，
  设 1 或强制 Code Owners 审核会**死锁**。这条写死，免得某个 agent"帮忙加固"反而锁死流程。
- **agent 凭证降级**：开发 agent 用 fine-grained token，**不带 Administration/Workflows 权限**
  （改不了 CI 配置，裁判才成立）；owner 保留全权 token 管分支保护/ruleset。
- **safety-scan 从 main 取**：CI 的扫描脚本以 main 分支版本为准（PR 不能把自己改绿）。
  当前 workflow 跑的是 PR 分支脚本——此缺陷待 owner 开 ruleset 后修正（见 issue #1 回复）。

## 外部贡献者（开源后）
外部贡献者走上方标准 fork + PR 流程；首次贡献需过 CLA（后置）；
安全漏洞走 SECURITY.md 私下披露，不开公开 issue。

## 安全红线（必读）

**违反红线的 PR 直接拒绝，CI 也会拦。这不是建议，是法律。**

1. **软删除红线**：所有删除必须走 `core.safety.recycle()`（回收站）。
   代码中出现 `os.remove` / `shutil.rmtree` / `Path.unlink` 直用 → CI safety-scan 失败，PR 合不进去。
2. **写前备份 + 写后校验 + 失败回滚**：任何写游戏文件/存档/用户数据的路径，
   必须经 `core.safety` 四步（备份→写入→SHA256校验→回滚）。缺一步 = PR 拒绝。
3. **凭证零上传**：网盘登录态/密码库/任何 token 只走 `core.crypto`（DPAPI 本地加密）。
   硬编码凭证、日志打印凭证 → CI 失败。
   成文的例外只有一个——「社区密码库」（`services/pwd-library`，取舍见
   `docs/adr/0004-community-pwd-library.md`）：用户在界面上主动打开后，解压成功时把资源站
   公开的解压口令分享到匿名的社区库。它只发压缩包指纹哈希和密码，不发文件名；密码明文只在
   侧车内存里过手，不进任务记录、日志和错误消息，结果卡片也不显示它；默认关，不开就零上传；
   本机密码库里的条目永远不参与分享。动这条路径的改动照旧带 `SAFETY` 标记，并把
   `tests/test_pwd_library.py` 的「开关关着零请求」「密码不进任务记录」两类用例列进证据。
4. **卸载需二次确认**：删除游戏本体/存档的 UI 路径必须有显式确认步骤，代码评审重点看。

**SAFETY 标记**：涉及上述路径的 commit/PR 必须带 `SAFETY` 标记并附红线测试证据（模板见 docs/git-workflow.md §2）。

## 代码规范

### Python
- ruff（lint + format，配置见 pyproject.toml）
- 类型标注：core/ 与 agent/ 强制 `typing`；模块内部可宽松
- 外部工具调用一律 `subprocess` 封装 + 超时 + 失败降级（不裸调 shell）
- 文档字符串：公开函数写中文 docstring（说明用途/参数/红线相关行为）

### 前端（React + TS）
- TypeScript strict 模式
- 组件函数式 + hooks；状态管理优先 Tauri event/invoke，不引重型状态库
- UI 文案中文优先（i18n 后置，但文案集中管理便于未来翻译）

### 通用
- 一个 PR 只干一件事（可验证交付粒度）
- 新增依赖必过许可证合规表（见下节）
- 注释写"为什么"不写"是什么"；红线相关代码注释必须说明红线依据

## 许可证与依赖合规

**GG-Agent 主体许可证：[PolyForm Noncommercial 1.0.0](LICENSE)（2026-12-27 定）：个人与非商业用途可自由使用、修改、分发，商业用途需另行授权。**

新增依赖必须核对 `docs/reference-projects.md` 的许可证合规表：

| 许可证 | 能否引入 | 方式 |
|---|---|---|
| MIT / Apache-2.0 / BSD / ISC | ✅ 可链接 | 正常依赖 |
| LGPL | ⚠️ 仅外部进程调用 | 不链接，subprocess 调用（如 7-Zip） |
| GPL | ❌ 不可链接 | 仅外部进程调用（如 aria2/LunaTranslator 作独立进程） |
| AGPL | ❌ 不链接代码 | 只参考设计；或作可选插件（用户自行安装） |
| 闭源/Source-Available | ⚠️ 逐个评估 | 默认不引入，除非有不可替代能力且用户可替换 |
| UnRAR license | ⚠️ 仅解压 | 不可用于实现 RAR 压缩算法 |

**红线**：把 GPL/AGPL 代码链接进主体 = 许可证传染 = 主体被迫开源或下架。宁可绕路（外部进程）也不传染。

## issue 与 PR 规范

### Issue 类型
- `bug`：缺陷（附复现步骤+环境+日志）
- `feature`：功能建议（说明动机+期望行为）
- `good-first-issue`：新手友好（魔数表/密码字典/文档类）
- `security`：**安全漏洞走私下披露**（SECURITY.md 的 GitHub 私下漏洞报告，不公开 issue 细节）
- `sample-help`：解压/翻译失败求助——**只收元数据**（游戏名/版本/引擎/文件结构/错误日志），**不收游戏本体**（版权）

### PR 准入
1. CI 全绿（lint + test + safety-scan + build）
2. PR 模板填全（测试证据/影响面/checklist）
3. 审核通过（普通 PR 自审即可；SAFETY 标记 PR 强制红线测试全绿；开源后需 1 名 maintainer 审核）
4. 新增依赖过许可证合规
5. 文档/CHANGELOG 同步（用户可感知变更必写）

### 版权边界（重要）
GG-Agent 是**工具**，不分发游戏本体。贡献时：
- 不提交任何游戏资源文件（ROM/ISO/素材/本体）
- 样本求助只收元数据与错误日志
- 密码字典只收资源站公开密码，不收盗版分发链接作为"推荐源"
- 链接健康检测功能不内置盗版源列表（用户自备资源）

## 行为准则

采用 [Contributor Covenant](https://www.contributor-covenant.org/version/2/1/code_of_conduct/) 标准模板（中文版见 CODE_OF_CONDUCT.md）。
简单说：友好、尊重、假设善意、聚焦项目。维护者有最终决定权。

## 有问题？

- 先看 docs/（architecture / reference-projects / dev-schedule / git-workflow）
- 再搜 issue（含已关闭）
- 都没有 → 开 issue 问，欢迎

感谢贡献！🎮