<p align="center">
  <img src="assets/logo.svg" alt="GG-Agent — galgame / 视觉小说游戏工作台" width="520">
</p>

<p align="center"><strong>把「贴一个链接」到「游戏进库、能玩中文、硬盘不乱」之间的脏活，一次接完。</strong></p>

<p align="center">
  GG-Agent 是给 galgame / 视觉小说玩家的本地游戏工作台：网盘与直链下载、加密分卷包智能解压、<br>
  游戏库管理、日文游戏翻译接线和安全清理，装在同一个界面里，也能交给 AI Agent 通过 MCP 操作。
</p>

<p align="center">
  <a href="https://github.com/sucipnoto5-bit/gg-agent/actions/workflows/ci.yml"><img src="https://github.com/sucipnoto5-bit/gg-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-PolyForm%20Noncommercial-blue" alt="PolyForm Noncommercial 1.0.0"></a>
  <img src="https://img.shields.io/badge/version-v0.1.0-orange" alt="version v0.1.0">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Node.js-frontend%20dev-339933" alt="Node.js for frontend development">
  <img src="https://img.shields.io/badge/Tauri-2%20%2F%20Rust-ffc131" alt="Tauri 2 and Rust">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-informational" alt="Windows and Linux">
</p>

<p align="center">简体中文 · <a href="README.en.md">English</a> · <a href="#快速开始">快速开始</a> · <a href="#现在到底能用什么">功能现状</a> · <a href="#安全设计">安全设计</a> · <a href="#常见问题">常见问题</a></p>

> **先说实话：** GG-Agent 现在是可运行的开发版（v0.1.0，见 [CHANGELOG](CHANGELOG.md)），还没有一键安装包。后端、侧车 API 和前端工作台已经接通真实链路，Linux 上用真实工具测过、Windows 上有 CI；但 Windows 真机验收、LunaTranslator 真游戏出中文、正式打包都还没收口，[功能矩阵](#现在到底能用什么)里逐项写清了，不拿路线图冒充功能。平台口径：后端与开发模式面向 Windows / Linux；Tauri 桌面壳在 macOS 上跑通过调试包，Windows 真机还没跑过。

## 三步上手（玩家看这里）

1. **贴链接**：把别人发你的链接（连同提取码、解压密码）整段粘贴进「获取游戏」页。
2. **等它干活**：自动下载、认包、解压、试密码，进游戏库；缺卷或密码不对会用人话告诉你缺什么。
3. **点开始玩**：在游戏库里启动；日文游戏可接翻译。清理时文件先进隔离区，30 天内可恢复，不会直接删掉。

> 现在还没有一键安装包（打包已接线，真机验收中，见 #91/#40）。下面的「快速开始」是开发模式，需要装 Python/Node 等工具；只想玩游戏的玩家建议等安装包版。

### 术语表（一句人话）

| 词 | 意思 |
|---|---|
| 工作区 | 存放下载、解压和游戏的文件夹，建议选空间大的磁盘 |
| 游戏库 | 已解压登记好的游戏列表 |
| 隔离区 | 清理时文件先放这里，30 天内可恢复，不是直接删除 |
| 解压密码库 | 本机加密保存的解压密码，解压时自动试 |
| 体检 | 启动前只读检查：主程序、引擎、存档位置对不对 |
| 侧车 | 程序的后台部分，界面靠它干活；连不上时按界面提示重启即可 |
| MCP | 让 AI Agent 操作本工具的接口，玩家不用管 |

## 你是不是也这样

玩日文视觉小说，最耗时间的往往不是游戏本身：

- 分享文案里链接、提取码、解压密码挤成一团，要自己拆；
- 下回来是改过后缀的分卷包，里面套着加密包，日文文件名还乱码；
- 解压密码在聊天记录、收藏夹和记事本里各存了一份；
- 游戏装得到处都是，存档在哪、哪几个 G 是中间文件，全靠记忆；
- 想接 LunaTranslator 或本地 Ollama 翻译，又要从引擎识别开始查教程；
- 清理硬盘时手一抖，存档和游戏本体一起没了。

单点工具各自都很好，问题是没人把这条链接起来。GG-Agent 做的就是编排这一层：下载用成熟引擎，解压调 7-Zip / UnRAR，实时翻译接 LunaTranslator，它负责认包、排顺序、记状态、把关，并在每个会动你文件的节点停下来让你确认。

<p align="center"><img src="assets/pipeline.svg" alt="GG-Agent 核心链路：贴入链接、下载、智能解压、进游戏库、翻译、安全清理" width="100%"></p>

## 界面

<p align="center"><img src="docs/ui/agent-home.jpg" alt="GGA Agent 工作台首页：搜索游戏或交给 Agent，本地指令未接模型" width="100%"></p>

<p align="center"><img src="docs/ui/01-library.jpg" alt="GG-Agent 游戏库页面" width="100%"></p>

<sub>开发版真实界面截图（仓库 <code>docs/ui/</code>，含解压计划、清理确认、启动前体检、任务抽屉等更多页面）。Agent 工作区当前匹配本地指令、未接外部模型，界面里也如实标注。</sub>

## 现在到底能用什么

| 能力 | 状态 | 说明 |
|---|---|---|
| 直链下载 | ✅ 已可用 | 装了 aria2c 走 RPC 多连接（默认 8、上限 16），没装自动回退标准库 Range 断点续传；SHA256 校验、真实字节进度（SSE 推送）。磁力/BT 目前只有库函数，侧车端点还没接线，不冒充 GUI 能下 |
| 网盘下载（pan-engine） | ✅ 已可用* | 夸克全链路真机实测（识别、入队、续传、校验）；百度扫码登录+转存入队+下载启动已验证（免费档限速，大文件完整下载待补）；123 登录入队已验；Mega 免登、PikPak 原生授权。*需自行配置外部引擎，见下 |
| 网盘扩展与网页/OAuth 登录 | ✅ 已接入 | 三通道并存：pan-engine 直连 + 本地托管 OpenList 桥接（阿里/UC/天翼/移动/115/迅雷/Google Drive/OneDrive/Dropbox，OpenList 独立进程绑 127.0.0.1、凭证留在其侧）+ Telegram。6 家官网网页登录自动回传凭证、3 家（Google/OneDrive/Dropbox）自有本地 OAuth PKCE 回调；支持分享解析、转存到自己网盘与目录浏览下载。夸克/123 已真机登录验证，其余渠道逐家真账号效果待实测 |
| 监控目录 | ✅ 已可用 | 手动下载落进 downloads 区后，完成判定（稳定计时+临时后缀黑名单）通过才发 SSE 提示，不会把没下完的文件当成品 |
| 智能解压 | ✅ 已可用 | 魔数认格式不信后缀、嵌套包、分卷完整性与改名修复、CP932 日文文件名、图种/自解压/NSIS/裸分卷等形态识别、损坏包逐文件救援、路径穿越与符号链接拦截；可选 py7zr 进程内后端（密码不上命令行，是否进安装包未定） |
| 解压密码库 | ✅ 已可用 | GUI 可添加/列表/显示/删除/可读性检查，自动试候选密码，密码只在内存里过手；内置字典已接线且首批社区通用密码已随 2026-12-22 拍板落地（内容与来源逐项标注在 assets/pwd_dict/README.md，配套 endpoints.json 可配共享库端点、默认不配置即零网络请求）。另有默认关闭的社区密码库：打开后找不到密码时查大家分享的，解压成功后把资源站公开的口令分享出去。Windows DPAPI / Linux 系统钥匙串真机存取待验，没凭证后端时拒绝明文保存 |
| 游戏库 | ✅ 已可用 | 四区目录、扫描登记、部署、存储分析、垃圾候选（只列不删）；游戏资料与封面（maker/标题/发售日/标签/备注只存本机，封面手选 > 目录规则识别 > 占位，不联网抓元数据）；启动前体检（只读：主程序挑选、PE 位数与导入表、引擎文件、存档、磁盘，真机项如实列为人工检查） |
| 清理与卸载 | ✅ 已可用 | 计划 → 确认 → 执行，文件进隔离区可恢复（隔离区内部文件不进列表/清理面）；存储页隔离区卡片可浏览、恢复、删除单条、清理过期项或清空隔离区（恢复不覆盖原处文件；过期条目保留 30 天，未过期的也能手动删除，真删都要二次确认）；存档目录（savedata 等）在删除面内会直接拒绝 |
| 任务（jobs） | ✅ 已可用 | 任务历史落 SQLite 持久化，筛选/分页查询，取消（协作式，停不下的窗口如实标注）与重试（密码/提取码不落库，重试时重贴）；侧车重启时未跑完的任务标 interrupted 可重试，不假装还在跑。取消/重试的 GUI 入口待前端切片 |
| 多工作区 | ✅ 已可用 | 最近打开列表存本机配置，切换只接受存在且可写的绝对路径，有进行中任务时拒绝切换并列明、不打断；切换后旧计划失效。GUI 切换入口待前端切片 |
| 前端工作台 | ✅ 已接线 | Agent 工作区（本地指令、入库预检→确认→部署→体检、未安装内核一键安装与登录引导）、游戏库、获取、解压、翻译、存储、设置接真实 API，不是静态页面 |
| 界面语言 | ✅ 已可用 | 简体中文 / English / 日本語 / 한국어 / Русский / Español；首次按系统语言，顶栏旗标菜单或设置页切换，多窗口同步；译文缺键回落中文，语法树扫描 + 测试做完整性硬门禁 |
| MCP / AI Agent | ✅ 已可用 | stdio MCP server 六个工具；破坏性操作只有「出计划」和「执行已确认计划」两条路。`gg-agent mcp <root>` 直接启动 |
| 汉化文案解析 | ✅ 已可用 | 粘贴分享文案，拆出网盘链接、提取码并按质量排序 |
| 引擎检测 | ✅ 已可用 | Unity / RPG Maker / Kirikiri / Ren'Py 等，认不出就说认不出 |
| LunaTranslator 翻译 | 🧪 实验中 | 配置已对齐上游真实 schema 并合并，真游戏出中文待 Windows 真机收口 |
| Ollama 本地翻译 | 🧪 实验中 | 日文→中文真机跑通过，完整工作流还在接 |
| 迅雷 / UC / 115 等网盘 | 🧪 已接驱动、逐家实测中 | 经本地托管 OpenList 桥接接入（官方 SVG logo 随包），不再显示「待接」；各网盘真账号登录与下载效果逐个实测回填 |
| 在线搜汉化资源 | 📋 规划中 | 还没有资源站数据源，API 如实返回 501，不假装有源 |
| 存档与数据修改（M4） | 📋 规划中 | 只读解析与备份优先，写数据不会在没备份时上线 |
| Windows / Linux 安装包 | 📋 规划中 | Linux PyInstaller 试打包跑通过，正式打包与签名还没做 |

## 安全设计

这是个会动你几十上百 G 文件的工具，安全不是附加项：

- **零真删。** 清理和卸载只把文件移进隔离区，可恢复；CI 里的 safety-scan 会拦下写了真删代码的 PR。
- **先计划，后确认。** 破坏性操作先生成明示范围的计划，计划存在服务端、绑定哈希，确认 token 本地生成且只能用一次。计划被改过、token 重放、存档还在删除面里，一律拒绝执行。
- **凭证只留在本机。** 网盘登录态和密码库本地加密存储，不入库、不上传；解压密码不进日志、任务记录或错误消息，测试里专门断言过。唯一的例外是你自己打开的「社区密码库」：打开后，解压成功时会把资源站公开的口令（分享文案、包注释里写的那些）分享出去，你手输的密码要另开一个开关才会分享；查的时候只发压缩包指纹哈希的前 4 位。它默认关着，不开就一个请求都不发。UnRAR 的密码走 stdin；Windows 版 7-Zip 因控制台 API 限制只能走命令行，这个限制和缓解措施都写在代码和变更日志里，没藏着。
- **解压先验清单。** 路径穿越、绝对路径、符号链接逃逸、解压炸弹式的层数与体积，都会在真正写文件之前拦下。
- **AI 也绕不过确认门。** MCP 暴露给 Agent 的清理能力只有出计划和执行已确认计划，没有直接删的通道。

## 快速开始

需要 Python 3.12+、[uv](https://docs.astral.sh/uv/)、Node.js，以及系统里的 7-Zip 和 UnRAR（解压真包用）。下面的命令都在 Linux 上实跑过，Windows 只有环境变量的写法不同。

```bash
git clone https://github.com/sucipnoto5-bit/gg-agent.git
cd gg-agent
uv sync --group dev
uv run pytest tests/ -q        # 真实工具在 PATH 时，加密/分卷/CP932 真包用例都会真跑
```

跑起工作台（开发模式，浏览器 + 本地侧车），一条命令：

```bash
cd frontend && npm ci && cd ..
uv run python scripts/dev.py
```

打开 http://127.0.0.1:1420 就能用，不用填任何密钥。本地连接 token 每次启动自动随机生成，同时传给侧车和前端代理、由代理在服务端注入，浏览器里没有、也不打印；它只是防止本机其他网页乱连后台。桌面安装包版同样自动生成传递。端点、安全形状和还没接的东西，[docs/sidecar-api.md](docs/sidecar-api.md) 写得很细。

网盘走三通道（见 [渠道规划](docs/channel-roadmap.md)）：pan-engine 直连（配置 `GG_AGENT_PAN_ENGINE`，桌面壳也可读 `settings.json` 的 `pan_engine_cmd`）；本地托管 [OpenList](https://github.com/OpenListTeam/OpenList) 桥接（本机已有 `openlist.exe` 时按需拉起、只绑 `127.0.0.1`，凭证存在 OpenList 侧；设 `GG_AGENT_OPENLIST_URL` + `GG_AGENT_OPENLIST_TOKEN` 时连外部实例）；Telegram 公开频道免登直下。未就绪通道会明确报错，不会假装入队。Tauri 桌面壳在 macOS 上跑通过调试包（spawn 侧车、读端口/token、退出收子进程），Windows 真机窗口启动还在收口；开发模式（浏览器 + 侧车）不需要 Rust。

## 给 AI Agent 用（MCP）

GG-Agent 自带 stdio MCP server，Claude Code、Codex 或你自己的 Agent 都能把它当工具箱：识别资源文案、下载、解压、部署进游戏库，以及出清理计划。确认永远留在人这边——Agent 拿不到本地生成的确认 token，就执行不了任何破坏性操作。

```bash
uv run gg-agent mcp ~/GG-Agent
```

工具清单和协议细节见 [docs/interfaces.md](docs/interfaces.md)。

## 架构

```mermaid
flowchart LR
    GUI["React 前端工作台"] -->|"HTTP + SSE（127.0.0.1 + token）"| Sidecar["Python 侧车 gg_agent.server"]
    Tauri["Tauri 2 桌面壳（Rust）"] -->|"spawn + 读端口/token"| Sidecar
    Agent["MCP 客户端（AI Agent）"] -->|"stdio"| Registry["工具注册表（确认门）"]
    Sidecar --> Registry
    Registry --> M1["M1 下载<br/>直链 aria2 / pan-engine / OpenList / 监控目录"]
    Registry --> M2["M2 解压<br/>7-Zip / UnRAR / py7zr"]
    Registry --> M3["M3 翻译<br/>LunaTranslator / Ollama"]
    Registry --> M5["M5 游戏库与清理<br/>四区 / 隔离区 / 启动前体检"]
    M1 --> Core["core.safety 护栏 + SQLite"]
    M2 --> Core
    M3 --> Core
    M5 --> Core
```

原则只有一条：**编排，不造轮子。** 成熟工具一律外部进程调用或只连本地实例，GPL/AGPL 组件不链接、不打包；GG-Agent 自己只写调度、适配、安全门和状态管理。细节见 [docs/architecture.md](docs/architecture.md)、[侧车 API](docs/sidecar-api.md)、[平台矩阵](docs/platform-matrix.md) 和 [架构决策记录](docs/adr/)。

## 路线图

已落地（v0.1.0 开发版）：直链（aria2 多连接/标准库回退）与夸克下载、OpenList 渠道、监控目录、智能解压与密码库 GUI（内置字典首批 + 本地字典 + 可选共享库指纹查询）、游戏库（资料封面/启动前体检）与隔离区清理/恢复/purge、任务持久化取消重试、多工作区、存档多位置备份恢复、转区启动降级链、VNDB 数据源后端、Luna WebSocket 原文消费端、前端工作台与 Agent 入库流程、MCP 六工具。变更细节见 [CHANGELOG.md](CHANGELOG.md)。

还没收口的，按依赖排：

1. **Windows 真机验收** —— Tauri 窗口完整启动、DPAPI 凭证存取、MSI/杀毒/盘类型、长路径等真机项（CI 绿不等于真机过）；
2. **Luna 真游戏** —— LunaTranslator 在真游戏里出中文，含 HOOK 信号验证；
3. **打包发版** —— 侧车 PyInstaller + Tauri 安装包、外部工具引导下载与哈希校验、py7zr 是否进安装包的决定，之后才打正式 tag；
4. **补齐入口** —— 存档只读解析（备份已落地，M4 写数据不会在没备份时上线）、CI 双平台矩阵（现在只有 windows-latest）。

顺序可能变，原则不变：没在真机和真实样本上验过的，不写进「已可用」。

## 常见问题

**GG-Agent 会分发游戏本体吗？**
不会。它是本地管理工具，不内置、不托管任何游戏或汉化资源，在线搜索目前甚至没有数据源。你贴什么链接、下什么文件，由你决定，也请确保自己对这些资源拥有合法权利。

**要钱吗？要注册账号吗？**
不要。源码开放（PolyForm Noncommercial：个人和非商业用途随便用、随便改，禁止拿去商用），跑在你自己机器上，没有我们的服务器。网盘和 Ollama 用的是你自己的账号与本地模型。

**支持哪些网盘？**
直链下载开箱可用。经你自己配置的 pan-engine：夸克全链路真机实测通过，百度扫码+转存+下载启动已验证（免费档限速），123 入队正常，Mega 识别通过。迅雷、UC、115 经你自装的 OpenList 实例接入，驱动登录在 OpenList 侧，各网盘真账号待逐个实测。

**我的解压密码和网盘登录态安全吗？**
它们只存在本机，本地加密，不进 Git、不进日志、不上传。解压密码连任务记录和错误消息都不进。「社区密码库」是唯一会往外发密码的地方，而且默认关：打开后，解压成功时会把资源站公开的口令分享给其他玩家，你手输的密码要另开一个开关才会分享；查的时候只发压缩包指纹哈希的前 4 位，不发文件名。唯一已知限制是 Windows 版 7-Zip 的密码只能走命令行（进程短生命周期、日志脱敏），这点我们写在明处。

**它会不会误删我的存档？**
设计目标就是让这件事做不到：清理只进隔离区，卸载计划里存档清单绑进哈希，存档还在删除范围内时执行会被直接拒绝，AI Agent 也没有绕过确认的通道。

**和直接用 LunaTranslator 有什么区别？**
LunaTranslator 是很好的实时翻译工具，GG-Agent 不替代它，而是补它前后的部分：把游戏下回来、解开、进库、认出引擎，再把对好的配置递给 Luna。

## 贡献与致谢

欢迎 issue 和 PR，样本求助只收元数据（格式、结构、报错），不要附游戏本体。动手前请读 [CONTRIBUTING.md](CONTRIBUTING.md)、[Git 工作流](docs/git-workflow.md) 和 [SECURITY.md](SECURITY.md)；这个仓库由多个 Agent 与人协作开发，安全红线和「没验过不许说验过」是硬规矩。

站在这些项目肩膀上（许可证以各上游仓库为准，GG-Agent 只做外部进程调用或连本地实例，不链接、不打包 GPL/AGPL 组件）：

- [LunaTranslator](https://github.com/HIllya51/LunaTranslator)（GPLv3）· [7-Zip](https://www.7-zip.org/)（LGPL）· UnRAR（免费分发，源码受限）· [py7zr](https://github.com/miurahr/py7zr)（LGPL-2.1，可选后端）
- pan-engine（GPL-3.0，外部进程 JSON 协议）· [OpenList](https://github.com/OpenListTeam/OpenList)（AGPL-3.0，用户自装、只连本地实例）· [Ollama](https://ollama.com/)（MIT）
- [Tauri](https://tauri.app/)（MIT/Apache-2.0）· React / Vite 等前端工具链

完整调研与许可证合规策略见 [docs/reference-projects.md](docs/reference-projects.md) 和 [渠道规划](docs/channel-roadmap.md)。

## 许可证

[PolyForm Noncommercial 1.0.0](LICENSE)。个人与非商业用途可自由使用、修改、分发；商业用途需另行取得授权。第三方工具各自遵循自己的许可证，GPL/AGPL 组件一律外部进程调用，不链接、不打包。协议以 LICENSE 里的英文原文为准，README 和其他地方的中文说明仅供参考。

---

<sub>关键词：galgame 管理器 · 视觉小说 · 日文游戏汉化 · 智能解压 · 解压密码库 · 分卷加密包 · 网盘下载 · 夸克网盘 · 游戏库管理 · LunaTranslator · Ollama 本地翻译 · MCP · AI Agent · visual novel manager · galgame translator · game library</sub>
