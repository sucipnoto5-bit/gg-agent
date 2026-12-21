# 下载渠道扩展规划（Channel Roadmap）

> 状态：规划中 · 起草：2026-12-21 · 关联：ADR-0003 / issue #32 / spike-5 实测
> 原则：**优先接入现成项目，不自研底层**；自研 driver 放后续规划，先做好报告与日志。

## 1. 现状：已接入的 9 个渠道（pan-engine v2.9.2）

| 渠道 | 类型 | 登录 | 状态 |
|---|---|---|---|
| 夸克网盘 | 网盘 | App 扫码 | ✅ 全链路实测通过 |
| 百度网盘 | 网盘 | App 扫码 | ✅ 链路验证（免费档限速 ~100KB/s） |
| 123 云盘 | 网盘 | App/微信扫码 | ⚠️ 链路验证通过；下载受平台免费流量限制（5113） |
| Mega.nz | 网盘 | 免登录 | ⚠️ 识别通过；真链接待测 |
| PikPak | 网盘 | 浏览器授权 | ⚠️ 未实测（国内需代理） |
| 直链 HTTP(S) | 直链 | 无 | ✅ Range 续传 + SHA256 校验 |
| Telegram | 媒体 | TG 账号 | 🚫 未接（协议 52 方法中有接口） |
| 磁力/种子 | BT | 无 | 🚫 未接（同上） |
| staging | 内部 | — | 引擎内部模块 |

适配层（`PanEngineClient`）是 **Provider 无关**的：同一套 `detect → openShare → addShareTasks` 协议，所有网盘共用；新增渠道 = 扫一次码，代码零改动（夸克→百度→123 三次登录实测证实）。

## 2. 缺口：用户点名要加的渠道

迅雷、UC 网盘、115、飞猫（FeijiPan）。这些**上游 pan-engine v2.9.2 均未提供**（已核对源码 `pan/internal/provider/` 与最新 release）。

## 3. 接入路径

### 路径 A（主路）：OpenList 本地桥接 —— 优先用现成项目 ✅

[OpenList](https://github.com/OpenListTeam/OpenList)（alist 社区延续，AGPL-3.0）内置 **81 个存储驱动**，用户点名的渠道全部有现成驱动：

| 渠道 | OpenList 驱动 | 备注 |
|---|---|---|
| 迅雷 | Thunder / ThunderX / ThunderBrowser | 含客户端协议 |
| UC 网盘 | UC / UC TV | |
| 115 | 115 Cloud / 开放平台 / 分享 | 有开放平台官方 API |
| 飞猫 | FeijiPan（飞机盘） | |
| 阿里云盘 | Aliyundrive / Open / 分享 | |
| 天翼/移动/联通/微云/蓝奏云/TeraBox | 均有 | 顺带覆盖 |

**接入方式（不违反 AGPL、不碰凭证）**：
1. 用户自装 OpenList（本地起 `127.0.0.1:5240`），登录自己的网盘账号——**凭证只在 OpenList 内部，GG-Agent 不碰**
2. GG-Agent 通过 OpenList 的 HTTP API/WebDAV 枚举与下载，作为 M1 的「OpenList 渠道」与 pan-engine 渠道并列
3. AGPL 边界：OpenList 独立进程部署（用户自装），GG-Agent 只做 HTTP 客户端调用，不链接其代码、不分发其组件

**为什么选这条路**：81 个驱动是社区多年逆向维护的成果（迅雷协议闭源、UC 反爬强，自研成本极高且随时被平台封堵）；接入现成项目符合本项目「抄成熟工具，编排不造轮子」的核心理念。

### 路径 B（后置）：自研 driver 🚫

迅雷/UC/115 自研 driver 需逆向闭源协议，投入大、维护成本高、随时被平台封堵。**放到后续规划**，仅在 OpenList 路线无法满足时评估。

## 4. 报告与日志要求（渠道接入必做）

每个渠道接入时必须落地以下内容，缺一不可：

1. **op_log 审计**：每次下载/枚举操作记 operation_id、渠道名、文件名、字节数；**凭证/cookie/token 绝不进日志**
2. **SSE 进度事件**：`{"kind": "download", "data": {"provider": "<渠道>", ...}}` 推送到 GUI 事件流
3. **错误如实透传**：渠道侧限速/配额/风控错误（如 123 的 5113）原样报给用户，包装成人话，不吞不瞒
4. **实测报告**：识别/登录/转存/下载/断点续传五项逐项记录（参考 spike-5 夸克实测格式），附进 PR
5. **渠道健康检查**：`/api/status` 的 capabilities 里如实反映每个渠道的配置与可用状态

## 5. 路线图

| 阶段 | 内容 | 前置条件 |
|---|---|---|
| v0.1.0（当前） | pan-engine 9 渠道 + 直链 | ✅ 已完成 |
| v0.1.x | OpenList 渠道接入（适配层 `m1_downloader/openlist_client.py` + 侧车端点 `/api/openlist/list`、`/api/openlist/download`） | ✅ 已实现（真机验证：本地 OpenList v4.2.10 枚举/下载/zip 完整性 OK） |
| v0.2.x | 迅雷/UC/115 经 OpenList 实测 + 文档 | Owner 在 OpenList UI 挂载对应网盘账号 |
| 后续评估 | 自研迅雷/UC driver | OpenList 路线无法满足时 |

> 需求来源：Owner 2026-12-21（「渠道都加上」「用现成项目不自研」「做好报告和日志」）。
