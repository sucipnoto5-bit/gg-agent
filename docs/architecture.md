# GG-Agent（GalGame Agent）技术架构文档

> 版本：对应开发版 v0.1.0（CHANGELOG 已记，tag 待 #40 真机清单清完再打）；本文档描述 M1–M5 架构、阶段规划与安全红线
> 日期：2026-12-20（最后同步 2026-12-23，基线 main 56371cc）
> 状态：随实现滚动更新（原「MVP 规划稿 · 待评审」表述作废）
>
> 配套文档：
> - [reference-projects.md](reference-projects.md) — 各模块开源参考项目清单（抄而不是从零写）+ 许可证合规
> - [adr/0001-language-selection.md](adr/0001-language-selection.md) — 语言选型决策（Python主体+Rust热点+Tauri GUI）

## 1. 产品定位

面向日式 galgame 玩家的 **AI Agent 一站式工作台**：从找资源到玩上中文，从改数据到清硬盘，全流程自动化。

- 正式名：**GalGame Agent**
- 简称：**GGA** / **GG-Agent**
- 形态：桌面应用（Windows 优先）+ 内置 Agent 引擎

### 核心设计理念

1. **Agent 编排，工具执行**：不重复造轮子。每个模块要么用成熟开源/闭源工具（通过适配器接入），要么在工具之上做 Agent 自动化编排。
2. **安全第一**：软删除红线、修改可回滚、账号凭证本地加密。
3. **这次汉化项目的全部踩坑经验 = 技术资产**：IL2CPP 写回、lz4hc 重压缩、长度前缀识别、字段级替换、嵌套解压、改后缀伪装、日文文件名编码……全部落成代码。

## 2. 模块架构（五大模块）

```
┌─────────────────────────────────────────────────────────┐
│                    GG-Agent 主程序（Agent 编排层）          │
│   任务规划 · 路线决策 · 用户确认 · 操作日志 · 安全护栏      │
├──────────┬──────────┬──────────┬──────────┬─────────────┤
│ M1 资源   │ M2 解压   │ M3 翻译   │ M4 数据   │ M5 游戏库   │
│ 库+下载    │ +密码库   │ 三路线     │ 修改      │ +清理      │
└──────────┴──────────┴──────────┴──────────┴─────────────┘
```

### M1 资源库 + 多网盘下载

| 项 | 方案 |
|---|---|
| 资源库 | 本地 SQLite 索引（游戏条目：原名/中文名/版本/引擎/汉化状态/评分）+ 可选云端同步 |
| 搜索 | 库内搜索 + web 搜索资源站（复用本项目验证过的搜索流程） |
| 网盘支持 | **pan-engine 外部进程**（JSON 协议，百度/夸克/123/Mega/PikPak/直链/Telegram/磁力，ADR-0003）；UC/115/迅雷/飞猫经 OpenList 渠道接入（#43 已落地：用户自装实例、驱动在 OpenList 侧登录，本地实例枚举/下载/完整性验过，各网盘真账号待逐个实测；自写 driver 仍后置） |
| 下载模式A（主路） | pan-engine 适配层（stdin/stdout JSON，锁版本，协议变化挡在 M1 内部；用户自装或引导下载，不打包不分发其代码） |
| 下载模式B（保底1） | 直链下载（#63 已落地：装了 aria2c 走 RPC 多连接，默认 8 上限 16，没装自动回退标准库 Range 续传）+ 磁力/种子（#185 已接线：magnet/.torrent URL/本地 .torrent 走 aria2 BT 通道，元数据与内容合并为一个任务，seed-ratio=0/seed-time=0 下完即停播；只下用户自备链接，不内置资源站不做磁力搜索；限速/队列未实现） |
| 下载模式C（保底2） | 转存后下载（手动转存+监控目录，或 Playwright 回退路——spike-5 不过时启用） |
| 链接健康 | 自动验证链接/提取码有效性，失效自动换源；pan-engine `detect` 吃整段分享文案（provider/分享id/提取码，不用自研正则） |
| 凭证管理 | 扫码登录（startQR/pollQR）+ DPAPI 加密账号；**spike-5 审计凭证不出本机+日志脱敏**（对齐红线7）；产品文案明说只登自己的账号、下自己有权利的文件 |

**MVP 范围**：手动输入链接+提取码 → Agent 自动下载。网盘全自动登录后置到阶段2。

### M2 智能解压 + 密码库

| 项 | 方案 |
|---|---|
| 解压内核 | **不自研**。集成 7-Zip（开源， LGPL）作主力 + Bandizip/ WinRAR 可选（用户已有则调用） |
| 格式识别 | 文件魔数检测（不信任后缀）——本项目遇到的 .jpg 改 .rar 伪装是典型场景 |
| 嵌套解压 | 递归检测"解压产物中还有压缩包"，自动逐层处理（本项目实测：2-3层嵌套+改后缀） |
| 密码库 | ① 内置字典（首批社区通用密码已随 2026-12-22 拍板落地，内容与来源逐项标注在 assets/pwd_dict/README.md）② 用户自建密码库（本地加密存储，GUI 可管理）③ 本地字典文件（`*.txt` 字典攻击）+ 可选共享密码库指纹查询（#65：只发文件 MD5 指纹，`endpoints.json` 不配置即零网络请求；社区众包本身未做，不冒充已上线） |
| 编码处理 | 日文文件名 Shift-JIS/CP932 自动检测转码（本项目实测坑） |
| 分卷处理 | 分卷压缩包自动识别完整性（缺卷提示补链） |

**关键决策**：解压专家能力=「多级后端调度 + 魔数识别 + 嵌套编排 + 密码库匹配」的组合物，不自己写解压算法。

**多级后端策略**（回应"7-Zip 不兼容所有格式"——不指望单一工具通吃，解压模块是调度器）：

```
格式检测（魔数，不信任后缀）
  ├── zip/7z/tar/gzip/bz2/xz/zstd  → 7-Zip（7z.exe，主力后端）
  ├── RAR3/RAR5（含加密/分卷/SFX）  → unrar（完整支持）或 7-Zip（只读够用）
  ├── 游戏封包（xp3/arc/cab/pak…）  → GARbro / KrkrExtract / 引擎专用工具
  ├── 改后缀伪装（.jpg改.rar 等）   → 魔数识别真实格式后走上述分支
  └── 未知格式                      → file/inspect 识别 → 报告用户，不硬猜
```

每个后端独立可替换（配置表驱动），GG-Agent 只做调度与编排。详见 [reference-projects.md](reference-projects.md) M2 节。

### M3 AI 翻译（三路线 + Agent 决策）

| 路线 | 适用 | 实现 |
|---|---|---|
| A 找现成中文 | 资源库/网络有成熟汉化 | 搜索→质量排序（已通关验证 > AI机翻）→直接部署 |
| B AI完整翻译+写回 | 无现成中文、引擎可写回 | 提取→翻译→写回→校验（集成 GoBlingChair / ATT 作后端，不重复造轮子） |
| C 游戏内实时翻译 | IL2CPP/加密/写回风险高的游戏 | 集成 LunaTranslator（开源）/ XUnity.AutoTranslator / MTool（闭源可选） |

**Agent 路线决策器**：引擎检测（RPG Maker / Unity Mono / Unity IL2CPP / KiriKiri / Ren'Py / Wolf RPG…）→ 自动选路线。经验规则：
- RPG Maker / KiriKiri / Ren'Py（明文/易写回）→ 路线 B 优先
- Unity IL2CPP + stripped typetree（本项目场景）→ 路线 C 优先（写回风险高）
- 有现成高质量汉化 → 路线 A 无条件优先

**翻译后端**：Ollama 本地（离线兜底，本项目实测 qwen2.5:7b 可用）+ DeepL/GPT API（高质量可选）+ Hunyuan-MT 等翻译专用小模型（速度档）。

**本项目技术资产直接复用**（Unity IL2CPP 写回全链路）：
- bundle 解压：自研 UnityFS 头解析 + LZ4HC 分块解压（绕开 UnityPy 4GB 限制）
- 文本定位：`[int32 LE 长度][UTF-8]` 前缀识别 + 字段级富文本扫描
- 安全写回：lz4hc 重压缩 + 目录累积偏移修正 + 重载校验（对象数一致性验证）
- 已验证结论：pack='none' 必炸（9.28GB 超 uint32）；pack='lz4hc' 可行；字节流盲扫必坏档（误匹配压缩噪声）；必须对象级 raw_data 修改

### M4 游戏体验增强（数据改写）

| 项 | 方案 |
|---|---|
| 内存修改 | 集成 Cheat Engine（开源 table 文件生态）+ 自研扫描封装 |
| 存档编辑 | 自研存档解析器（本项目实测 .es3 格式；RPG Maker 存档 JSON 系直接读写） |
| 修改模板 | 常见引擎通用修改器模板库（金币/HP/道具/全CG解锁等） |
| **安全护栏（红线级）** | ① 修改前自动备份 ② SHA256 写入校验 ③ 失败自动回滚 ④ 只改数据段不碰代码段 ⑤ 全程操作日志可撤销 ⑥ **Agent 提议 → 用户逐点确认** |

### M5 游戏库管理 + 软删除清理

| 项 | 方案 |
|---|---|
| 游戏库 | 已安装游戏统一索引（名称/版本/大小/存档位置/汉化状态/安装路径） |
| 存储分析 | 磁盘占用报告（本项目实测：下载源 9.8GB 占大头） |
| 清理对象 | **仅限解压过程副产品**：嵌套解压的中间包、下载临时文件、广告垃圾文件（VPN网址.txt 类）、重复版本 |
| **软删除红线** | **一律进自建隔离区**（`core.safety`），绝不真删；隔离区可恢复 + 30 天保留期是产品信任基石（Windows 回收站不作默认：超配额/网络盘会真删，见平台决策） |
| 卸载流程 | 用户确认卸载游戏时 → Agent 二次确认（明示"将删除游戏本体+存档，移进隔离区可复原"）→ 执行软删除 |
| 整理归纳 | 专用工作文件夹管理（下载区/解压区/游戏区/备份区四区制）+ 目录标准化 |

**注意**：不存在"游戏本体和存档永久豁免"的硬白名单——本体和存档**可以删**，但必须走"用户显式确认卸载 + 软删除进自建隔离区"流程。日常清理（MVP 重点）只碰解压副产品。

## 3. 技术选型总表

| 层 | 选型 | 理由 |
|---|---|---|
| Agent 引擎 | Claude Code 风格 Agent loop + 自定义 skills 体系 | 本项目已验证 Agent+工具链模式可行 |
| GUI | Tauri 2（Rust+Web 前端）首选；退路 Electron | 体积小、内存低；前端 React+TS |
| 后端语言 | Python 3.12+（工具链主力，本项目全部脚本资产是 Python） | 生态最全；性能瓶颈处用 Rust 扩展 |
| 本地存储 | SQLite（资源库/密码库/游戏库/操作日志） | 单文件、零运维、事务安全 |
| 下载引擎 | **pan-engine 外部进程**（网盘主路，JSON 协议，ADR-0003）+ aria2（直链保底，#63）+ 监控目录（保底2）+ OpenList（已接入，用户自装、只连本地实例） | 三路降级链至少一路通；GPL 组件外部进程调用不链接（同 LunaTranslator 形态） |
| 解压内核 | 7-Zip 调用（外部进程）+ rarfile（库级）+ filetype.py/puremagic（MIT 魔数表打底） | 不自研解压；自研仅编码判定+调度 |
| 元数据源 | VNDB Kana API（#84 后端已落地：限流自律、缓存、标题匹配置信度、release 发行版匹配；免认证）+ Bangumi 官方 API（补中文名，未接） | 第三方 Python 客户端均停更，自写薄客户端 |
| 翻译后端 | Ollama（本地）+ DeepL/OpenAI 兼容 API（云端可选） | 离线可用+高质量双保险 |
| OCR 兜底 | Translumo（Apache-2.0 成品）+ MORT（MIT）hook 显示端；Textractor 仅用户自备高级模式 | 路线C 的 OCR 兜底（spike-2 验证） |
| 实时翻译 | LunaTranslator 集成（开源）；MTool 可选适配 | 不重复造轮子 |
| 内存修改 | Cheat Engine table 生态 + 自研 ReadProcessMemory/WriteProcessMemory 封装 | 本项目有内存修改经验（Leanna 项目） |
| 软删除 | 自建隔离区（`core.safety`，两平台同一行为） | Windows 回收站超配额/网络盘会真删，不作默认；隔离区可恢复 + 30 天保留期，purge 只清过期条目 |

## 4. 数据模型（核心表）

```sql
-- 资源库
games(id, title_jp, title_cn, version, engine, translation_status, rating, source_url, pwd, created_at)
download_links(id, game_id, netdisk_type, url, pwd, health_status, last_checked)

-- 密码库（本地加密存储）
pwd_entries(id, site_pattern, pwd, source, user_confirmed, created_at)  -- 加密字段

-- 游戏库
installed_games(id, name, path, version, size_mb, save_path, translation_status, installed_at)

-- 操作日志（安全审计）
op_log(id, module, action, target, backup_path, status, created_at)  -- append-only

-- 翻译项目（复用 ATT 的 Scope->Group->Unit IR 思路）
translate_projects(id, game_id, route, engine_detected, status, progress)
translate_units(id, project_id, scope, group_ordinal, unit_ordinal, src_text, tgt_text, review_flags)
```

## 5. 安全红线（产品信任基石，不可妥协）

1. **删除红线**：所有清理与卸载**一律移进自建隔离区**（两平台同一行为，不调用平台回收站；Windows 回收站因超配额和网络盘会真删，不作默认），隔离区条目可恢复、保留期 30 天（ADR-0002 决策四：删前查盘类型与配额，"日志可撤销"=移动而非删除）；卸载本体/存档需用户显式二次确认
2. **修改安全**：写前备份 + SHA256 校验 + 失败回滚 + 日志可撤销
3. **账号安全**：网盘登录态本地加密（DPAPI），不上传任何凭证；**DPAPI 导出恢复设计**（重装/重置密码场景的恢复码导出，ADR-0002）
4. **版权边界**：资源库只存元数据（名称/链接/密码），不分发游戏本体
5. **翻译标注**：AI 机翻产出标注"待校对"，不冒充人工汉化质量
6. **解压不可信包安全**（issue #1 补充）：先 list 校验、拒链接/junction、跨层字节预算（zip bomb 总大小上限）、隔离目录核对、不自动执行产物
7. **op_log 卫生**：`7z -p密码` 不进进程命令行记录（密码经 stdin 或临时 env 传递）；op_log 需 operation_id 字段（断点续跑基础）
8. **红线进 CI**：safety-scan 用 AST 删除检测（捕获 p.unlink()/from os import remove/subprocess del）+ 正则 + 全仓凭证扫描（.md/.toml/.yml 盲区已补）；扫描器从 main 取（PR 不能自改绿）

## 6. 阶段规划

### 阶段1：MVP 核心流水线（2-3周）
- M1：pan-engine 适配层主路（夸克+百度，ADR-0003）+ aria2 直链保底 + 监控目录降级；spike-5 验证
- M2：7-Zip 集成 + 魔数识别 + 嵌套解压 + 内置密码字典
- M5：四区目录管理 + 自建隔离区软删除（解压副产品清理）
- 本项目脚本组件化：引擎检测/文本提取/写回校验/部署清理 → 独立 Python 包
- **交付标准**：给一个网盘链接（分享文案），自动完成 detect→登录→转存→下载→解压→整理→（可选）部署游戏

### 阶段2：资源库+智能搜索（+2-3周）
- SQLite 资源库 + 搜索 UI
- 网盘全自动深化（pan-engine 协议覆盖更多 Provider；UC/115/迅雷/飞猫已接 OpenList（#43），自写 driver 仍后置）
- M3 路线A：自动搜索现成中文 + 质量排序
- 链接健康检测 + 自动换源

### 阶段3：AI 翻译全路线（+3-4周）
- 路线B：写回流水线（集成 GoBlingChair/ATT 后端 + 本项目 IL2CPP 资产）
- 路线C：LunaTranslator 自动配置
- Agent 路线决策器（引擎检测→选路线）
- 翻译审校界面（人工复核）

### 阶段4：数据修改+游戏库完整版（+2-3周）
- M4：CE 集成 + 存档编辑 + 修改模板库 + 安全护栏全套
  - **MVP 内 M4 边界（ADR-0002 决策三）**：只做存档**只读解析**（.es3/RPG Maker JSON 系）+ **备份**（core.safety 四步）；内存修改（CE 式扫描/锁定）与存档**写入**修改后置到本阶段
- M5：游戏库 UI + 存储分析 + 卸载确认流程

### 阶段5：社区化（远期）
- 密码库众包（共享库指纹查询的客户端已落地，众包数据源本身未做，是否预置默认端点待 Sato 拍板）/ 汉化质量评分 / 增量更新追踪 / 多语言方向（英→中等）

## 7. 目录结构（实际仓库，2026-12-23 对照 main 56371cc）

```
GG-Agent/
├── README.md / README.en.md / CHANGELOG.md / HANDOVER.md
├── docs/                  # architecture.md（本文件）、sidecar-api.md、
│                          # platform-matrix.md、dev-schedule.md、adr/、
│                          # changelog-fragments/、ui/（界面截图）等
├── src/gg_agent/          # Python 后端包
│   ├── server.py          # 侧车 HTTP API（标准库实现）
│   ├── workspaces.py      # 多工作区配置
│   ├── cli_registry.py    # CLI 子命令注册表（mcp/pipeline 等）
│   ├── parent_watch.py    # 桌面壳异常退出时侧车自退看门狗
│   ├── agent/             # 工具注册表/确认门/MCP server
│   ├── m1_downloader/     # pan-engine/OpenList/aria2/直链/监控目录
│   ├── m2_extractor/      # 解压调度/密码库/字典与共享库查询
│   ├── m3_translator/     # 文案解析/引擎检测/Luna/Ollama/VNDB
│   ├── m4_gamedata/       # 数据修改（目前只有模块说明，未实现）
│   ├── m5_library/        # 游戏库/体检/转区启动/存档/清理卸载
│   └── core/              # safety 护栏/crypto/db+migrations/cancel
├── frontend/              # React+TS 工作台（八页，见 sidecar-api.md）
├── src-tauri/             # Tauri 2 桌面壳（Rust）
├── assets/                # logo/流水线图 + pwd_dict/（内置字典）
├── tests/                 # pytest（fixtures/ 合成样本生成器）
└── scripts/               # safety_scan.py 等
```

## 8. 待决策项（状态同步 2026-12-23；未定的不擅自改口径，等 Sato 拍板）

1. GUI 框架：已定 Tauri 2 并落地（前端八页接真实 API，Windows 真机窗口待 #40）
2. Agent 引擎：未接外部模型，当前是本地指令匹配 + 工具注册表/确认门；接模型的方式未定
3. 后端打包：Python sidecar 形态已定，正式打包/签名、外部工具分发（内置便携版 vs 引导下载+哈希校验）、py7zr 是否进安装包未定
4. 资源库数据冷启动：手工录入首批热门条目 vs 爬取资源站元数据（版权边界内），未定；在线搜汉化仍无数据源（API 如实 501）
5. 隔离区 purge 口径：现行只清超过 30 天保留期的条目，是否允许整块清空未定
6. 共享密码库是否预置默认端点：现行不配置即零网络请求，未定