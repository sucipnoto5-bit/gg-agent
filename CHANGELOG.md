# Changelog

本文件记录 GG-Agent 的所有显著变更。
格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

> 2026-12-22 以来已落地、尚未随 tag 发布的变更（无正式 tag，v0.1.0 tag 待
> Windows 真机清单 #40 清完）。逐 PR 细节见 `docs/changelog-fragments/`，
> 发版合并时以本段为准去重。

### 新增
- 前端工作台八页接真实 API（Agent/游戏库/获取游戏/解压/翻译工坊/存档/存储与清理/设置）+ Agent 入库流程 + 独立助手窗口（#66）
- OpenList 渠道：经用户自装实例枚举与下载，迅雷/UC/115 等驱动在 OpenList 侧登录（#43/#48）
- aria2 RPC 直链多连接（没装回退标准库续传）；磁力/BT 只有库函数，侧车未接线（#63）
- 内置密码字典首批内容落地（来源逐项标注）+ 本地字典文件字典攻击 + 可选共享密码库 MD5 指纹查询（不配置零网络请求）（#65）
- 任务持久化/取消/重试：jobs 落 SQLite、筛选分页、重启中断标 interrupted，密码与提取码不落库（#71）
- 多工作区切换后端：最近打开列表、进行中任务拒绝切换（#74）
- 游戏资料与封面接口：本机 meta 字段 + 封面三档识别，不联网抓元数据（#73）
- 隔离区浏览/恢复/过期清理接口：恢复不覆盖，purge 只清超过 30 天条目（#70）
- 存档多位置探测/备份导出/三段式恢复（#83）；转区启动 LE/LR/Ntleas 降级链（#85）
- VNDB 数据源后端与补丁类型标注（#84）；Luna WebSocket 原文消费端（#87）
- 逐卷哈希点名校验（#68）；`gg-agent mcp`/`pipeline` CLI 入口接通（#76）

### 修复
- 百度目录分享下载：目录条目不过滤，交给引擎展开（#88）
- 清理计划排除存档目录、源包默认不进清理计划（#81/#82）；pan123 扫码超时放宽（#82）
- 桌面壳异常退出后侧车靠父进程看门狗自退（#69）

### 文档
- 删除口径统一为自建隔离区（Windows 回收站不作默认），README/architecture/platform-matrix/sidecar-api/dev-schedule 与实现对齐（#86/#89）

## [0.1.0] - 2026-12-21

MVP 首个可用版：下载 → 解压 → 部署 → 翻译 → 清理全链路 + Agent/MCP 接口。

### 新增
- 项目骨架：技术架构文档（docs/architecture.md）、开源参考项目清单（docs/reference-projects.md）、MVP 开发日程（docs/dev-schedule.md）、Git 工作流规范（docs/git-workflow.md）
- 语言选型 ADR（docs/adr/0001-language-selection.md）：Python 主体 + Rust 热点 + Tauri 2 GUI
- D2 core.safety 护栏内核：备份/校验/回滚、隔离区软删除、解压清单校验（SAFETY）；op_log 补 operation_id（迁移 002）；侧车 HTTP 骨架；合成 fixture 库
- D3 M2 魔数检测与解压调度器：zip 标准库后端、7-Zip 外部进程后端、CP932 判定、红线6 安全流程
- D4 M2 嵌套解压（深度+跨层预算双上限、中间包进隔离区）、分卷完整性报告、unrar 后端接口
- D5 M2 密码库：站点模式匹配、自动试密码、用户库 DPAPI 接口（非 Windows 拒绝明文）；M2 合成闭环
- D6 M1 pan-engine JSON 协议客户端（锁版本、mock 协议测试）、NetDiskDriver 接口、SQLite 任务队列
- D7 M1 三路降级链：pan-engine 主路、直链 Range 续传+SHA256、监控目录；链接健康检测
- D8 编排层：工具注册表、四区目录、确认门（一次性 token）、确定性全链路、VNDB 薄客户端、CLI 注册表
- D9 stdio MCP server：六个工具，cleanup 计划-确认两步；自写测试客户端端到端验证
- D10 游戏库：扫描登记、存储分析、垃圾候选、长路径规范化；Linux PyInstaller 试打包跑通（21MB）
- D11 翻译路线A：资源搜索封装（分享文案解析）、质量排序（通关验证 > 版本匹配 > 下载量）、版本兼容检查
- D12 翻译路线C：引擎自动检测、LunaTranslator 配置模板、Ollama 本地翻译后端、一键启动
- D13 卸载流程：计划明示范围 + 一次性确认 token + 计划哈希防篡改 + 隔离区零真删；存档目录强制出删除面
- D14 侧车 SSE 进度推送（事件广播/心跳/token 门）+ 前端五模块路由
- spike-5 pan-engine v2.9.2 真机实测通过（夸克主链路）：detect→入队→下载→CRC64 校验→断点续传/去重/日志脱敏

### 安全
- 确立软删除红线（回收站，绝不真删）并进 CI safety-scan 强制扫描
- 确立数据修改四步原则（备份→写入→SHA256校验→失败回滚）
- 确立凭证零上传原则（DPAPI 本地加密）
- 真实工具验证修复：7z 后端 -mcp=932 全线不可用、加密包挂死、AES zip 无降级、清理计划可篡改等（测试 37→63）
- unrar 密码改经 stdin 传递（不进进程命令行）；7-Zip 密码同样改经 stdin：不传 -p 时 7-Zip 对加密包自行提示并从 stdin 首行读取，密码不再出现在进程命令行（Windows 7z.exe 25.01 待真机复核，见 issue #276）

### 文档
- git-workflow.md §7 分支保护 ruleset 待 Owner 操作清单（agent 无法创建，422 记录）
- 平台矩阵（docs/platform-matrix.md）、spike-5 实测结论（changelog fragments 归档）


## 版本历史

> 此前无正式发布。
