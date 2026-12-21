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
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Tauri-2-ffc131" alt="Tauri 2">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-informational" alt="Windows and Linux">
  <img src="https://img.shields.io/badge/status-v0.1.0%20开发版-orange" alt="v0.1.0 development">
</p>

<p align="center">简体中文 · <a href="README.en.md">English</a> · <a href="#快速开始">快速开始</a> · <a href="#现在到底能用什么">功能现状</a> · <a href="#安全设计">安全设计</a> · <a href="#常见问题">常见问题</a></p>

> **先说实话：** GG-Agent 现在是可运行的开发版，还没有一键安装包。后端、侧车 API 和 GUI 五页已经接通真实链路并在 Windows / Linux 上用真实工具测过；百度网盘、在线搜汉化、LunaTranslator 真机出中文这些还没收口，[功能矩阵](#现在到底能用什么)里逐项写清了，不拿路线图冒充功能。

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

## 现在到底能用什么

| 能力 | 状态 | 说明 |
|---|---|---|
| 直链下载 | ✅ 已可用 | Range 断点续传、SHA256 校验、真实字节进度（SSE 推送） |
| 夸克网盘下载 | ✅ 已可用* | 经外部 pan-engine 真机实测：识别、入队、续传、校验；*需自行配置引擎，见下 |
| 智能解压 | ✅ 已可用 | 魔数认格式不信后缀、嵌套包、分卷完整性、CP932 日文文件名、路径穿越与符号链接拦截 |
| 解压密码库 | ✅ 后端可用 | 自动试候选密码，密码只在内存里过手；GUI 里手动加密码的入口还在做 |
| 游戏库 | ✅ 已可用 | 四区目录、扫描登记、部署、存储分析、垃圾候选（只列不删） |
| 清理与卸载 | ✅ 已可用 | 计划 → 确认 → 执行，文件进隔离区可恢复；存档在删除面内会直接拒绝 |
| GUI 五页 | ✅ 已接线 | 下载、解压、游戏库、翻译、清理都接真实 API，不是静态页面 |
| MCP / AI Agent | ✅ 已可用 | stdio MCP server 六个工具；破坏性操作只有「出计划」和「执行已确认计划」两条路 |
| 汉化文案解析 | ✅ 已可用 | 粘贴分享文案，拆出网盘链接、提取码并按质量排序 |
| 引擎检测 | ✅ 已可用 | Unity / RPG Maker / Kirikiri / Ren'Py 等，认不出就说认不出 |
| LunaTranslator 翻译 | 🧪 实验中 | 配置已对齐上游真实 schema（#22/#23 审核中），真游戏出中文待 Windows 真机收口 |
| Ollama 本地翻译 | 🧪 实验中 | 日文→中文真机跑通过，完整工作流还在接 |
| 百度 / UC / 115 等网盘 | 📋 规划中 | 夸克主链路已通，百度需扫码实测后接入 |
| 在线搜汉化资源 | 📋 规划中 | 还没有资源站数据源，API 如实返回 501，不假装有源 |
| 存档与数据修改（M4） | 📋 规划中 | 只读解析与备份优先，写数据不会在没备份时上线 |
| Windows / Linux 安装包 | 📋 规划中 | Linux PyInstaller 试打包跑通过，正式打包与签名还没做 |

## 安全设计

这是个会动你几十上百 G 文件的工具，安全不是附加项：

- **零真删。** 清理和卸载只把文件移进隔离区，可恢复；CI 里的 safety-scan 会拦下写了真删代码的 PR。
- **先计划，后确认。** 破坏性操作先生成明示范围的计划，计划存在服务端、绑定哈希，确认 token 本地生成且只能用一次。计划被改过、token 重放、存档还在删除面里，一律拒绝执行。
- **凭证只留在本机。** 网盘登录态和密码库本地加密存储，不入库、不上传；解压密码不进日志、任务记录或错误消息，测试里专门断言过。UnRAR 的密码走 stdin；Windows 版 7-Zip 因控制台 API 限制只能走命令行，这个限制和缓解措施都写在代码和变更日志里，没藏着。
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

跑起工作台（开发模式，浏览器 + 本地侧车）：

```bash
# 终端 1：Python 侧车。工作区第一次跑会自动建 downloads/extracted/games/backups 四区
GG_AGENT_WORKSPACE=~/GG-Agent GG_AGENT_PORT=8765 GG_AGENT_TOKEN=自己定一个 \
  uv run python -m gg_agent.server

# 终端 2：前端
cd frontend && npm ci && npm run dev
```

打开 http://127.0.0.1:1420 ，填上刚才定的 token 就能用。Windows PowerShell 里环境变量要逐条设，例如 `$env:GG_AGENT_PORT="8765"`。端点、安全形状和还没接的东西，[docs/sidecar-api.md](docs/sidecar-api.md) 写得很细。

网盘下载是可选外挂：配置 `GG_AGENT_PAN_ENGINE` 指向你自己的 [pan-engine](https://github.com/MoyerZhang-Claude/pan-engine) 进程才会启用；没配置时网盘链接会明确报错，不会假装入队。Tauri 桌面壳的 Rust 代码已通过 `cargo check` 和侧车 spawn 模拟实测，完整窗口启动还在真机收口。

## 给 AI Agent 用（MCP）

GG-Agent 自带 stdio MCP server，Claude Code、Codex 或你自己的 Agent 都能把它当工具箱：识别资源文案、下载、解压、部署进游戏库，以及出清理计划。确认永远留在人这边——Agent 拿不到本地生成的确认 token，就执行不了任何破坏性操作。

```bash
uv run gg-agent mcp ~/GG-Agent
```

工具清单和协议细节见 [docs/interfaces.md](docs/interfaces.md)。

## 架构

```text
Tauri 2 桌面壳（Rust） ── spawn ──> Python 侧车（127.0.0.1 + token，HTTP + SSE）
React 五页 GUI ────────────────────┘        │
MCP 客户端（AI Agent） ── stdio ──> 工具注册表（确认门）
                                              │
              ┌───────────────┬───────────────┼────────────────┐
           下载 M1          解压 M2         翻译 M3          游戏库 M5
        直链 / pan-engine   7-Zip / UnRAR   Luna / Ollama    四区 / 隔离区
              └───────────────┴─── core.safety 护栏 + SQLite ───┘
```

原则只有一条：**编排，不造轮子。** 成熟工具一律外部进程调用，GPL 组件不链接、不打包；GG-Agent 自己只写调度、适配、安全门和状态管理。细节见 [docs/architecture.md](docs/architecture.md) 和 [架构决策记录](docs/adr/)。

## 路线图

1. **真机收口** —— LunaTranslator 并入真配置后在真游戏里出中文，Tauri 窗口完整启动；
2. **CI 双平台** —— ubuntu + windows 都装真实工具，让两边机器的绿都进 CI；
3. **打包发版** —— 侧车 PyInstaller + Tauri 打包、外部工具引导下载与哈希校验，之后才打 v0.1.0 正式 tag；
4. **补齐入口** —— 密码库 GUI、百度网盘扫码链路、存档只读解析与备份。

顺序可能变，原则不变：没在真机和真实样本上验过的，不写进「已可用」。

## 常见问题

**GG-Agent 会分发游戏本体吗？**
不会。它是本地管理工具，不内置、不托管任何游戏或汉化资源，在线搜索目前甚至没有数据源。你贴什么链接、下什么文件，由你决定，也请确保自己对这些资源拥有合法权利。

**要钱吗？要注册账号吗？**
不要。MIT 开源，跑在你自己机器上，没有我们的服务器。网盘和 Ollama 用的是你自己的账号与本地模型。

**支持哪些网盘？**
夸克已经真机实测通过（需要你自己配置 pan-engine），直链下载开箱可用。百度、UC、115、迅雷在规划里，扫码实测过一个、接一个，不会先把图标画上。

**我的解压密码和网盘登录态安全吗？**
它们只存在本机，本地加密，不进 Git、不进日志、不上传。解压密码连任务记录和错误消息都不进。唯一已知限制是 Windows 版 7-Zip 的密码只能走命令行（进程短生命周期、日志脱敏），这点我们写在明处。

**它会不会误删我的存档？**
设计目标就是让这件事做不到：清理只进隔离区，卸载计划里存档清单绑进哈希，存档还在删除范围内时执行会被直接拒绝，AI Agent 也没有绕过确认的通道。

**和直接用 LunaTranslator 有什么区别？**
LunaTranslator 是很好的实时翻译工具，GG-Agent 不替代它，而是补它前后的部分：把游戏下回来、解开、进库、认出引擎，再把对好的配置递给 Luna。

## 贡献与致谢

欢迎 issue 和 PR，样本求助只收元数据（格式、结构、报错），不要附游戏本体。动手前请读 [CONTRIBUTING.md](CONTRIBUTING.md)、[Git 工作流](docs/git-workflow.md) 和 [SECURITY.md](SECURITY.md)；这个仓库由多个 Agent 与人协作开发，安全红线和「没验过不许说验过」是硬规矩。

站在这些项目肩膀上：[LunaTranslator](https://github.com/HIllya51/LunaTranslator) · [7-Zip](https://www.7-zip.org/) · UnRAR · [pan-engine](https://github.com/MoyerZhang-Claude/pan-engine) · [Ollama](https://ollama.com/) · [Tauri](https://tauri.app/)，以及 [docs/reference-projects.md](docs/reference-projects.md) 里调研过的每一个开源工具。

## 许可证

[MIT](LICENSE)。第三方工具各自遵循自己的许可证，GPL/AGPL 组件一律外部进程调用，不链接、不打包。

---

<sub>关键词：galgame 管理器 · 视觉小说 · 日文游戏汉化 · 智能解压 · 解压密码库 · 分卷加密包 · 网盘下载 · 夸克网盘 · 游戏库管理 · LunaTranslator · Ollama 本地翻译 · MCP · AI Agent · visual novel manager · galgame translator · game library</sub>
