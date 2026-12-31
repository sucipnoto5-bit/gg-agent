# GG-Agent MVP 开发日程（KPI 按天拆解）

> 周期：3 周（15 个工作日）
> 原则：每天一个可验证交付物；外部工具优先集成，不自研底层；安全红线从第一天就立住。
> 修订（issue #1 Muse 审核）：15 天保留，但改"保质排法"——三并行轨道 + 欠账前置 + 机器可验完成定义。
>
> 状态同步（2026-12-23，基线 main 56371cc，issue #86）：已落地且有代码/测试可查的勾选；部分完成、只验了 mock/CI、或待 Windows 真机（#40）/待 Sato 拍板的保持未勾并注明，不拿勾选冒充真机验收。Day 15 正式发版未达成（无 tag、无安装包）。

## 并行轨道（issue #1 决策项2 落实）

| 轨道 | 内容 | 负责 | 依赖 |
|---|---|---|---|
| T-后端 | core/M2/M3/M5 Python 模块 | 主 agent | 接口先定 |
| T-GUI | Tauri shell + React 页面 + 侧车 HTTP IPC | GUI agent（Day2 起并行） | ADR-0002 IPC 已定 |
| T-验证 | 合成 fixture 库 + spike（GARbro/LunaTranslator/VNDB/Translumo） | 验证 agent | 第1周前半 |

三轨接口先定（Day 2 前出 `docs/interfaces.md`），模块页面随模块交付，**不攒到 Day 14 一天整合**。

## 完成定义（每天交付的机器可验标准，缺一不算）

1. 代码 + 测试全绿（`uv run pytest` + `ruff check` + `safety_scan.py` 退出 0）
2. 合成样本证据（fixture 库覆盖当日功能的正/反例）
3. 文档同步（涉及模块 README / architecture / dev-schedule 勾选）
4. CHANGELOG fragment（`docs/changelog-fragments/<日期>-<slug>.md`，发版时合并，避免多 agent 冲突）

## 周1：地基 + 解压模块（M2 先行，因为它是后续所有模块的输入）

### 周1 前置 spike（T-验证轨道，各半天，验证不过立即换 fork/降级，不等 Day 12）

- [x] **spike-1 GARbro CLI 可用性**：停更两年半、无可调 CLI（社区 PR 未合）→ 验证能否命令行驱动 xp3 解包；不过则降级 KrkrExtract（已归档，只看思路）或自研薄解析 —— 结论已落代码：无可调 CLI，xp3 降级报告待自研薄解析
- [ ] **spike-2 LunaTranslator 自动化 API**：无文档化 API → 验证配置文件+spawn 驱动 HOOK 模式；不过则降级 Translumo（Apache-2.0 成品 OCR） —— 部分：配置对齐 + WebSocket 原文消费端已落地（#87，mock 验过）；真游戏 HOOK 出中文待 Windows 真机（#40）
- [ ] **spike-3 VNDB Kana API + Bangumi**：元数据免认证接口实测（限流 200/5min，批量排队缓存）；自己写薄客户端（第三方 Python 客户端均停更） —— 部分：VNDB Kana 客户端已落地（#84）；Bangumi 未接
- [x] **spike-4 合成 fixture 库入库**：构造嵌套包/改后缀包/CP932 文件名包/加密分卷/路径穿越包/zip bomb（`tests/fixtures/`，CI 可跑；真实样本只做本地手动验收） —— `tests/fixtures/` 生成器已入库
- [x] **spike-5 pan-engine 网盘引擎实测**（issue #3 / ADR-0003，半天到一天）：✅ 2026-12-21 夸克主链路全过——detect 吃整段文案/扫码登录+DPAPI 保存（凭证不出本机）/勾选下载到指定目录/队列持久化+断点续传/重复去重/CRC64+7z 完整性校验/日志脱敏（stderr 0 字节）；适配层 PanEngineClient 对真引擎协议兼容。**百度扫码链路与验证码形态（pendingCaptchas）后置，Day 7 前补测**。过了 → Day 6-7 走 pan-engine 适配层主路
- [x] **多网盘兼容性实测**（2026-12-21 补）：百度登录（App 扫码）+转存入队+下载启动验证（免费档限速 ~100KB/s，Owner 决定不跑完）；123 盘登录（App/微信扫码）+入队正常，下载受平台免费流量限制（5113 错误，平台限制非 bug）；Mega 免登录识别通过；123 出码需 1-2 分钟（qr_login 超时已放宽到 180s）。各 Provider 结论详见 issue #32 评论。待补：百度大文件完整下载、Luna 真机验证、打包

### Day 1：项目脚手架（已完成，欠账已清）
- [x] `uv init` 初始化 Python 包（gg-agent）
- [x] Tauri 2 脚手架（React+TS 前端 + Rust shell，`cargo check` 通过）
- [x] SQLite schema v1（core/db.py：八张表，含 op_log）
- [x] pytest 骨架 + CI（lint/test/build 绿；safety-scan 编码问题已修，见 issue #1 回复）
- [x] 侧车通信深化 → **移交 Day 2 GUI 轨道**（IPC 选型已定：本地 HTTP，ADR-0002） —— 侧车 HTTP API 已全量接线（docs/sidecar-api.md）
- **交付**：`gg-agent --version` CLI 可跑（已达成）；GUI 窗口显示后端版本号（Day 2 GUI 轨道达成）

### Day 2：安全护栏内核（core/safety.py）+ GUI 轨道启动
- [x] 备份函数：写前 copy2 + SHA256 记录
- [x] 校验函数：写后 SHA256 比对，不匹配自动回滚
- [x] 软删除：**盘类型前置检查**（网络盘/USB/超配额 → 拒绝回收站，走隔离区兜底，ADR-0002 决策四） —— 口径已更新：一律进自建隔离区（Windows 回收站不作默认），见 architecture.md §5
- [x] 隔离区实现：移动到 `隔离区/日期/` + 保留期 30 天 + op_log 记录路径（"日志可撤销"=移动而非删除）
- [x] op_log 落盘（append-only，所有破坏性操作必须过护栏）
- [x] 解压不可信包安全：先 list 校验/拒链接(junction)/跨层字节预算（zip bomb 总大小上限）/隔离目录核对/不自动执行产物
- [x] op_log 卫生：`-p密码` 不进进程命令行记录（7z 密码经 stdin 或临时 env 传递）
- [x] 测试：故意写坏文件→验证回滚→验证隔离区可复原→验证网络盘拒绝路径
- [x] **GUI 轨道并行启动**：`gg_agent/server.py`（FastAPI localhost-only + token 握手）+ Tauri spawn 侧车 + 路由骨架 —— 实际用标准库 HTTP 实现，未引 FastAPI（理由见 server.py 头注）
- **交付**：core 测试套件全绿；红线规则写进代码评审 checklist；侧车 HTTP hello-world 打通

### Day 3：解压调度器（M2 核心）
- [x] 魔数检测器（filetype.py/puremagic 的 MIT 魔数表打底 + 游戏封包 xp3/arc 扩展）
- [x] 不信任后缀测试：.jpg 改 .rar 的样本能正确识别（fixture 库）
- [x] 后端抽象层（ExtractorBackend 接口：list/extract/test）
- [x] 7-Zip 后端（7z.exe 外部进程调用，subprocess 封装；CP932 用 `-mcp=932` 或标准库 metadata_encoding）
- [x] 自研部分明确：编码判定 + 调度（patool 在 Windows 退化成看后缀、libarchive 不支持加密 7z/RAR——现成轮子确实没有，原判断对）
- **交付**：fixture 库 6 类样本（含改后缀伪装/路径穿越/zip bomb）→ 全部正确识别+安全解压

### Day 4：解压调度器续 + 嵌套解压
- [x] unrar 后端（RAR5 加密/分卷样本测试）
- [x] 嵌套解压编排：解压产物递归扫描→逐层处理（深度限制 5 层防死循环）
- [x] 分卷完整性检测（缺卷报告，不硬解压）
- [x] CP932 文件名转码（日文文件名乱码修复）
- **交付**：本项目真实汉化包（2-3层嵌套+改后缀）一键解压到四区目录

### Day 5：密码库（M2 收尾）
- [x] 内置密码字典（viko/ookkgg/1DMGAME/91acg 等实测密码，assets/pwd_dict/） —— 首批社区通用密码 2026-12-22 拍板落地，来源标注在 assets/pwd_dict/README.md
- [x] 密码匹配策略：文件名/站点模式/来源页提取
- [x] 用户自建密码库（core/crypto.py：DPAPI 加密，本地存储） —— DPAPI/钥匙串真机存取待 #40
- [x] 解压时自动试密码（字典命中即解压，未命中报告用户）
- **交付**：M2 完整闭环——下载包→魔数识别→密码匹配→嵌套解压→乱码修复；周评审

## 周2：下载模块（M1）+ Agent 编排 + MCP

### Day 6：下载引擎（M1-a）——pan-engine 适配层主路 + 直链保底（ADR-0003，spike-5 通过后）
- [x] **pan-engine 适配层**（主路）：stdin/stdout JSON 协议（protocol.json 52 方法）封装为 NetDiskDriver 实现；**锁版本**（单人维护+迭代快，协议变化挡在 M1 内部）
- [x] 适配层对账：pan-engine 数据目录/任务格式 ↔ GG-Agent op_log/四区目录；下载完成事件 → M2 解压入口；进度事件 → CLI/GUI 推送
- [x] aria2 集成（直链保底1：多线程/断点续传/进度回调） —— #63：RPC 多连接 + 标准库回退；#185：磁力/种子端点+GUI 接线，seed-ratio/seed-time=0 下完即停
- [x] 下载任务队列（SQLite：任务状态机 queued→downloading→done→failed） —— 后又升级为 jobs 持久化/取消/重试（#71）
- [ ] 链接健康检测（HEAD 请求+小字节试探，失效报告） —— 未实现（只有 m1_downloader README 里的规划行）
- **交付**：给定直链→aria2 下载→SHA256 校验→入游戏区；pan-engine 协议层单测通过（mock 进度事件）

### Day 7：网盘下载（M1-b）——三路降级链（ADR-0003：pan-engine 主路 + 直链保底 + 监控目录降级）
- [x] **主路**：pan-engine 适配（夸克+百度为主，galgame 资源大头；123/Mega 可选支持）——spike-5 验证项全过则走此路
- [x] **保底路1**：直链 aria2（Day 6 已交付，复用）
- [x] **保底路2（必交付）**：手动转存 + 本地监控目录模式（监控下载目录→新文件自动入队→SHA256→入区）——即使主路失败，Day 8 输入不断档
- [ ] **回退条件**：spike-5 不过（detect 识别错/DPAPI 凭证外泄/验证码流程不可用）→ 切回 Playwright spike + 监控目录保底（原路线，不拖到 Day 8） —— spike-5 已过，未触发回退
- [x] 适配器接口定义（NetDiskDriver：detect/parse_url/extract_code/login/download，三路同接口；pan-engine 的 detect 吃整段分享文案→provider/分享id/提取码，不用自研正则）
- [x] 凭证管理：扫码登录（startQR/pollQR）+ DPAPI 加密账号（**spike-5 审计凭证不出本机+日志脱敏**；DPAPI 导出恢复设计：重装/重置密码场景恢复码导出，issue #1 架构风险） —— 真账号扫码已在夸克/百度/123 实测，DPAPI 真机存取待 #40
- [ ] **产品文案红线**：明说只登自己的账号、下自己有权利的文件、速度取决于自己的会员（账号风控/验证码真实存在） —— README 已写明自备账号/合法权利口径，GUI 内文案未逐项核，保持未勾
- [x] UC/115/迅雷/飞猫后置 → **接入方案已定：OpenList 本地桥接**（81 驱动全覆盖，AGPL 边界+日志要求见 docs/channel-roadmap.md；排 v0.2.x） —— 已按此方案接入 OpenList 渠道（#43），各网盘真账号待逐个实测
- [x] 长期方向记录：接用户自装的 OpenList（AGPL，GG-Agent 只连 127.0.0.1 不碰凭证）——排 MVP 后评估 —— 已落地，不再是长期方向
- **交付**：夸克/百度链接全流程（detect→登录→转存→下载→解压→入区）**或** 保底路监控目录全流程；三路至少一路通

### Day 8：Agent 编排层（src/agent/）
- [x] Agent loop 骨架（任务接收→分解→工具调用→结果聚合→用户确认点） —— 实际形态：本地指令匹配 + 确定性流水线，未接外部模型
- [x] 工具注册表（M1~M5 模块能力注册为 Agent 工具）
- [x] 用户确认门（破坏性操作暂停等确认：删除/覆盖/修改）
- [x] 操作日志串联（Agent 每步决策落 op_log）
- **交付**：CLI 对话式跑通「下载→解压→部署」全链路

### Day 9：MCP server（Agent 对外接口）
- [x] MCP server（与侧车 HTTP 同构，stdio→HTTP 桥接，ADR-0002 决策一） —— 实际为 stdio MCP + 工具注册表，`gg-agent mcp <root>`
- [x] 暴露工具：search_resources/download/extract/deploy/cleanup
- [x] **cleanup 确认门设计**（issue #1）：MCP 只暴露「生成清理计划」+「执行已确认计划」两个工具，破坏性执行必须带确认 token，不给外部 Agent 直接删的通道
- [ ] 用 Claude Code/Cursor 实测连接（外部 Agent 操作 GG-Agent） —— 自写测试客户端端到端验过；商业 MCP 客户端实测未做
- **交付**：外部 AI Agent 通过 MCP 完成一次完整汉化流程演示（cleanup 走计划-确认两步）

### Day 10：四区目录 + 游戏库（M5 前半）+ 试打包（欠账前置，issue #1）
- [x] 四区制落地（下载区/解压区/游戏区/备份区，路径规范；**长路径统一规范化层** issue #1）
- [x] 游戏库索引（installed_games 表：扫描游戏区自动登记）
- [x] 存储分析（游戏区占用报告：大小/版本/最后游玩时间）
- [x] 垃圾文件识别（广告 txt/url 类，进清理候选不自动删）
- [ ] **试打包提前**（不压 Day 15）：PyInstaller onedir + 未签名包实测——撞杀毒软件几乎必然，**今天定下"外部工具内置便携版 vs 引导下载+哈希校验"策略**（issue #1：外部工具引导下载必须校验哈希） —— 部分：Linux PyInstaller 试打包跑通；外部工具分发策略（内置便携 vs 引导下载+哈希）与 py7zr 是否进安装包待 Sato 拍板
- [x] 模块页面随模块交付（GUI 轨道：游戏库页今天出，不攒 Day 14）
- **交付**：游戏库列表页（GUI）显示已安装游戏+占用统计；试打包产物+分发策略决定

## 周3：翻译集成（M3 路线A+C）+ 清理闭环 + 发版

### Day 11：翻译路线A（找现成中文）
- [ ] 资源搜索封装（web_search 流程固化：资源站→链接+密码提取） —— 部分：文案解析+排序已落地，在线数据源未接（API 如实 501）
- [x] 汉化质量排序规则（已通关验证 > 版本号匹配 > 下载量） —— 后升级为补丁类型优先（#84）
- [x] 版本兼容性检查（v1.0 本体 vs v1.3.1 补丁的存档兼容判断） —— 后升级为版本+发行版双查（#84）
- **交付**：输入游戏名→输出汉化资源清单（按质量排序）

### Day 12：翻译路线C（实时翻译集成）
- [ ] LunaTranslator 集成（外部进程+HOOK 模式配置自动化） —— 部分：配置对齐 + WS 原文消费端落地，真游戏待 #40
- [x] 引擎自动检测（进程特征→引擎类型→LunaTranslator 配置模板）
- [x] Ollama 翻译后端对接（本地 qwen2.5:7b，本项目实测可用） —— 日文→中文真机跑通过，完整工作流还在接
- [ ] 一键启动：检测引擎→配 Luna→选后端→拉起游戏 —— 转区启动降级链已落地（#85），Luna 一键启动待 Windows 真机
- **交付**：本项目游戏（Unity IL2CPP）实测实时翻译出中文

### Day 13：清理闭环（M5 后半）+ 卸载流程
- [x] 软删除清理（回收站 API，只碰：嵌套中间包/下载临时/垃圾文件/重复版本） —— 口径更新：自建隔离区 API，不走回收站
- [x] 清理预览 UI（清单+大小+逐项勾选，用户确认后执行）
- [x] 卸载二次确认流程（明示删除范围+回收站可复原提示） —— 明示范围+隔离区可复原
- [x] 本项目实测：汉化部署完成后的残留清理（对照本次手动流程） —— Linux 用例轮验过，Windows 真机待 #40
- **交付**：清理全流程 GUI 可跑；红线测试（确认零真删路径）

### Day 14：GUI 整合 + 稳定性
- [x] 前端五模块页面串联（React 路由：资源/解压/翻译/游戏库/设置）——**注：页面随模块交付（Day2 起 GUI 轨道），今天只做路由整合与联调，不新写页面** —— 实际交付八页（Agent/游戏库/获取游戏/解压/翻译工坊/存档/存储与清理/设置）
- [x] 进度实时推送（侧车 HTTP SSE/WebSocket：下载/解压/翻译进度，ADR-0002 IPC 已定）
- [x] 错误处理统一（失败重试/降级/用户报告三态）
- [x] 崩溃恢复（op_log 断点续跑：翻译/下载中断后接续；**op_log 需 operation_id 字段**，issue #1 架构风险——断点续跑建在不存在的字段上是空话，Day 2 schema 迁移补） —— jobs 中断对账标 interrupted 可重试（#71）；op_log 断点续跑未做全
- **交付**：GUI 完整走通「搜索→下载→解压→翻译→部署→清理」全流程

### Day 15：v0.1.0 正式发版（试打包已在 Day 10 前置完成，今天只做正式发版）
- [ ] 版本号语义化（SemVer：v0.1.0 = MVP 首个可用版）
- [ ] CHANGELOG 合并 fragments（`docs/changelog-fragments/` → CHANGELOG.md，多 agent 不冲突）+ 发版说明（中文，面向玩家） —— 未发布段与缺失 fragments 已补（#86），正式发版合并随 tag 一起做
- [ ] Windows 正式打包（Tauri build → MSI；Python 侧车 PyInstaller onedir；**分发策略按 Day 10 决定执行**：内置便携版 or 引导下载+SHA256 哈希校验）
- [ ] 安装测试（干净虚拟机：安装→首跑→全流程→卸载残留检查；未签名包杀毒软件白名单测试）
- [ ] GitHub Release 上传（tag v0.1.0 + assets + SHA256SUMS.txt）
- **交付**：v0.1.0 可分发安装包 + Release 页面

## KPI 度量（每周五评审）

| 指标 | 目标 | 度量方式 |
|---|---|---|
| 交付物完成率 | 每日交付物 100% 落地（按完成定义四条） | checklist 勾选 + CI 绿 |
| 测试覆盖 | core 模块 ≥90%，M2 ≥80% | pytest coverage |
| 安全红线违规 | **0 次**（任何真删/无备份写入） | op_log 审计 + CI safety-scan（AST+正则+全仓凭证） |
| 合成 fixture 通过率 | M2 解压 6 类样本 ≥95% | fixture 回归测试（CI 可跑） |
| 真实样本通过率 | M2 解压 ≥90%（本地手动验收集） | 手动验收记录 |
| 全流程耗时 | 下载→可玩中文 ≤ 用户手动操作的 1/3 | 本项目对照实测 |

## 里程碑

- **M0（Day 2）**：安全护栏闭环——core 四步（备份/校验/回滚/隔离区）+ 侧车 HTTP 打通
- **M1（Day 5）**：解压闭环——任何下载包一键到四区（fixture 6 类全过）
- **M2（Day 9）**：Agent+MCP——外部 AI 可操作 GG-Agent（cleanup 走计划-确认两步）
- **M3（Day 12）**：翻译闭环——本项目游戏实测实时中文（Luna 外部进程 or Translumo 兜底）
- **M4（Day 15）**：v0.1.0 发版——可分发安装包 + Release 页面（未达成：tag/打包/真机清单待 #40 与 Sato 拍板）

## 风险缓冲与降级路径（issue #1 落实：两条路都排，失败不断档）

- **网盘（Day 6-7，最大不确定项）**：**三路降级链**（ADR-0003）——主路 pan-engine 适配（spike-5 验证）+ 保底1 直链 aria2 + 保底2 监控目录，至少一路通；spike-5 不过即切回 Playwright+监控目录原路线；长期接 OpenList（用户自装，GG-Agent 只连 127.0.0.1）
- **LunaTranslator（Day 12）**：HOOK 冷门引擎可能失败 → 周1 spike-2 先验证；兜底 Translumo（Apache-2.0 成品 OCR）+ MORT（MIT）hook 显示端；Textractor 只做用户自备高级模式
- **GARbro（Day 3）**：停更两年半无可调 CLI → 周1 spike-1 先验证；降级 KrkrExtract（已归档只看思路）或自研薄解析；filetype.py/puremagic（MIT）魔数表打底
- **M4 内存修改**：MVP 内只读解析+备份（ADR-0002 决策三），CE 集成后置——"难度太大逐一讲"原则执行
- **打包分发（Day 10 试打包前置）**：未签名包撞杀毒几乎必然 → Day 10 定策略（内置便携版 or 引导下载+哈希校验），Day 15 只执行
- 每周五评审留 0.5 天缓冲，超时任务滚入下周首日
- **多 agent 协作**（issue #1）：schema 拆编号迁移（`core/migrations/NNN_*.py`）、CHANGELOG 用 fragments、依赖 PR 串行且 uv.lock 冲突重新 `uv lock` 不手合、CLI 拆子命令注册表、热点文件见 CONTRIBUTING 内部协作节