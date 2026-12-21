# GG-Agent 交接文档（HANDOVER）

> **最后更新**：2026-12-21（MVP v0.1.0 全量收编完成）
> **写给**：下一个接手的会话 / 模型 / Agent
> **本文档是进度的唯一权威来源。读完本文再动手，不要凭记忆猜。**

---

## 0. 30 秒速览

GG-Agent（GalGame Agent）——面向日式 galgame 玩家的 AI Agent 一站式工作台：
找资源 → 下载 → 解压 → 汉化 → 部署 → 改数据 → 清理，全流程自动化。

- **仓库（公开·开发主仓）**：https://github.com/sucipnoto5-bit/gg-agent
- **备份仓（私有·已归档）**：https://github.com/muzimu217/gg-agent-backup
- **本地路径**：`E:\GG-Agent`
- **当前进度**：**MVP v0.1.0 全量收编**——D2~D15 全部代码在 main（main = `523d3f3`），包含侧车业务端点+GUI 真链路（#21）、Luna 配置对齐真实 schema+复核修复（#25）；CI 三 job 全绿；外部贡献者 Muse 的全部 PR 已审查合并
- **下一步**：真机清单——百度扫码链路、Luna 真机验证（配置并入+拷模块文件后真游戏出不出中文）、Tauri 完整窗口启动、打包（PyInstaller/MSI）；打 tag v0.1.0 待真机清单清完
- **完整规划**：`docs/dev-schedule.md`（15 天按天日程 + KPI）

---

## 1. 项目是什么

galgame 玩家的痛点：找资源要翻网盘、下载要处理改后缀压缩包、游戏没中文要等汉化组、
想改数据要装 CE、玩完硬盘乱糟糟。GG-Agent 用 AI Agent 把这条链路全自动化。

**核心设计理念：抄成熟工具，编排不造轮子。** 每个模块站在成熟开源项目肩膀上
（7-Zip / aria2 / LunaTranslator / GARbro / Ollama / pan-engine…），GG-Agent 只做
调度、适配与 Agent 编排。

**五大模块**：

| 模块 | 功能 | 底座（非自研） |
|---|---|---|
| M1 资源库+下载 | 资源搜索、多网盘转存/直链下载、链接健康检测 | pan-engine + aria2 + Playwright |
| M2 智能解压 | 魔数识别（不信任后缀）、嵌套解压、密码库匹配、CP932 转码 | 7-Zip / unrar / GARbro 多级后端 |
| M3 AI 翻译 | 三路线：找现成中文 / AI写回 / 实时翻译 | LunaTranslator + XUnity + Ollama + GoBlingChair |
| M4 数据修改 | 金币/HP/存档改写、修改模板 | Cheat Engine 生态 + 自研存档解析 |
| M5 游戏库+清理 | 存储分析、四区目录、回收站软删除、卸载确认 | send2trash |

---

## 2. 当前进度（截至本文更新）

### 已完成

- [x] 技术架构与选型确认（ADR-0001：Python主体 + Rust热点 + Tauri 2 GUI）
- [x] 开源参考项目调研（docs/reference-projects.md，每模块可复用底座 + 许可证合规）
- [x] 开发文档体系（README / CONTRIBUTING / CODE_OF_CONDUCT / SECURITY / CHANGELOG / PR模板 / git-workflow）
- [x] **Day 1 全部交付物**：
  - uv init 包骨架 + pyproject（src 布局 / 入口点 `gg-agent` / dev 依赖组 pytest+ruff）
  - 包结构 `src/gg_agent/{core,agent,m1~m5}` 全部可导入
  - SQLite schema v1（`core/db.py`：8 表 + WAL + 外键 + append-only op_log + Scope→Group→Unit IR）
  - CLI（`--version` / `db init` / `db selftest`）
  - 测试 9 用例全绿（`tests/core/test_db.py`）
  - safety-scan 红线扫描（禁真删/禁凭证/禁敏感文件；AST 删除检测 + 全仓凭证扫描）
  - CI 工作流（`.github/workflows/ci.yml`：lint+test+safety-scan+build）
  - Tauri2 前端（React+TS+Vite，`npm run build` 通过）+ Rust shell（`cargo check` 通过）
- [x] issue #1（Muse 审核）逐项落实：CI 编码修复 / safety-scan AST 升级 / 全仓凭证扫描 /
      引用清单许可证修正 / 六决策项拍板（ADR-0002）/ 15 天保质排法修订 / 新底座采纳
- [x] issue #3（pan-engine）三决策拍板（ADR-0003）：外部进程 JSON 协议路线 / 联系作者 /
      MVP 夸克+百度，UC/115/迅雷/飞猫后置
- [x] Day 1 已提交推送（`7071c19`），PR #4/#5 已 squash 合并
- [x] **Day 2~10 全部代码进入 main（2026-12-21）**：贡献者 muse 提交 D2~D10 stacked PR 链
      （#7~#16：安全护栏/解压调度/嵌套解压/密码库/pan-engine 适配/三路降级/Agent 编排/MCP/
      真机加固/游戏库），主 agent 逐个审查 diff + 本地实测全绿后整链合并（main = `9512e7e`）。
      合并方式：整链快进推送（PR #9~#16 以 closed 方式收档，#7/#8 已 squash）
- [x] 审核反馈已留（PR #7 评论 + issue #6）：muse 待修两项——
      ① 7z/unrar 密码走命令行，需改 stdin/env（红线）；② test_hardening Linux-only 测试加 skipif

### GitHub issue / PR 状态

| # | 类型 | 标题 | 状态 |
|---|---|---|---|
| issue #1 | 审核 | 协作防线、15天保质排法与引用项目核实 | **已关闭**（逐项落实+验收回复） |
| issue #3 | 建议 | M1 参考 link-downloader 的 pan-engine 网盘引擎 | **已关闭**（三决策拍板+spike-5 排入周1） |
| PR #2 | 文档修正 | Muse 文档事实错误与不一致 | **已关闭**（cherry-pick 吸收进 PR #4） |
| PR #4 | 修复 | issue#1 质量加固 | **已合并**（fd07016） |
| PR #5 | 文档 | pan-engine 决策落实 | **已合并**（941b5d0） |

### 里程碑

- **M0（Day 2）**：安全护栏闭环 —— core 四步（备份/校验/回滚/隔离区）+ 侧车 HTTP 打通
- **M1（Day 5）**：解压闭环 —— fixture 6 类样本全过
- **M2（Day 9）**：Agent+MCP —— 外部 AI 可操作 GG-Agent
- **M3（Day 12）**：翻译闭环 —— 实测实时中文
- **M4（Day 15）**：v0.1.0 发版

---

## 3. 下一步（见 docs/dev-schedule.md）

**先清 muse 的两个 follow-up（可由任一 agent 做）：**
1. `m2_extractor/scheduler.py`：7z/unrar 密码经 `-p{password}` 命令行传递 → 改 stdin 或临时 env（红线：密码不进命令行）
2. `tests/test_hardening.py::test_linux_crypto_secret_service`：加 `@pytest.mark.skipif(sys.platform != "linux", ...)`，Windows 本地跑测才绿

**Day 11（翻译路线A：找现成中文）** + **真机验证清单**：回收站真路径、GetDriveTypeW、
Tauri spawn 侧车、真加密 RAR fixture、pan-engine 真账号 spike-5（详见 PR #7 描述）

---

## 4. 本机环境与命令（已全部装好，勿重复安装）

| 工具 | 位置/版本 | 备注 |
|---|---|---|
| Python | 3.12.6 | |
| uv | `C:\Users\cheng\.local\bin\uv.exe` | **不在 PATH**，用全路径或先 export |
| Node / npm | v22.14.0 / 10.9.2 | npm 默认 harmonyos 镜像缺 @tauri-apps，**须加 `--registry=https://registry.npmjs.org`** |
| Rust | 1.100.1（`~/.cargo/bin`） | |
| MSVC | VS2022 Build Tools 已装（MSVC+Windows SDK） | Tauri 编译硬依赖，agent 无法自装（token 422），**Owner 已手动装** |
| Ollama | 已装，qwen2.5:7b 已下载 | 翻译后端 |

常用命令：

```bash
# Python 测试（必须全绿）
cd E:/GG-Agent && uv run pytest tests/ -q
# lint/format
uv run ruff check src/ tests/ scripts/ && uv run ruff format --check src/ tests/ scripts/
# safety-scan（退出0=通过）
python scripts/safety_scan.py
# 前端构建
cd frontend && npm install --registry=https://registry.npmjs.org && npm run build
# Rust 编译验证
cd src-tauri && cargo check
```

---

## 5. GitHub 推送流程（凭证规则，重要）

- 开发账号：**sucipnoto5-bit**（Owner 小号）；主号 muzimu217/gg-agent-backup 是私有归档仓
- **PAT 不写入任何文件/记忆/配置**：需要推送时向 Owner 索取 token，
  用一次性 URL 推送并**脱敏输出**（`sed 's/ghp_[A-Za-z0-9]*/[REDACTED]/g'`），推完即弃
- remote origin 已是干净 URL：`https://github.com/sucipnoto5-bit/gg-agent.git`
- 全局 `credential.helper=manager-core` 已损坏（Git for Windows 的坑），
  已为 github.com 单独配置 `credential.https://github.com.helper=!gh auth git-credential`
- 分支保护 ruleset：**agent 无法创建**（fine-grained token 调 rulesets API 持续 422），
  需 Owner 网页手动开——完整步骤在 `docs/git-workflow.md` §7「⚠ 待 Owner 操作」

## 6. 用户偏好与红线（必须遵守，违反即返工）

1. **游戏汉化/本地化：优先找网上现成中文版/社区补丁**，自翻自写回是最后手段（太慢+质量不可控）
2. **软删除红线**：所有清理只进回收站，绝不真删；卸载本体/存档需用户显式二次确认
3. **修改安全**：写前备份 + SHA256 校验 + 失败回滚 + 日志可撤销（四步缺一不可）
4. **M4 边界**：MVP 内只读解析+备份，内存修改后置（ADR-0002 决策三）
5. **凭证零上传**：DPAPI 本地加密，不写入文件/记忆/配置
6. **版权边界**：资源库只存元数据，不分发游戏本体；GPL/AGPL 组件外部进程调用（不链接不注入 DLL）
7. **E 盘 BitLocker**：已加密+保护关闭状态，**保持现状不解密不折腾**（Owner 决策 2026-12-21），锁+感叹号图标为虚警忽略
8. **交流语言**：中文

---

## 7. 已终结事项（勿重开）

- 「天川纱雪与屋敷的九怪奇」游戏汉化项目：**已用社区汉化版（v1.3.1）部署完结**，
  自翻成果（3699处替换）与中间产物已清理，存档已保留
- E 盘加密/解密决策：已终结（保持现状）
- Unity IL2CPP 写回技术路线：已验证（lz4hc 分块重压缩），结论沉淀在 m3_translator/README.md
- Google/MyMemory 在线翻译：因网络环境不可用（速率限制+连接重置），本地 Ollama 是已验证替代

---

## 8. 文档地图

```
HANDOVER.md                    ← 本文件（交接入口）
README.md                      ← 产品概述（中文）
docs/architecture.md           ← 技术架构（模块/选型/数据模型/安全红线）
docs/reference-projects.md     ← 开源参考项目清单 + 许可证合规
docs/dev-schedule.md           ← MVP 15天日程 + KPI + 里程碑
docs/git-workflow.md           ← Git工作流/commit规范/SemVer/PR/CI-CD/治理
docs/adr/0001-language-selection.md  ← 语言选型
docs/adr/0002-ipc-luna-m4-safety.md  ← IPC/Luna形态/M4边界/软删除
docs/adr/0003-pan-engine-m1.md       ← 网盘引擎选型
docs/changelog-fragments/      ← changelog 碎片（发版时合并）
scripts/safety_scan.py         ← 红线扫描（CI 阻断依据）
tests/core/test_db.py          ← SQLite 测试参考
```

## 9. 协作规范（多 agent 共用仓库）

- 认领：issue 打 `agent:<名字>` 标签 + 认领评论 + 开工先推 draft PR 占位
- 身份进 PR 标题/trailer：`feat(m2): xxx [agent:dev-1]`（squash 会吞 git author）
- 热点文件规范：schema 拆编号迁移 / CHANGELOG 用 fragments / 依赖 PR 串行（uv.lock 冲突重新 `uv lock` 不手合）/ CLI 子命令注册表
- 全文见 `CONTRIBUTING.md` 内部协作节

---

**记住**：本文档更新后要 `git add docs/HANDOVER.md && git commit && git push`，
让下一个接手者看到最新进度。