# Agent 接入体系与 DeepSeek Harness 集成（issue #114）

原则：**GGA 不自研 LLM loop**。Agent 窗口是「客户端」，模型能力由用户本机
的 Agent 内核提供；GGA 通过 ACP 调内核、通过 MCP 把自家工具交给内核。

## 现状（一条链路）

```
Agent 窗口（AppShell / AgentWorkspace）
  → 侧车 /api/agent/sessions（AgentSessionManager）
    → AcpClient（JSON-RPC over stdio）
      → 内核：codex-acp | claude-agent-acp | gemini --acp | dsh --profile acp | codebuddy --acp | atomcode acp
        → 模型（各内核自己的账号 / 路由 / 本地模型）
```

- **内核发现**：`GET /api/agent/kernels` 只报 PATH 上真实存在的二进制，
  不拿 npx 现拉；没装就明说并降级本地指令。`GG_AGENT_ACP_KERNEL` 指定优先，
  `GG_AGENT_ACP_CMD` 自定义命令。
- **工具**：`session/new` 的 `mcpServers` 默认挂载 `gg-agent`（stdio），
  提供下载、解压、入库、体检、清理计划、Ren'Py 翻译（`localize_preview`
  取待译条目、`localize_apply` 校验后安装 `game/tl/gga_<target>/` 补丁）和
  Unity Localization 字符串表（`unity_localize_preview` 分段取待译条目、
  `unity_localize_apply` 校验占位符/标签后写回 `m_Localized`，需要可选依赖
  `unity`/UnityPy）等工具。
  源码环境通过 `python -m gg_agent mcp <workspace>` 启动；桌面包通过侧车的 `mcp` 子命令启动。
- **权限**：`session/request_permission` 转前端权限卡片，用户点批准/拒绝，
  Agent 不能自批；`fs` 读写限工作区根内，不开放 terminal。
- **安全**：cleanup 仍是「计划 + 已确认计划」，确认 token 不进 Agent 手里。

### 已接入内核：腾讯 CodeBuddy（`codebuddy`）

- 安装：`npm install -g @tencent-ai/codebuddy-code --registry=https://registry.npmjs.org`。
  CLI 自带 `codebuddy --acp`（ACP v1 stdio）与 `codebuddy-acp-server` 入口，复用 `~/.codebuddy` 登录态。
- 实测注意：
  - CodeBuddy 的 ACP 在 `session/new` 前若未登录会报 `auth_required (-32000)`，需先在终端运行
    `codebuddy` 或走 ACP `authenticate` 完成浏览器授权。
  - 从 WorkBuddy 内启动 GG-Agent 时，宿主注入的 `CODEBUDDY_FORCE_LITE_WB_BUNDLE`、
    `CODEBUDDY_CURRENT_MODEL_ID` 等内部变量会让 CodeBuddy CLI 直接退出或串模型；
    GGA 的 `_child_env` 已统一剔除非白名单 `CODEBUDDY_*` 变量。
  - 默认模型（如 `hy4std`）若触发 429 配额限制，GGA 会自动尝试轻量候选模型（如 `glm-5.3-flash`），
    界面上也可随时用模型下拉框手动切换（`POST /api/agent/sessions/{id}/model`）。

### 已接入内核：AtomCode（`atomcode`）

- 启动命令：`atomcode acp --no-telemetry`（隐藏 stdio ACP 子命令，支持 ACP v1/v2），
  复用 `~/.atomcode/auth.toml` 登录态（`atomcode login` 登录）。
- 模型在 `session/new` 的 `configOptions`（`category: "model"`）里返回；AtomCode 对
  `session/set_model` 回 `-32603 unhandled request`，GGA 的 `_apply_model` 会自动回退到
  `session/set_config_option(configId="model")`。
- 已实测可加载并调用 GGA 的 stdio MCP（`mcp__gg-agent__*`）。

### 未安装内核：一键安装与登录引导

- `GET /api/agent/kernels` 每个内核带 `install`（要执行的 argv 列表）和 `login`（`kind`：
  `browser`/`manual`/`api_key`、`command`、`hint`）。Agent 页的内核下拉列出全部支持的内核
  （Codex、Claude Code、Gemini CLI、DeepSeek Harness、CodeBuddy、AtomCode、OpenCode），
  未安装的标「（未安装）」，选中后弹居中确认框。
- `POST /api/agent/kernels/install {id}`：后台按 `install` 逐条执行（argv 不经 shell，
  且必须在内核元数据清单里），输出逐行与阶段状态经 SSE `agent_kernel` 广播；装完自动做
  连接测试（起一个 ACP 会话再关掉），报错像未登录时返回 `login_required`。
- `POST /api/agent/kernels/login {id}`：`browser` 型内核拉起登录命令（如 `codex login`、
  `claude auth login`、`atomcode login`，会自己打开浏览器或扫码），结束后用 `login_status`
  命令确认；`manual`/`api_key` 型只返回说明，用户操作后点「我已登录，重试连接」。
- `POST /api/agent/kernels/test {id}`：同步做一次连接测试，返回 `{ok, login_required, message}`。

### 换内核时的上下文交接（`handoff`）

- 后端 ACP 会话严格与单一内核进程绑定；同一窗口换内核会关闭旧会话并在下一条消息新建会话。
- 为了换内核「不断片」，前端用 `buildKernelHandoff(turns)` 把当前窗口的用户指令、助手回复、
  工具轨迹按字符预算（默认 12000 字，超预算先压单条再丢最早轮次）整理成交接摘要，通过
  `POST /api/agent/sessions/{id}/prompt` 的可选字段 `handoff`（上限 24000 字）传入。
- 后端 `build_handoff_prompt` 只在发给内核的 `session/prompt` 文本外层包装「交接背景 + 本轮新指令」，
  `user` 事件仍只存干净原话（带 `handoff_chars` 标记）；新会话首轮成功后前端清除 `handoff`，
  避免重复注入。「新对话」（clear）直接清空 `handoff`。
- 完整交接规则、自动化用例索引、CodeBuddy ↔ AtomCode 界面验收步骤与 API 核验脚本见
  [docs/agent-handoff-testing.md](agent-handoff-testing.md)。

## 技能剧本（`skills/`，#198 / P1-1）

`skills/` 目录是随任务下发给内核的标准化剧本包（MIT，自研），按业务域给 Agent
固定工具链路，避免对 19 个 MCP 工具自由发挥。当前四个技能：

| 技能 | 覆盖范围 |
|---|---|
| `computer-control` | 受控操作电脑：每步先说明再执行，破坏性动作等用户确认 |
| `download-extract-library` | 下载 → 解压 → 入库 → 启动前体检 |
| `translate` | 侦察 → 取原文 → 译 → 装回 → 复核（Ren'Py / Unity Localization） |
| `troubleshoot` | 启动失败/报错排查：先收集证据再动手 |

每份 `SKILL.md` 固定结构：`name`、`description`（触发条件）、`prerequisites`、
`workflow`（有序步骤 + 工具名与参数示例）、`safety_rules`、`failure_modes`、`acceptance`。

- **启用条件**：工作区同级 `.gg-agent/skills.json` 的 `{"enabled": ["<技能名>", …]}`；
  缺省全开。设置页「技能剧本」区（`McpPanel.tsx`）提供开关，状态记忆在
  `localStorage`（key `gga.skills.enabled`），不把技能内容写进游戏目录。
- **注入方式**：ACP `session/new` 后、首条 `session/prompt` 前，把已启用技能文本
  作为上下文前缀拼进线上文本（复用 `build_handoff_prompt` 的包装方式，不新增侧车
  HTTP 端点）。
- **边界（必须）**：**技能只编排，不赋权**。SKILL.md 只是提示词材料，不改变任何
  工具的权限模型；破坏性工具一律 `*_plan` + 本地确认产生一次性 `confirmation_token`
  两段门，技能不得绕过 `core.safety`。

## 下载页需要人工验证时

「获取游戏」识别樱之歌的游戏详情页和自建下载确认页，提供「在浏览器打开下载页」。
应用不会把这些 HTML 页面当作文件下载，也不会自动切换网盘。用户在浏览器选择线路、
完成站点验证；拿到实际文件直链后可交给下载器，也可将浏览器下载完成的压缩包放到
工作区的 `downloads` 目录，再从「解压」页继续。

浏览器控制不作为该流程的会话工具。独立的 `mcp-fetch` 和 `mcp-fs` 子命令仍可使用，
但不会自动挂进 ACP 会话。这里不包含自动搜索来源或验证后自动接收浏览器文件。

## DSH 的思想（借鉴什么，不搬代码）

DeepSeek Harness（MIT）与 GGA 是同一路数：**ACP 做自动化面、MCP 做工具面**，
但它把「一切皆插件」做到更细（Cordis）：

- **profile = 插件 bundle 组合**（base + app + plugin），app 只是其中一层；
  这解释了为什么它同时有 Web 前台和 `dsh --profile acp` 自动化前台。
- **MCP 客户端与工具注册表**：每个 MCP server 是一个连接插件，工具进统一
  注册表，权限检查/取消/结果记录共用一套。
- **ACP 服务端**（`dsh-acp`）暴露标准 ACP v1：session/new（可带 cwd 与
  MCP declarations）、prompt、cancel、close、权限请求、模型选择。
- 对 GGA 的启发：内核就是「一个 ACP profile」；后续继续把能力拆成
  m1/m2/m3/m5 模块 + 统一工具注册表即可，不必引入 Cordis 本身。

许可证核对结论见 [docs/license-audit.md](license-audit.md)：
DSH/Hermes Agent/hermes-webui 为 MIT，AionUi 为 Apache-2.0，
**Hermes-CN-Desktop 为 PolyForm Noncommercial（禁止代码复用）**。

## 两条接入路线

### A. GGA 调 DSH（已接入：`dsh` 内核）

GGA 的 ACP 客户端直接拉起 `dsh --profile acp`，与 codex-acp 同一套流程：

1. 安装：`npm install -g @deepseek-ai/dsh`（Node.js ≥ 22）。
2. 模型：DSH 默认路由是 `deepseek-official / deepseek-v4-flash`，在 DSH 自己
   的 profile（`$DSH_HOME/profiles`）里配 provider/key；GGA 只透传环境变量。
3. GGA 侧：`GET /api/agent/kernels` 里 `dsh` 显示 `available: true`；
   `GG_AGENT_ACP_KERNEL=dsh` 或在 Agent 页选 DeepSeek Harness。
4. 建会话时 GGA 自动带上 `gg-agent` MCP 声明——DSH 拿到 GGA 工具。

### B. DSH 调 GGA（DSH 当外部前台）

在 DSH 的 MCP client 配置里挂 GGA 的 MCP server（stdio）：

```yaml
- name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: gg-agent
    transport: stdio
    command: python
    args: ['-m', 'gg_agent', 'mcp', '/path/to/workspace']
    env:
      PYTHONPATH: /path/to/gg-agent/src
```

然后 `npx @deepseek-ai/dsh web`（默认 http://127.0.0.1:3080）即可在 DSH 的
Web UI 里用 GGA 的下载/解压/入库工具。注意：GGA 侧车不必启动，MCP 子命令
自带工作区参数；写操作仍走 GGA 工具自己的计划/确认形状。

两条路线不冲突：A 用 GGA 的界面，B 用 DSH 的界面，工具与协议是同一套。

## 测试就绪清单（有模型即可验）

1. 本机装 DSH：`npm install -g @deepseek-ai/dsh`；`dsh --profile acp --help`
   能打帮助并退出 0（该 profile 正常启动后 stdout 只走 ACP 帧）。
2. 配模型：DSH 默认路由 `deepseek-official`，在启动环境里导出
   `DEEPSEEK_API_KEY`（或按 DSH 文档在它自己的 credentials/Models 页存），
   或换成自定义 provider。GGA 只透传环境变量。
3. 起侧车，确认内核：`GET /api/agent/kernels` → `dsh.available == true`。
4. 建会话并冒烟：`POST /api/agent/sessions {"kernel_id":"dsh"}` →
   `POST .../prompt {"text":"只回复两个字：正常"}` → 轮询
   `GET /api/agent/sessions/{id}`，events 里应出现 `agent_message_chunk`
   「正常」；权限卡若弹出，点拒绝即可，不触发任何写操作。
5. 失败排查：会话 `error` 字段会带 ACP 失败原因；`kernels` 的
   `install_hint` 给安装命令。

**2026-12-24 无 key 实测（macOS）**：`AgentSessionManager.create("dsh")`
成功（ready 事件 `agent: deepseek-harness-acp 0.0.1`）；`prompt` 走到模型层
报 `llm-deepseek: no API key for provider route "deepseek-official"`——
协议链路全通，只差一个 key。导出 `DEEPSEEK_API_KEY` 后按上面第 4 步复测。

## 参考

- issue #114（Agent 内核与界面建议）、#117（许可证核对）、#141（内核状态显示）
- DSH 公开文档：`docs/subsystems/mcp.md`、`packages/acp/acp/README.md`、
  `docs/cli-help.md`（`dsh --profile acp`）

## MCP 计划卡两段式（issue #179）

内置 MCP 的 `download`/`extract`/`deploy` 三个直写工具已替换为两段式六个工具：
`download_plan` / `extract_plan` / `deploy_plan`（只读零落盘，返回计划卡：
来源与落盘位置、体积/条目数、覆盖与缺分卷警告、`plan_id`；密码只留服务端、
卡面不回显）+ `download_execute` / `extract_execute` / `deploy_execute`
（破坏性标注，`plan_id + confirmation_code` 才能执行）。

确认码只在用户于 Agent 页「Agent 想请你确认」卡片上点确认后由侧车签发
（一次性、绑定计划、30 分钟过期）；Agent 跳过 plan、伪造/重放/过期码、
取消过的计划，execute 一律拒绝且零落盘（自动化测试覆盖）。计划状态存
工作区 `.gg-agent/plans/`，HTTP 侧车与 MCP stdio 进程共享；`cleanup`
的确认码同样落盘（`.gg-agent/cleanup-codes/`），修复界面签发、MCP 进程
执行时内存对不上的跨进程缺口。

已知边界（如实）：`localize_apply` / `unity_localize_apply` 尚未接入同一
确认门（#179 验收口径已含，另行切片）；Unity bundle 原地改写仍无自动备份
回滚，确认前界面有提示；外部 Agent 转述计划卡的呈现、Windows 长路径口径
待真机验证。

## 指令透传与内核报错呈现

- 斜杠/横杠指令不拦截：输入框内容原样经 ACP prompt 交给内核，各 CLI 支持哪些
  命令由它自己决定（如 AtomCode 的 `/status` 不支持时会把它的报错原样透出，
  不假装支持）；URL/密码类输入在界面展示层脱敏，发送内容不受影响。
- 内核建会话或发话失败（未登录、CLI 缺失、配额等）在对话里如实呈现：
  「连接 {内核} 失败：{原因}」。认证类失败（auth/login/登录/401）追加登录
  指引；不再伪装成「解压失败」之类的本地流水线卡片。
- 已装内核自动发现：内核列表每 30 秒与窗口聚焦时自动刷新——用户在终端里
  手动装好 CLI 并登录后，无需手动刷新即可在下拉里看到并选用。
