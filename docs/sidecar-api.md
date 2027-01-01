# 侧车业务 API 与 GUI 接线

Python 侧车（`gg_agent.server`）把后端服务层接成了 localhost HTTP API，React 七页
（Agent / 游戏库 / 获取游戏 / 解压 / 翻译工坊 / 存储与清理 / 设置，
以 `frontend/src/shell/model.ts` 的 `pages` 为准）直接用它。这份文档写端点、安全形状、开发模式怎么跑，以及哪些东西还没接——
没接的在 API 和 UI 里都明说，不拿占位冒充功能。

## 跑起来（开发模式，纯浏览器 + 侧车）

```bash
cd frontend && npm ci && cd ..
uv run python scripts/dev.py
```

打开 http://127.0.0.1:1420 即用，不用填任何密钥。token 每次启动自动随机
生成（`secrets.token_hex(16)`），脚本同时传给侧车和 Vite 代理，代理在
服务端注入 `X-GG-Token` 头；token 不进浏览器包、不打印、不落盘。
手工分开起时，两边环境变量 `GG_AGENT_TOKEN` 给同一串即可，网页里照样
不用填。侧车不在 8765 的话用 `GG_AGENT_SIDECAR_URL` 指过去。
Tauri 桌面壳不走这条路：token 由 Rust 侧车启动时生成，前端经 `sidecar_info` 取。

## 安全形状

- 只绑 `127.0.0.1`，每个请求都要 `X-GG-Token`，`secrets.compare_digest` 比较。
  持有 token 的就是本机 GUI，这不是多用户权限系统；下面的确认 token 防误点和重放，
  不是防 token 持有者本人。token 不进 URL 查询串，SSE 也是用 fetch 流带头订阅，
  没用带不了自定义头的 EventSource。
- 路径参数一律四区相对路径（`downloads/包.7z`、`games/游戏名`）。绝对路径、盘符、
  `..`、不在允许区、任一层是符号链接，全部在进服务层之前 422。例外是存档
  手选/remap 路径：存档天然在 AppData 等工作区外，允许绝对路径，但 `..`、
  符号链接、工作区/区根/backups 区/隔离区仍拒绝。服务层
  （`agent.tools` / `m5_library.uninstall`）自己还有一层核查，删除面不靠单层把关。
- 清理和卸载是计划 → 确认 → 执行。计划存在服务端（30 分钟过期），GUI 只能拿
  `plan_id`，改不了计划本体；确认 token 本地生成、一次性、绑定计划哈希，
  用的是既有确认门，没复制逻辑。执行过再重放同一 token 会拿到 409。
- 隔离区恢复和过期清理（issue #59）走同一套三步形状，确认 token 一次性、
  绑定计划哈希、10 分钟过期，计划单次尝试（失败也重新计划+确认）。
  `purge` 是文件真删的唯一入口：默认只清超过 30 天保留期的条目；带 `paths`
  点名可删任意条目（回收站式手动删除），带 `all: true` 清空整个隔离区；
  保留期不能通过请求改小。确认时除 `confirmed: true`
  还要显式 `acknowledge_permanent: true`，执行前后写 `op_log`
  （`quarantine_purge`）。真删本体只在 `core.safety.purge_quarantine_entries`，
  路径严格限定在已知隔离区根内，中间层链接、解析逃逸、计划后条目被换过
  都会拒绝/跳过；链接条目只删链接本身。
- 错误统一是 `{"error": {"code", "message", "details"}}`。`code` 给 GUI 分支，
  `message` 给人看。
- 解压密码只在内存里过手，不进 op_log、任务记录、SSE 事件或错误消息，
  全链路测试里专门断言过。

## 端点

| 端点 | 说明 |
|---|---|
| `GET /health` `/version` `/events` | 探活、版本、SSE 事件流（job/extract/cleanup/uninstall/library/pan/passwords） |
| `GET /api/status` | 版本、工作区、能力清单（没接的能力在这里明说） |
| `GET /api/workspaces` | 当前工作区 + 最近打开列表（存本机配置，见下「多工作区」）；已不存在的条目 `exists: false` 不悄悄删 |
| `POST /api/workspaces/open` | 切换工作区（`{path}`，只接受存在且可写的绝对路径）；有进行中任务 409 列明是哪些、不打断；成功后四区重建、旧计划失效、发 `workspace` SSE 事件 |
| `GET /api/files?zone=downloads` | 列某个区的文件 |
| `GET /api/library/games` · `POST /api/library/scan` | 游戏库列表（含资料字段与封面来源/尺寸，不带图数据）、扫描登记 |
| `GET`/`PATCH /api/library/games/<name>/meta` | 游戏资料与封面（issue #58）。字段 `maker`/`title`/`release_date`（YYYY-MM-DD）/`tags`/`memo` 只存本机库，PATCH 部分更新、未知字段与超限 422、`null` 清除。封面三档：用户手选 > 游戏目录 `cover.*`/`title.*` 等规则识别（文件名+尺寸规则，文件头验真不看后缀）> `source: "placeholder"` 占位信号。返回 `cover.data_url` 给 `<img src>` 直接用（前端只对 data:/blob: 取色，本地路径在浏览器/Tauri 里也加载不了），`width`/`height`/`aspect_ratio` 决定卡片宽高比。手选两种传法：`cover_path` 四区相对路径，或 `cover_data_url` 上传（解码 ≤700KB，前端先缩小）落工作区 `.covers/`；穿越/符号链接逃逸一律拒绝。不联网、不抓元数据 |
| `GET /api/library/storage` · `GET /api/library/junk` | 四区占用、垃圾候选（只列不删） |
| `POST /api/library/deploy` | extracted 目录部署到游戏区 |
| `POST /api/library/prelaunch` | 启动前体检（只读）：路径形状/权限/主程序挑选/PE 位数与导入表/引擎文件/存档/磁盘，每项严重度+人话+建议；可带 `exe` 指定主程序、`target_path` 预演部署路径。杀软隔离、运行库安装状态等真机项在 `manual_checks` 里如实列着，不给假绿 |
| `GET /api/library/locale-tools` | 转区工具探测（只读，#35）：LE/LR/Ntleas 装没装、关键文件齐不齐（杀软隔离信号）、profile 清单、运行库要求；没装给官方发布页引导+哈希校验提醒，不随包分发、不静默下载。工具路径可用 `GG_AGENT_LEPROC`/`GG_AGENT_LRPROC`/`GG_AGENT_NTLEAS` 或 `GG_AGENT_LOCALE_TOOL_DIRS` 指定 |
| `POST /api/library/launch/plan` | 转区启动计划（不执行）：`{game, exe?, mode?(auto/direct/locale), variant?, region?, timezone?, args?, tool?, exclude_tools?, run_as_admin?}`。生肉默认转区、补丁版先不转（C2）；繁中默认台湾区域、其余日区；降级链 LE（32 位）→LR→Ntleas→改系统区域只提示（C8），每环给命令或跳过原因；LE profile 的 Parameter 覆盖命令行 args 时明说。合并每游戏记忆（launch/profile） |
| `POST /api/library/launch` | 按降级链真启动（同 plan 参数 + `wait_seconds?`）：工具进程宽限期内非零退出自动降级下一环，全灭如实报+系统区域提示；成功方案记进每游戏记忆并更新 `last_played`。Windows 真机效果待 #40 验 |
| `GET`/`POST /api/library/launch/profile` | 每游戏启动记忆：区域/时区/工具/profile GUID/参数/管理员。GET 带 `?game=`，POST 部分更新、未知字段 422 |
| `POST /api/library/launch/feedback` | 回报启动结果 `{game, tool, outcome, error_text?}`：失败分类成人话（profile 解析/缺运行库/时区无效/杀软隔离/位数/权限）并给出排除该工具的下一环计划 |
| `POST /api/extract/plan` | 只读检查：格式/后端/清单/加密/缺卷/安全拦截原因。`container` 说包藏在哪儿（图种/MP4/PDF 等尾部拼包/自解压），`diagnosis` 给失败分类和下一步，`volume_repair` 给分卷改名修复计划，`name_changes` 和条目的 `mapped_name` 说 Windows 名字映射会改什么，`password_hint_sources` 只报密码候选的来源不报值；可带 `share_text` |
| `POST /api/extract/jobs` | 异步解压（可带密码、可 `deploy_as` 解完直接部署），202 + 任务。损坏包默认 422 带诊断，明确 `recover: true` 才逐文件救援，结果 `details` 里有救回/残缺/丢失清单。带 `pwd_library: true` 才会用社区密码库（见下面「社区密码库」），不带就不联网 |
| `POST /api/extract/volumes/verify` | 逐卷哈希校验（异步任务）：粘贴校验列表点名坏卷/缺卷/多余卷 |
| `POST /api/extract/volumes/repair` | 执行确认过的分卷改名计划：把计划的 `renames` 原样带回来，服务端重算对不上就 409，绝不覆盖已有文件 |
| `GET /api/passwords` | 密码库元数据（id/站点模式/来源/备注/创建时间）+ 凭证后端与内置字典实情 + 社区密码库指向哪个端点。**不解密**，连明文长度都没有 |
| `POST /api/passwords` | 加一条（`site_pattern`/`password`/`note?`），201。凭证后端不可用时 503，不降级明文 |
| `POST /api/passwords/<id>/reveal` | 唯一的明文出口，响应 `Cache-Control: no-store`，审计只记 id |
| `POST /api/passwords/<id>/delete` | 真删这条；Linux 上先清系统钥匙串里的真值，清不掉如实回 `keyring_cleared: false` |
| `POST /api/passwords/check` | 逐条试解密，只报哪几条读不了。显式的，因为解密可能弹钥匙串解锁 |
| `GET /api/jobs` · `GET /api/jobs/<id>` | 任务表落 SQLite 持久化（重启后还在）：`status`/`kind`/`since`/`until` 筛选 + `limit`（默认 100、上限 500）/`offset` 分页，回 `{jobs,total,limit,offset}`；侧车重启时上个进程未跑完的 queued/running 标 `failed`/`interrupted` 可重试 |
| `POST /api/jobs/<id>/cancel` | 协作式取消：queued 立即 `cancelled`（200），running 置取消事件等检查点停下（202，`cancel_requested=true`）；已 cancelled 幂等 200，done/failed 409。检查点覆盖下载逐块、解压逐成员/子进程 kill/层边界；py7zr 单包内、部署拷贝中途停不下，晚到的取消按 done+说明处理，不假装即时 |
| `POST /api/jobs/<id>/retry` | 只重试 failed/cancelled，用原参数新建任务带 `retry_of`。密码/提取码不落库：extract 可在 body 带 `password`，网盘任务要把分享文案重新贴在 `text` 里；磁力/种子任务（#185）链接本身落了 params，直接复用重试，#124 旧任务行没存链接的回 `retry_unsupported`；同步校验不过直接回那个错误，不造注定失败的任务行。社区密码库的开关（`pwd_library` / `share_typed_password`）同样不落库，重试时重新带 |
| `POST /api/jobs/<id>/share-password` | 把这次解压用的密码分享到社区密码库，只收任务 id。密码取自解压成功时留在侧车内存里的 30 分钟短期凭据；没有凭据 409 `no_offer`，已分享 409 `already_shared`，没配端点 503 `not_configured`，端点在冷静期 503 `cooldown`（message 带冷静期时长，不发请求），服务端没收下 502 `share_failed`（被限速时 message 里带要等多久；其余原因写成人话，不透出内部状态词） |
| `POST /api/jobs/<id>/remember-password` | 把这次解压用的密码存进本机密码库，站点模式先填压缩包名。已存过 409 `already_remembered`；没有凭证后端 503，不降级明文 |
| `POST /api/downloads/detect` | 文案里识别直链、磁力、.torrent（URL/本机路径）和网盘链接+提取码 |
| `POST /api/downloads` · `GET /api/downloads` | 直链下载任务（续传/校验/进度）、任务列表。`text` 里的 magnet: / .torrent URL / 本机 .torrent 路径走 aria2 BT 通道（#185）：route=magnet/torrent，元数据与内容合并为一个任务，seed-ratio=0/seed-time=0 下完即停播；只下用户自备链接，不内置资源站不做磁力搜索；没装 aria2c 回 501 `aria2_not_configured`（BT 无标准库回退）。链接本身落 params 供重试；冷门资源等 peers 属实情，任务消息里如实区分元数据/内容两阶段 |
| `POST /api/downloads/qr/start` · `GET /api/downloads/qr/poll?provider=&qr_id=` | 网盘扫码登录（没配 pan-engine 回 501）：出码回 `{id,image,hint}`，`image` 是 PNG dataURL、可能为空；拿 `id` 轮询，`state` 是 `waiting/scanned/confirmed/expired/rejected`，只有 `confirmed` 算登录生效（带回 `account`，不含令牌） |
| `GET /api/downloads/qr/status` | 验证码挂起列表 `{pending}`（下载途中网盘要验证码时用），不是扫码登录进度 |
| `POST /api/cleanup/plan|confirm|execute` | 清理中间文件，可勾选子集，进隔离区 |
| `POST /api/uninstall/plan|confirm|execute` | 卸载游戏，存档在删除面内会拒绝执行 |
| `GET /api/quarantine` | 隔离区条目：原路径/原因/时间/大小/所在区、是否过期、能否恢复；孤儿 `.meta` 只报计数 |
| `POST /api/quarantine/restore/plan|confirm` + `POST /api/quarantine/restore` | 恢复一条：计划→确认→执行，原处已有文件 409 拒绝覆盖（`SafetyError` 原样返回） |
| `POST /api/quarantine/purge/plan|confirm` + `POST /api/quarantine/purge` | 真删过期条目（可勾选子集）：二次确认+一次性 token+`op_log`，未过期不删 |
| `GET /api/library/games/<name>/saves` | 存档多位置：登记（scan/manual）+ 目录外探测（VirtualStore/Ren'Py 双写/Documents 含 OneDrive 候选/AppData/LocalLow，命中全列），每处 kind/source/exists/文件数/字节 |
| `POST /api/library/games/<name>/saves/locations` | 手选登记存档位置（`{path}` 四区相对或绝对路径，穿越/链接/区根拒绝） |
| `POST /api/library/games/<name>/saves/backup` · `GET .../saves/backups` | 多位置全收打 zip 到 `backups/<游戏>/`（manifest.json 带版本/时间/每位置来源/逐文件 SHA256，拷走即导出）；列表标每包是否有效 |
| `POST /api/library/games/<name>/saves/restore/plan|confirm` + `POST .../saves/restore` | 三段式恢复：计划步验包哈希、默认只恢复到已登记/探测位置（导入包须 `targets` 显式 remap，不按 manifest 路径直写）；一次性 token 绑定计划哈希；执行前再验哈希、先打 pre-restore 快照、旧目标整棵进隔离区、写后逐文件复验。哈希不符 409、包内穿越 422 |
| `GET /api/values/inspect?path=` | 存档只读解析（#260 D1，复用 save_inspect）：格式识别 / 字段提取 / SHA256，路径收工作区四区相对路径，目录或单文件都行 |
| `POST /api/values/preview` | 数值修改计划卡（只读，不落盘）：`{spec 或 spec_path, save 或 save_dir（配解读说明的 save_file）, changes 或 template}`。按解读说明（显示标签→真实存储路径→类型/换算）逐条定位校验，找不到键 / 类型不符 / 出范围 / 换算不整除就 422 把问题一次说全，绝不猜、绝不静默跳过。计划存 `.gg-agent/plans/`，界面确认后走 `/api/agent/mcp-plans/confirm` 签发一次性确认码 |
| `POST /api/values/apply` | 带确认码执行（`{plan_id, confirmation_code}`）：备份到 `backups/value-engine/` → 原子写入 → SHA256 前后校验 → 失败自动回滚 → 写完重读逐字段复验，对不上自动还原。执行参数取自服务端计划存档（确认码只开门不带参数），一次性、不能重放；全程 op_log。只支持明文 JSON 存档（RPG Maker `.rpgsave` / 通用 JSON），二进制格式如实拒改 |
| `POST /api/values/rollback` | 按备份还原（`{save, backup, sha256_before}`，都是四区相对路径）：备份 SHA256 与申请时记录对得上才覆盖，还原后逐字节一致；对不上 422 拒绝、不动文件 |
| `POST /api/translate/parse-share` | 路线A 文案解析 + 候选质量排序 |
| `POST /api/translate/engine` | 引擎检测 + Luna 配置预览 |
| `POST /api/translate/search` | 501：在线搜汉化还没有资源站源 |
| `POST /api/vndb/match` · `POST /api/translate/patch-check` | VNDB 数据源（#84）：Kana API 标题匹配（限流自律、缓存、匹配置信度，查不到/限流回 200+status 降级）；补丁类型标注（人工/AI 润色/纯机翻/未知）+ 版本与发行版双查 |
| `GET /api/translate/luna-ws/status` · `POST .../luna-ws/probe|start|stop` | Luna WebSocket 原文消费端（#87）：探活/启动/停止/状态，清洗去重、HOOK 判定降级；mock 服务验过，Luna 真游戏原文待 Windows 真机 |
| `POST /api/translate/luna-config-form` | Luna 配置表单数据（对齐上游真实 schema） |
| `GET /api/translate/glossary?game=…` · `PUT /api/translate/glossary` | 每游戏术语表（#240 E 线）：读写游戏目录 `glossary.json`（术语 → 固定译法，≤2000 条；PUT 传空对象即清空）。整包机翻开始时注入提示词并做译后校验，漏翻计 warning；文件坏了 422 明说，不带病开跑 |
| `POST /api/translate/pipeline/start` · `GET .../status` · `POST .../cancel|rollback` · `GET .../sample` | Ren'Py 整包机翻流水线（#240 T1）：启动前批量翻 `game/tl/<模板>/` 并写回独立 `gga_<目标>` 目录，不经 Luna、不碰运行时文本；断点续翻（重启/取消/部分失败后只补没翻完的）、失败如实计数、回滚把补丁整体移进 `backups/translate-pipeline/`（只移动不删）、抽检随机列原文/译文。质量线（#240 E 线）：后端拒答如实检出（多语言措辞/复读原文/空译），先减半批次去上下文重试，主后端连续 N 批拒答/失败自动切下一个启用后端（N 在 `POST /api/translate/backends` 的 `chain.refusal_threshold` 配，切换与重试事件进 SSE `translate_pipeline`；status 快照带 `warnings` 质量警告数）；占位符/标签校验失败可选单条重试（`chain.retry_invalid`）。progress 轮询 status，SSE 同步广播。只支持 Ren'Py（需先有翻译模板），GUI 未接 |
| `GET /api/downloads/pan-providers` | 网盘清单（#162 各网盘独立登录，不走中转）：每家登录方式与可用状态 |
| `POST /api/downloads/qr/start` · `GET .../qr/poll` · `GET .../qr/status` | 百度/夸克/123 扫码登录出码/进度/验证码挂起列表 |

长任务跑后台线程，进度经 SSE 推，任务表也能轮询。清理/卸载同步执行但发 SSE 事件：
同盘移动通常瞬间完成，跨盘大游戏会占住那一个请求线程，其它请求不受影响。
真觉得慢了再把它们也挪进任务表。

下载的进度是真字节数。解压的进度只到「第几层、哪个包」——7z 外部进程的百分比
没接，UI 也就不编百分比。

### 外部壁纸仓库

外部导入壁纸统一存当前工作区 `.wallpapers/`（索引 `index.json`），不再塞进浏览器 IndexedDB；
切换工作区后跟随新工作区。内置壁纸是前端静态资源，不进入本仓库，因此删除接口永远碰不到内置壁纸。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/wallpapers` | 列出仓库内的外部壁纸（`items`：id/name/kind/mime/size/poster/width/height） |
| POST | `/api/wallpapers/upload?name=…&kind=…&width=…&height=…` | 请求体为原始二进制流（非 JSON，不受 `MAX_BODY_BYTES` 限制），分块落盘到 `.part` 后原子改名；上限 16 GB（远超 1 GB），磁盘余量不足返回 `disk_full` |
| POST | `/api/wallpapers/meta` | `{id, poster, width?, height?}` 写入首帧缩略图 data URL（≤900KB 字符且须 `data:image/` 开头） |
| GET / HEAD | `/api/wallpapers/{id}/file` | 从磁盘流式返回媒体，支持 `Range: bytes=start-end`（`206` + `Content-Range`）与 `416`；除 `X-GG-Token` 外仅本端点允许 `?token=`（供 `<video src>` / CSS `url()`） |
| POST | `/api/wallpapers/delete` | `{id}` 启动后台卸载任务并立即返回 `202 {job}`（同壁纸重复提交幂等返回同一任务）；先标记卸载中拒绝新流并中断进行中的媒体流以释放文件句柄（防 Windows `WinError 32`），再经 `core.safety.recycle` 软删除进 `.quarantine`，成功后移出索引。`?sync=1` 保留同步 `{ok, id}` 兼容模式；未知 id 返回 `404 not_found` |
| GET | `/api/wallpapers/jobs` / `/api/wallpapers/jobs/{job_id}` | 查询卸载任务进度（`status`: `queued/running/done/error`、`progress` 0–100、`stage`、`error`、`error_code`）；失败如 `file_in_use` 时保留仓库索引，可重新提交重试 |
| POST | `/api/wallpapers/site/begin` | 网页类 Wallpaper Engine 壁纸（`project.json` 的 `type=web`）整站导入会话：`{name}` → `201 {id, site_key, name}`；文件落 `.wallpapers/sites/<id>/`，提交前不出现在列表里 |
| POST | `/api/wallpapers/site/{id}/file?key=…&path=…` | 请求体为单文件原始二进制流（XHR `upload.onprogress` 报真实字节进度）；`path` 为站点内相对路径，仅允许白名单网页/媒体扩展名（拒绝 `..`、绝对路径/盘符、反斜杠、隐藏文件、`.exe` 等），单文件/整站上限 16 GB；项目根 `project.json` 原样上传（壁纸自校验要读） |
| POST | `/api/wallpapers/site/{id}/commit` | `{key, name, entry, poster?, width?, height?}` 校验入口 `.html` 存在后落 `kind: "web"` 索引条目（`entry`、`site_key`、`files`），返回 `201 {item}`；入口缺失返回 `missing_entry` |
| POST | `/api/wallpapers/site/{id}/abort` | `{key}` 中止会话并把半截站点目录 `recycle` 进 `.quarantine`，索引不落条目 |
| GET / HEAD | `/api/wallpapers/{id}/site/{site_key}/{rel}` | 网页壁纸站点静态资源。**iframe 内资源请求带不了 `X-GG-Token`，鉴权=路径里随机的 `site_key`（能力 URL）**，只读 GET/HEAD、校验条目 `site_key` 与路径都在站点目录内，非入口 HTML 一律带 CSP（`connect-src 'self'`、`frame-src 'none'`、`object-src 'none'`）、`nosniff`；音视频支持 Range（`206`/`416`），HTML 响应会注入宿主属性桥（按 `project.json` 的 `general.properties` 默认值调用 `wallpaperPropertyListener.applyUserProperties`，模拟 Wallpaper Engine 宿主）且 `no-store` |

网页类壁纸删除走同一个 `POST /api/wallpapers/delete` 后台任务：整目录 `recycle` 进 `.quarantine`，并复用 `stream_guard` 等静态资源流归零后再搬移（防 Windows 文件占用）。

网页壁纸由独立源（侧车 `http://127.0.0.1:8765` 直连，不经 Vite 1420 同源代理）的 `sandbox="allow-scripts allow-same-origin"` iframe 加载（无 `allow-top-navigation` / `allow-popups`）；壁纸脚本与主应用不同源，读不到父页与内存 token，且 CSP `connect-src 'self'` 阻断外网/本机其他服务探测。

## 密码库

解压页下面就是密码库，没另开一个 tab：加密包解不开的那个瞬间，人就在这一页，
失败提示直接把他引到加密码表单。加完重新点解压，侧车会按文件名匹配站点模式
自动试（命中的先试），同站的包以后不用再填。

几个刻意的形状：

- **列表不解密。** 打开页面不该弹钥匙串解锁，也不该把整库明文拉进浏览器内存。
  明文长度也没存——存了就等于在密文旁边漏一小块信息（迁移 004 只加了备注列）。
- **坏记录逐条跳过。** 重装系统后 DPAPI 密文会失效，钥匙串条目也可能被手动删掉。
  以前 `candidates()` 逐行 decrypt 没 try，一条坏记录能让整库在解压时静默失效；
  现在跳过它自己，条数记进 op_log 并带在 `password_required` 的 details 里，
  GUI 里点「检查可读性」能把它们找出来删掉。
- **删除是真删，而且删干净。** 密码条目不是文件，不走隔离区。Linux 上真值在
  系统钥匙串、库里只有引用，所以删除会先 `secret-tool clear`，不然库里干净了、
  钥匙串里还留着孤儿明文。
- **明文只从 reveal 出，一次一条。** GUI 显示 20 秒自动藏起来，不进
  localStorage、不打日志，也不提供复制按钮（剪贴板会被别的应用读到、还可能
  同步出去；真要复制就自己选中复制）。
- **内置字典首批内容已落地。** 侧车启动时读 `assets/pwd_dict/builtin.json`
  （`GG_AGENT_BUILTIN_PWD_DICT` 可指别处），首批社区通用密码已随 2026-12-22
  拍板进仓库，内容与来源逐项标注在 `assets/pwd_dict/README.md`；文件不在就是
  空字典，文件坏了按空字典跑并在状态里报错，不拖垮解压。找文件的顺序是
  源码仓库 → 打包产物（`_internal/assets/`，`release.yml` 用 `--add-data` 放进去的）
  → 包内 assets。以前漏了打包产物这一处，发布版里字典明明打进去了却按空字典跑
  （`/api/passwords` 自报 0 条）。wheel 本身不含仓库 `assets/`，这一点没变。
  本机没有凭证后端时（macOS、没装 `secret-tool` 的 Linux）用户库读不了，但内置
  字典不依赖钥匙串，照样试，命中记为 `builtin`。本地字典文件（`*.txt` 字典攻击）、
  社区密码库（见下）与可选的共享密码库指纹查询（只发文件 MD5，
  `endpoints.json` 不配置即零网络请求）也都接了，顺序是密码本 → 本地字典 →
  社区密码库 → 共享库，上一级命中就不碰下一级。细则同见该 README。
- **没凭证后端就存不了。** Linux 没装 `secret-tool` 时加密码回 503 并说明原因，
  密码只能每次填在解压表单里。我们不会退而求其次存明文。

### 社区密码库

匿名的小服务（`services/pwd-library`，Cloudflare Worker + D1），存「压缩包指纹 →
密码」，靠用户解压成功后分享攒起来。设计取舍见 `docs/adr/0004-community-pwd-library.md`。
侧车这边只做三件事，全部要界面带 `pwd_library: true` 才发生，别的调用方（Agent/MCP、
CLI）不带这个标记就不联网：

- **查。** 前面几级都没中时，发哈希前 4 位取回一个桶，在本地按完整哈希筛，当候选
  去试。命中记为 `password_source: "community"`。连接和读取的 socket 超时设为 5 秒，
  不是整次解压或整次请求的总时限。遇到网络错误后，同一来源（协议、主机和端口）
  10 分钟内不再请求。`password_required` 的 details 可带 `community`，`lookup` 是
  `miss` / `rate_limited` / `unreachable`。被限速且收到有效的 `Retry-After` 时另带
  `retry_after` 秒。开关没开时没有 `community` 字段。
- **传。** 解压成功后，按开关自动分享。密码是从分享文案、包注释、包内/包旁说明里
  抽出来的算「公开口令」，开关一开就自动传；用户手输的要另带
  `share_typed_password: true`。密码来自密码本、内置字典、本地字典、社区库的不传。
  结果里回 `password_share`（`kind` / `shared` / `auto` / `offer` / `reason`），
  里面没有密码。
- **回报。** 社区库给的候选，命中报能用、之前试过的报不能用；全部试错也报（解压
  随后失败也照报），不然坏条目下架不了。后台线程里发，不拖任务。

任务结果、任务记录、op_log、错误消息里都没有密码。两个按钮走两个端点
（`share-password` / `remember-password`），只收任务 id，密码取自解压成功时留在侧车
内存里的短期凭据。自动分享成功时不留凭据，`offer` 为 false；手动分享成功后立即移除
密码字段，再点分享回 `already_shared`，此后不能再从该任务存入本机。先存本机再分享仍可用，
只存本机时临时密码保留到分享成功、切换工作区、侧车退出或 30 分钟到期。HTTP 事件循环
会清理过期记录，不要求再发一次请求。

端点从哪来：环境变量 `GG_AGENT_PWD_LIBRARY_URL`，其次
`assets/pwd_dict/community.json`（`{"endpoint": "https://…"}`），都没有就是不联网。
只认 https，本机回环的 http 只给自建和测试用。`GET /api/status` 的
`capabilities.pwd_library` 和 `GET /api/passwords` 都回端点和它的来源，界面照实显示。
算键要把整个压缩包读一遍（大包几秒），结果按路径/大小/修改时间缓存，重试不重算。

Windows DPAPI 的真存取、GNOME Keyring 的解锁提示和 `clear` 退出码都还没在真机
上跑过；Linux 这边用假 `secret-tool` 验了完整协议链路（见下面的测试）。

### 隔离区

枚举口径和存储统计一致：根目录 `.quarantine`（清理/卸载）+ 各区
`<zone>/.quarantine`（解压残留），条目是 `<隔离区>/<日期>/<名字>.<hash>`
加同名 `.meta`（原路径/原因/时间）。更深层的 `.quarantine`（嵌套解压在
`extracted/<游戏>/` 下留的）存储统计也不计，本切片不枚举、不真删。
隔离区根或日期层是符号链接时整根/整层跳过并在 `warnings` 里明说，
绝不顺着链接列或删区外文件。

- **列表** `GET /api/quarantine`：每条带 `path`/`id`（隔离区相对路径，
  恢复计划认这个）、`original`、`reason`、`ts`、`size`、`zone`、
  `quarantine`、`expired`、`restorable`/`restore_blocked_reason`、
  `conflict`（原处已有文件）。缺 `.meta`、原路径不在当前工作区四区内
  （工作区搬过家）的条目 `restorable: false` 并说明原因，不按后缀猜
  新位置。恢复后留下的孤儿 `.meta` 不进条目列表，只报计数，过保留期
  由 purge 一并清。
- **恢复** `restore/plan`（`{"path": ...}`）→ `restore/confirm`
  （`confirmed: true`）→ `POST /api/quarantine/restore`
  （`plan_id` + `confirmation_token`）。执行时复核条目身份没变、
  原路径仍在四区内且祖先层无链接；原处已有文件（包括断链符号链接）
  回 409 `restore_conflict`，消息就是 `safety.restore()` 的
  `SafetyError` 原文「原处已有文件，拒绝覆盖」，不覆盖。成败都写
  `op_log`（`quarantine_restore`）。
- **清理** `purge/plan`（`{}` 全部过期条目，`{"paths": [...]}` 点名任意条目，
  `{"all": true}` 整个隔离区）
  → `purge/confirm`（`confirmed: true` + `acknowledge_permanent: true`）
  → `POST /api/quarantine/purge`。删选中的条目连同其 `.meta`（含孤儿 `.meta`）；
  请求里带 `retain_days` 想改小保留期还是 422。执行时逐条
  复核位置/身份（手动删除不受保留期限制），计划后变过的跳过并在 `skipped`
  里说明，单条失败进 `failed` 不拖死整批；`op_log` 先写 `started` 再真删，
  写不进去就不删。
- 存储页「隔离区」卡片还没接（前端切片），`status` 的
  `capabilities.quarantine` 里如实标了。

## 还没接的，别误会

- **网盘**：`GG_AGENT_PAN_ENGINE` 没配置时网盘链接直接 501 说明，不假装入队。
  配置了就走既有 `PanEngineClient`，协议用 mock 引擎在测试里验过，
  真账号扫码和百度都待真机。任务结果说的是 `submitted`（交给了引擎），不是下好了。
- **其余网盘独立登录**（阿里/UC/天翼/移动/115/GDrive/OneDrive/Dropbox/PikPak）：
  模块待接，清单接口如实标 ready=false；上游跟进见 docs/pan-login-upstreams.md。
  OpenList 中转已弃用（#162），`/api/openlist/*` 端点已下架。
- **LunaTranslator**：引擎检测、配置预览、WebSocket 原文消费端（#87）是真的，一键启动与真游戏原文待 Windows 真机。
- **在线搜汉化**：没有资源站 fetch 源，501。贴文案解析那半边是真的。
- **M4 数据修改**：后端还没实现，这轮没放假页面。
- **几个后端已接、GUI 入口还没接的**：多工作区切换、隔离区
  存储页卡片——API 都在上面端点表里，前端切片待做，不冒充界面上已有。
- **Tauri spawn**：Rust 代码写了（见下），没在 Windows 上跑过。
- **aria2 限速与队列**（#37 提的）：未实现。

## 多工作区（issue #60）

最近打开列表存本机配置文件 `workspaces.json`（`{version, last, recent[]}`，
倒序去重最多 10 条，原子写）：Windows `%APPDATA%\gg-agent\`、macOS
`~/Library/Application Support/gg-agent/`、Linux `$XDG_CONFIG_HOME/gg-agent/`
（没设就 `~/.config/gg-agent/`）；`GG_AGENT_CONFIG` 可直接指定文件路径。
侧车和 Tauri 壳读同一份：启动优先级是 `GG_AGENT_WORKSPACE` 环境变量 >
配置里上次打开的 > `~/GG-Agent`；配置记的目录已不存在/不可写时退回默认，
来源在启动行 `GG_AGENT_WORKSPACE_SOURCE=` 和 `GET /api/workspaces` 的
`source` 里如实报。

切换语义安全优先：`POST /api/workspaces/open` 只接受存在且可写的绝对路径
（不存在 404、不自动创建，免得打错字建出空工作区；不可写/四区名被文件占
422）；有 queued/running 任务或清理/卸载/部署正在执行时 409
`workspace_busy` 并在 `details.running_jobs` 列明，不擅自打断。切换成功后
重新初始化四区、旧工作区的清理/卸载计划全部失效（`invalidated_plans`
计数）、监控目录跟到新 downloads 区、发一帧 `workspace` SSE 事件，界面
整页刷新。路径含非英文段落时响应和事件都带 `path_non_ascii` warning，
判法与文案和启动前体检（#41）同口径，只提示不拒绝。打开当前工作区是
幂等 no-op（`switched: false`）。

## Tauri

`src-tauri/src/main.rs` 启动时 spawn 侧车，从子进程 stdout 读
`GG_AGENT_PORT=` / `GG_AGENT_TOKEN=` 两行（侧车只在 `GG_AGENT_EMIT_TOKEN=1`
时报 token，这根管道归父进程独占），前端经 `sidecar_info` 命令拿地址和 token，
只存内存。退出时 Rust 收掉子进程。

侧车怎么找：`GG_AGENT_SIDECAR_EXE`（打包产物，PyInstaller/externalBin 还没做）优先，
否则 `GG_AGENT_PYTHON` 或 PATH 里的 `python -m gg_agent.server`，
仓库开发时再给 `GG_AGENT_SRC=<repo>/src`。工作区没给 `GG_AGENT_WORKSPACE`
时，壳读本机配置里上次打开的（见上「多工作区」）经环境变量交给侧车，
配置位置与侧车同口径。

macOS arm64 上跑通过（2026-12-21，`cargo build --locked --features custom-protocol`
出的调试包，`GG_AGENT_PYTHON` + `GG_AGENT_SRC` 指向仓库）：spawn 命令、读 stdout 三行、
正常退出收子进程三处都正常。侧车只绑 `127.0.0.1` 随机端口；token 不出现在命令行和
进程环境里；无 token、错 token 都是 401。Windows 还没有真机跑过。

关窗即退出（#40「关窗回收」项）：正常退出收侧车挂在 `RunEvent::Exit` 与
`ExitRequested` 两处；Windows 实测关窗（WM_CLOSE/SC_CLOSE）后壳进程可能不走
Exit，最后一个窗口 `Destroyed` 时显式 `exit(0)` 兜底——三平台口径统一：
关窗 = 壳退出 = 侧车被收。看门狗仍在壳被强杀（不走正常退出）时兜底。

应用被强杀（崩溃、强制退出）时侧车靠父进程看门狗自退（issue #54）：
壳 spawn 时设 `GG_AGENT_PARENT_PID=<壳 PID>` + `GG_AGENT_WATCH_STDIN=1`，
并把侧车 stdin 接成管道、写端握在自己手里从不写入。壳无论怎么死，
操作系统都会关掉写端，侧车读到 stdin EOF 就关服务（主信号，没有 PID
复用问题）；父 PID 每 1 秒轮询是第二道，校验叠了 POSIX 的 ppid 被接管
判定、Linux `/proc` 的 comm+starttime 指纹、Windows 进程句柄
WaitForSingleObject + 创建时间/映像路径指纹，探活不确定时按活着算、
不误杀。macOS 没有进程指纹，靠 ppid 变化 + stdin EOF；被看的不是直接
父进程（中间隔 bootloader）且无指纹时 PID 复用理论上能让侧车多活，
Tauri 场景有 stdin 信号覆盖。手动启动的独立服务不带这两个标记，
父进程消失不受影响。Linux 已真进程回归（强杀父进程/父进程正常退出
没收子进程/仅 PID/仅 stdin/手动模式/正常 SIGTERM，断言进程退出且端口
释放，`tests/test_sidecar_parent_death.py`）；Windows、macOS 的异常
退出路径待真机复验。浏览器中已从主窗口打开独立窗口，测试了指令、
入库预检、取消和跨窗口任务显示；macOS 第二个原生窗口未验证。

## Agent 工作区

Agent 窗口优先走 ACP 内核（`codebuddy`、`atomcode`、`dsh`、`codex`、`claude`、`gemini`），
无可用内核或内核不可用时降级本地指令。入库先查 `files`，用 `extractPlan`/`games`
核对文件与目标；确认后再次预检，再调用 `extractJob` 并传入 `deploy_as`。侧车任务返回
`result.deployed.path` 后，发起窗口在对话仍保留时调用 `prelaunch`。体检结果与部署结果分开。
`/events` 共享的是任务，不是聊天记录。分享识别只调用 `detect`，不会自动请求下载。

| 方法 / 路径 | 请求体与说明 |
|---|---|
| `GET /api/agent/kernels` | 本机可用与已知内核列表（含 `available`、`install_hint`） |
| `POST /api/agent/sessions` | `{kernel_id?, model_id?}` 建会话；返回 `{session}`（含 `model_id`、`models`） |
| `GET /api/agent/sessions/{id}?after_seq=` | 增量拉取 `events` 与 `status`（`after_seq` 须为非负整数） |
| `POST /api/agent/sessions/{id}/prompt` | `{text, handoff?}` 发指令；`handoff` 可选、≤24000 字，只在新会话首轮注入一次 |
| `POST /api/agent/sessions/{id}/model` | `{model_id}` 会话内切模型（非 running 状态，模型须在列表内） |
| `POST /api/agent/sessions/{id}/permission` | `{request_id, option_id?}` 回应权限卡（`option_id=null` 为拒绝） |
| `POST /api/agent/sessions/{id}/cancel` / `close` | 取消当前轮 / 关闭并回收内核进程 |
| `GET /api/agent/mcp-plans` | Agent 计划卡待确认清单（#179 两段式）：`{plans:[{plan_id,kind,summary,fields,warnings,needs_password,created,expires,confirmed}]}`，未执行/未取消/未过期才列出 |
| `POST /api/agent/mcp-plans/confirm` | `{plan_id}` 用户确认：标记已确认并签发一次性确认码，返回 `{plan_id, confirmation_code}`（404 `plan_not_found` / 409 `plan_already_executed`） |
| `POST /api/agent/mcp-plans/cancel` | `{plan_id}` 取消：作废未用确认码，零落盘，返回 `{plan_id, cancelled}` |

MCP 工具 `download_plan/extract_plan/deploy_plan` 出卡（只读零落盘）→ 用户在
Agent 页确认卡点「确认并下载/解压/入库」拿到一次性确认码 → 把码发给 Agent →
`*_execute(plan_id, confirmation_code)` 执行；参数取自服务端存档（Agent 改不了），
无码/错码/重放/过期/取消一律拒绝且零写入。状态存工作区 `.gg-agent/plans/`（文件制），
HTTP 侧车与 MCP stdio 进程共享；`cleanup` 的确认码也落盘（`.gg-agent/cleanup-codes/`），
修复了界面签发、MCP 进程执行时内存对不上的跨进程缺口。

交接测试步骤与验收清单见 [agent-handoff-testing.md](agent-handoff-testing.md)。

## 测试

- `tests/test_sidecar_api.py`：全部走真 HTTP。攻击用例（无/错 token、路径穿越、
  符号链接、确认 token 伪造与重放、SSE 慢客户端灌满队列）+ 直链下载生命周期 +
  mock pan 边界 + 存档门，再加一条真进程全链路：真 7z 头部加密包经 HTTP
  计划→解压→部署→扫描→引擎检测→清理计划/确认/隔离区，SSE 事件也断言。
  没装 7-Zip 时真包用例 skip，不假绿。
- `tests/test_password_vault.py`：真 7z 头部加密包走完整条——没密码 422 →
  API 加密码 → 塞一条坏记录 → 不带密码自动匹配解开，明文在任务/SSE/op_log/
  数据库文件里都断言不存在。内置字典另有一条：测试现造的字典文件真能开包。
  Linux 上还有一条不注入 crypto 的真进程用例，假 `secret-tool` 验默认后端
  从 PATH 查找、引用落库到删除清钥匙串。真钥匙串和 DPAPI 待真机。
- `tests/test_quarantine_api.py`：隔离区真 HTTP+真文件系统——条目用
  `recycle` 真造，正常恢复、原处冲突拒绝覆盖、过期 purge、未过期不删、
  token 重放/过期、路径穿越、符号链接逃逸（日期层/隔离区根/链接条目）、
  计划后条目被改跳过、`op_log` 断言；外加 safety_scan 只放行
  `core/safety.py` 真删的真子进程用例。
- `frontend/tests/api.test.ts`（vitest）：SSE 分帧、错误形态、token 头、密码
  只进 POST 请求体、清理和卸载只请求计划。
- `frontend/tests/workflow.test.ts`：指令分流、路径筛选、重名候选、异常阻断、计划变化、
  入库体检去重和侧栏偏好恢复。
- `frontend/tests/primitives.test.tsx`：组件用 `renderToStaticMarkup` 渲染成 HTML
  再断言，盖住五态徽标、缺图封面、凭据控件、确认弹窗的禁用条件和空态。
- `frontend/tests/shell.test.ts`：任务状态映射、迟到的旧快照不覆盖新结果、
  侧车内部目录不进用户可见列表。
