# 换内核上下文交接测试手册（CodeBuddy ↔ AtomCode）

> 适用分支/版本：`fix/panhub-tg-login`（`5119e37` 及之后）
> 关联文档：[Agent 接入体系](agent-integration.md)、[侧车 API](sidecar-api.md)
> 原则：**没跑过的不写「已验证」**。本文区分「自动化测试（无模型可跑）」与「真机界面验收（需内核登录）」。

## 1. 先搞懂语义：换模型 ≠ 换内核

| 操作 | 底层行为 | 会话与记忆 |
|---|---|---|
| **会话内换模型**（模型下拉框） | 同一 ACP 会话调 `session/set_model`（不支持时回退 `session/set_config_option`） | **不新建会话**，记忆天然连续，无交接徽标 |
| **窗口内换内核**（内核下拉框） | 关闭旧 ACP 会话（1 会话严格绑 1 内核进程），下条消息用新内核建会话，并把 `handoff` 摘要随首条 prompt 注入 | **新建会话**，靠 handoff 继承上下文，成功后回复下方带交接徽标 |
| **点「新对话」清空** | 关闭会话、清空历史气泡和 `handoff` | 彻底从零开始，**不继承**任何旧上下文 |

为什么换内核要靠 handoff：每个 ACP `sessionId` 绑定单一内核子进程，跨进程无法直接迁移内存上下文。GGA 的解法是前端把当前窗口已完成的对话整理成「交接背景包」，在新内核首轮提问时一起发过去。

## 2. 交接质量规则（验收时对照检查）

前端 `buildKernelHandoff(turns, maxChars = 12000)`（`frontend/src/shell/model.ts`）：

1. **只交接已有产出的轮次**：助手回复还是占位文案（`正在核对工作区…`、`Agent 正在工作…`）且没有工具动作的悬挂轮次直接跳过，避免新内核把旧问题和新问题混着答。
2. **保留关键信息**：
   - 用户指令：压缩空白、最多保留 900 字（超长保头尾）；
   - 工具轨迹：最近 8 个工具，格式 `工具名(状态)`；
   - 助手回复：最多保留 1600 字（超长保头尾）。
3. **总预算与防挤爆**：单轮最多占预算 1/4（默认 3000 字）；总长度超预算时从最早轮次开始丢弃，并在开头加 `[更早的 N 轮对话已省略，以下保留最近对话原文]`。
4. **一次性注入，失败重试不丢**：
   - 后端 `build_handoff_prompt(text, handoff)` 只在发给内核的 `session/prompt` 文本外层包「背景继承，勿逐字复述、勿专门解释收到交接」+「本轮新指令」；
   - 侧车事件流里的 `user` 事件**只存用户干净原话**，另记 `data.handoff_chars = len(handoff)`，不污染聊天历史展示；
   - 首轮 prompt **成功下发后**前端才清除 `handoff`；失败则保留供重试；
   - 接口层校验 `handoff` 必须是字符串且 ≤ 24000 字，否则返回 HTTP 422。

## 3. 前置准备

### 3.1 内核安装与登录

| 内核 ID | 安装命令 | 登录方式 | ACP 启动参数（GGA 自动拼） |
|---|---|---|---|
| `codebuddy` | `npm install -g @tencent-ai/codebuddy-code --registry=https://registry.npmjs.org` | 终端跑一次 `codebuddy` 完成浏览器登录（复用 `~/.codebuddy`） | `codebuddy --acp` |
| `atomcode` | 按 AtomCode 官方渠道安装 CLI（确保 `atomcode` 在 PATH） | 终端跑 `atomcode login`（复用 `~/.atomcode/auth.toml`） | `atomcode acp --no-telemetry` |

已知的两个坑（代码里已处理，但测试者要知道现象）：

- **CodeBuddy 429 限流**：默认模型（如 `hy4std`）可能报账号级配额限制，GGA 会自动切换到轻量候选模型（界面出现模型切换提示），也可手动在模型下拉框选可用模型（实测 `glm-5.3-flash`、`kimi-k3.2-flash`、`deepseek-v4.1-flash` 可用）。
- **CodeBuddy 在 WorkBuddy 内拉起即退出**：宿主注入的 `CODEBUDDY_FORCE_LITE_WB_BUNDLE` 等变量会让 CLI 直接退出，GGA 的 `_child_env` 已过滤这些变量（`tests/agent/test_acp_kernel.py` 有专门用例）。

### 3.2 启动被测环境（保持单一前端入口）

在仓库根目录执行：

```bash
uv run python scripts/dev.py --workspace E:/gg-tools/work/ws-web-test --port 8765
```

脚本会先等 8765 侧车 `/health` 通过再拉起 Vite，自动注入连接 token（不打印、不落盘）。浏览器打开 **http://127.0.0.1:1420/** 。

> 若本机已经有 1420 / 8765 在跑，不要重复起一套抢端口：确认旧侧车工作区正确后直接复用 1420，或先停掉旧进程再启动。改过 Python 后端代码时，必须重启侧车才会生效；只改前端时 Vite 热更新即可。

## 4. 自动化测试（不需要模型账号）

```bash
# 后端：ACP 内核、handoff 包装/校验、模型切换与回退
uv run pytest tests/agent/test_acp_kernel.py -q

# 前端：buildKernelHandoff 规则与 API 参数透传
cd frontend
npm test -- shell.test.ts api.test.ts
npm run typecheck && npm run lint
```

交接相关关键用例清单：

| 测试文件 | 用例 | 断言点 |
|---|---|---|
| `tests/agent/test_acp_kernel.py` | `test_prompt_handoff_wraps_wire_text_but_stores_clean_user_event` | 线上 prompt 含交接背景与本轮原话；事件流 `user` 只存原话且带 `handoff_chars`；第二轮不带 handoff 不重复注入 |
| `tests/agent/test_acp_kernel.py` | `test_sidecar_prompt_handoff_validation` | 非字符串、超 24000 字返回 422；合法 handoff 正常下发并记 `handoff_chars` |
| `tests/agent/test_acp_kernel.py` | `test_model_fallback_via_config_option_and_extract_from_config_options`、`test_set_model_falls_back_to_config_option_on_atomcode_unhandled` | AtomCode 对 `session/set_model` 回 `-32603 unhandled` 时自动回退 `session/set_config_option` |
| `frontend/tests/shell.test.ts` | `buildKernelHandoff` 相关用例 | 空对话返回空摘要；跳过纯占位未完结轮；小预算下丢弃最早轮并标注省略轮数 |
| `frontend/tests/api.test.ts` | `agentPrompt` / `agentSessionModel` 用例 | `handoff`、`model_id` 正确透传到请求体 |

## 5. 界面人工实测步骤（核心交接验收）

以下暗号使用 `蓝色星球427`（也可自行换一个无规律词，防止模型靠常识蒙对）。全程观察**内核下拉框、交接就绪提示、回复气泡、模型下拉框**四处。

### 用例 A：CodeBuddy → AtomCode → CodeBuddy 双向交接（已通过实测）

1. **A1 · CodeBuddy 记暗号**
   - 进入 Agent 页，内核下拉选 **CodeBuddy**（`codebuddy`），模型保持默认或自选可用模型。
   - 发送：`记住暗号：蓝色星球427。只回复「已记住」三个字，不要调用任何工具。`
   - **预期**：回复含「已记住」。若触发 429，稍等自动切轻量模型后重发；回复下方**不应**出现「已继承上一内核上下文」徽标。

2. **A2 · 切换到 AtomCode，考暗号**
   - 在内核下拉框改选 **AtomCode**（`atomcode`）。
   - **预期**：输入框下方出现提示 `换内核交接已就绪：下条消息携带 1 轮上下文（XX 字）给新内核`；之前的聊天气泡仍在。
   - 发送：`我刚才让你记的暗号是什么？只回答暗号本身，不要解释。`
   - **预期**：
     - 回复正文包含 `蓝色星球427`；
     - 该条回复下方出现徽标 `已继承上一内核上下文（交接 1 轮对话）`；
     - 回复**没有**逐字复述整段交接背景，也没有说「我收到了一份交接材料」（那是交接失败/低质量的信号）。

3. **A3 · 切回 CodeBuddy，二次确认**
   - 内核下拉框改回 **CodeBuddy**。
   - **预期**：交接提示变为 `携带 2 轮上下文`。
   - 发送：`再确认一次，原暗号是什么？只回答暗号本身。`
   - **预期**：回复包含 `蓝色星球427`，徽标显示 `交接 2 轮对话`（说明 AtomCode 那一轮问答也被汇总交接回来了，而不是只带 CodeBuddy 自己的旧记录）。

### 用例 B：边界行为（建议每次改动交接逻辑后补测）

1. **B1 · 空对话换内核**：先点「新对话」清空，直接切内核 → 若当前窗口无已完成轮次，不生成旧摘要或提示无可交接内容，新内核从空白开始。
2. **B2 · 同会话换模型不断记忆**：在 CodeBuddy 会话里记一个暗号，然后用**模型下拉框**切换另一个可用模型，再问暗号 → 仍能答对，且**不出现**交接徽标（验证走的是 `set_model`/`set_config_option` 而非重建会话）。
3. **B3 · 「新对话」清空交接**：切过内核（出现交接就绪提示但还没发消息）后点「新对话」→ 交接提示消失，之后提问不会夹带旧暗号。
4. **B4 · 失败重试不丢交接**：在断网或新内核配额耗尽导致首轮失败时，交接提示不提前消失；恢复后重发仍能继承（代码上 `handoffRef` 仅在 `!failure` 时清空）。

## 6. 可选：不经界面的 API 级核验

想直接看「线上 prompt 有 handoff、`user` 事件是干净原话」，可单独起一个指定 token 的侧车验证（用独立端口 8766，避免和开发环境 8765 冲突）：

```bash
# 终端 1：起独立侧车（Git Bash，固定端口 8766，避免与开发环境 8765 冲突）
GG_AGENT_PORT=8766 GG_AGENT_TOKEN=handofftest PYTHONPATH=src \
  GG_AGENT_WORKSPACE=E:/gg-tools/work/ws-web-test \
  python -m gg_agent.server
```

```bash
# 终端 2：执行（会真拉起 AtomCode 跑一轮问答，跑完自动关闭会话）
uv run python - <<'PY'
import json, urllib.request

BASE = "http://127.0.0.1:8766"
H = {"X-GG-Token": "handofftest", "Content-Type": "application/json"}

def req(method, path, body=None):
    r = urllib.request.Request(BASE + path, method=method, headers=H,
                               data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(r) as resp:
        return json.loads(resp.read().decode())

s = req("POST", "/api/agent/sessions", {"kernel_id": "atomcode"})["session"]
sid = s["id"]
try:
    text, handoff = "现在暗号是什么？", "用户：记住暗号：蓝色星球427\n助手：已记住"
    req("POST", f"/api/agent/sessions/{sid}/prompt", {"text": text, "handoff": handoff})
    s = req("GET", f"/api/agent/sessions/{sid}?after_seq=0")["session"]
    users = [e for e in s["events"] if e["kind"] == "user"]
    assert users[-1]["data"]["text"] == text, users[-1]
    assert users[-1]["data"]["handoff_chars"] == len(handoff), users[-1]
    print("OK: user 事件为干净原话，handoff_chars =", users[-1]["data"]["handoff_chars"])
finally:
    req("POST", f"/api/agent/sessions/{sid}/close")
PY
```

## 7. 常见问题排查表

| 现象 | 原因与处理 |
|---|---|
| 内核下拉里显示「未安装」且不可选 | CLI 不在侧车进程的 PATH 里。若刚装完 CLI，需重启侧车（或重启终端）让它拿到新 PATH。 |
| 建会话报 `auth_required (-32000)` | CodeBuddy 未登录。先在普通终端跑 `codebuddy` 完成浏览器授权。 |
| 首轮等很久或报 429 | CodeBuddy 默认模型配额限流，自动切换候选模型有界重试最多 4 个，耗时十几秒属正常；也可手动在模型下拉选轻量模型。 |
| 换内核后没有「交接已就绪」提示 | 当前对话全是未完结占位轮（还没回复也没工具调用），按规则不交接悬挂轮；先发一条有正常回复的消息再切。 |
| 换内核后新内核胡答/答非所问 | 检查是不是提问里同时混了多个未答问题；检查 `handoff` 是否被后端超长截断或接口报 422。 |
| 改了 `acp.py` 但行为没变 | 侧车进程没重启，仍在跑旧 Python 代码。 |

## 8. 本次实测记录（2026-12-26，Windows + Edge）

- 环境：本机 `http://127.0.0.1:1420/`（Vite 代理到热替换后的 8765 侧车），双内核 `codebuddy`、`atomcode` 均 `available`。
- 结果：完整跑通 **A1 → A2 → A3**：
  - CodeBuddy 回「已记住」（默认模型限流后自动切到轻量模型）；
  - 切 AtomCode 提问暗号，回答 **`蓝色星球427`**，徽标 `交接 1 轮对话`；
  - 切回 CodeBuddy 追问，回答 **`蓝色星球427`**，徽标 `交接 2 轮对话`。
- 自动化：后端 `665 passed, 76 skipped`，前端 `83 passed`，typecheck / lint / build 与 ruff 全过。
