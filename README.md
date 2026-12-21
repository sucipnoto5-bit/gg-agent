# GG-Agent（GalGame Agent）

> 面向日式 galgame 玩家的 **AI Agent 一站式工作台**：从找资源到玩上中文，从改数据到清硬盘，全流程自动化。

[![CI](https://img.shields.io/badge/CI-pending-lightgrey)]()
[![License](https://img.shields.io/badge/license-TBD-blue)]()
[![Version](https://img.shields.io/badge/version-v0.1.0--dev-orange)]()
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-informational)]()

🌐 English README 后置（MVP 后） · 当前主语言：简体中文

---

## 这是什么

一个 galgame 玩家的桌面工作台。把「找资源 → 下载 → 解压 → 汉化 → 部署 → 改数据 → 清理硬盘」这条链路全流程自动化，由 AI Agent 编排，人只负责确认关键节点。

**核心理念：抄成熟工具，编排不造轮子。** 每个模块都站在成熟开源项目肩膀上（7-Zip / aria2 / LunaTranslator / GARbro / Ollama…），GG-Agent 只做调度、适配与 Agent 编排，不重复造轮子。

## 五大模块

| 模块 | 功能 | 底座（非自研） |
|---|---|---|
| **M1 资源库+下载** | 资源搜索、多网盘转存/直链下载、链接健康检测 | aria2 + Playwright |
| **M2 智能解压** | 魔数识别（不信任后缀）、嵌套解压、密码库匹配、日文文件名转码 | 7-Zip / unrar / GARbro 多级后端调度 |
| **M3 AI 翻译** | 三路线：找现成中文 / AI完整翻译写回 / 游戏内实时翻译 | LunaTranslator + XUnity + Ollama + GoBlingChair |
| **M4 数据修改** | 金币/HP/道具改写、存档编辑、修改模板库 | Cheat Engine 生态 + 自研存档解析 |
| **M5 游戏库+清理** | 存储分析、四区目录管理、回收站软删除、卸载确认 | send2trash |

## 安全红线（产品信任基石）

1. **软删除**：所有清理只进回收站，绝不真删；卸载本体/存档需用户显式二次确认
2. **写前备份**：任何写游戏文件/存档必经「备份→写入→SHA256校验→失败回滚」四步
3. **凭证零上传**：网盘登录态/密码库本地 DPAPI 加密，绝不入库、绝不上传
4. **红线进 CI**：safety-scan 强制扫描，写了真删代码的 PR 直接红，合不进去
5. **版权边界**：工具不分发游戏本体；资源库只存元数据

## 技术栈

- **GUI**：Tauri 2（Rust shell + React/TypeScript/Tailwind 前端，体积小内存低）
- **后端**：Python 3.12+（uv 管理；Agent 编排 + 模块适配 + MCP server）
- **性能热点**：Rust（PyO3 扩展，仅在 profiling 证明瓶颈时按需引入）
- **存储**：SQLite（资源库/密码库/游戏库/操作日志）
- **Agent 接口**：MCP server（任何 AI Agent 可直接操作 GG-Agent 全部能力）

详见 [技术架构文档](docs/architecture.md) 与 [语言选型 ADR](docs/adr/0001-language-selection.md)。

## 开发状态

🚧 **MVP 开发中**（v0.1.0-dev）

- [x] 技术架构与选型确认
- [x] 开源参考项目调研（每模块可复用底座）
- [x] Day 1 脚手架（Python 包 + SQLite schema v1 + CLI + safety-scan + CI + Tauri2 前端与 Rust shell）
- [ ] M2 解压闭环（Day 5 里程碑）
- [ ] M1 下载 + Agent + MCP（Day 9 里程碑）
- [ ] M3 翻译闭环（Day 12 里程碑）
- [ ] v0.1.0 发版（Day 15 里程碑）

详见 [开发日程](docs/dev-schedule.md) · [开源参考项目清单](docs/reference-projects.md) · [Git 工作流规范](docs/git-workflow.md)

## 文档

| 文档 | 内容 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 技术架构：模块设计/技术选型/数据模型/阶段规划 |
| [docs/reference-projects.md](docs/reference-projects.md) | 各模块开源参考项目 + 许可证合规策略 |
| [docs/dev-schedule.md](docs/dev-schedule.md) | MVP 15 天按天日程 + KPI 度量 |
| [docs/git-workflow.md](docs/git-workflow.md) | 分支/commit/SemVer/PR/CI-CD/治理规范 |
| [docs/sidecar-api.md](docs/sidecar-api.md) | 侧车业务 API、GUI 接线、开发模式与未接部分 |
| [docs/adr/](docs/adr/) | 架构决策记录 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 贡献指南 |

## 快速开始（开发预览，安装包后置）

```bash
# 克隆
git clone https://github.com/sucipnoto5-bit/gg-agent.git
cd gg-agent

# Python 后端（uv 管理）
uv sync
uv run pytest                    # 测试绿灯
uv run gg-agent --help          # CLI 模式（db init / db selftest）

# GUI 开发模式（纯浏览器 + 侧车，不需要 Rust）
GG_AGENT_WORKSPACE=~/GG-Agent GG_AGENT_PORT=8765 GG_AGENT_TOKEN=<自己定一个> \
  uv run python -m gg_agent.server     # 终端 1：侧车
cd frontend && npm ci && npm run dev   # 终端 2：http://127.0.0.1:1420，页面里填 token
# Tauri 桌面版：Rust shell 会自己 spawn 侧车，但还没在 Windows 真机跑过，
# 见 docs/sidecar-api.md 的 Tauri 一节
```

## 许可证

主体许可证待定（建议 MIT 或 Apache-2.0）。第三方组件许可证合规策略见 [reference-projects.md](docs/reference-projects.md#许可证合规提醒)。

**GPL/AGPL 组件一律外部进程调用，不链接，不传染。**

## 致谢

站在这些优秀开源项目肩膀上（详见参考项目清单）：
LunaTranslator · XUnity.AutoTranslator · 7-Zip · aria2 · GARbro · GoBlingChair · ATT · GameStringer · Ollama · Cheat Engine · ziplark · send2trash

## 联系

- Issue：GitHub Issues（bug/功能建议/样本求助——只收元数据不收本体）
- 安全漏洞：私下披露（见 SECURITY.md）
- 贡献：请先读 [CONTRIBUTING.md](CONTRIBUTING.md)

---

<sub>本项目是工具，不分发游戏本体。用户需自行确保对所用资源拥有合法权利。</sub>