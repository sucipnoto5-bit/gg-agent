# 侧车业务 API 与 GUI 接线

Python 侧车（`gg_agent.server`）把后端服务层接成了 localhost HTTP API，React 五页
直接用它。这份文档写端点、安全形状、开发模式怎么跑，以及哪些东西还没接——
没接的在 API 和 UI 里都明说，不拿占位冒充功能。

## 跑起来（开发模式，纯浏览器 + 侧车）

```bash
# 1. 侧车。工作区就是四区根目录，第一次跑会自动建 downloads/extracted/games/backups
GG_AGENT_WORKSPACE=~/GG-Agent GG_AGENT_PORT=8765 GG_AGENT_TOKEN=<自己定一个> \
  uv run python -m gg_agent.server

# 2. 前端。Vite 把 /api、/events、/health 代理到 127.0.0.1:8765
cd frontend && npm ci && npm run dev
```

打开 http://127.0.0.1:1420，第一次会让你填 token（就是上面定的那个，存浏览器
localStorage），或者启动 Vite 时给 `VITE_GG_TOKEN`。侧车不在 8765 的话用
`GG_AGENT_SIDECAR_URL` 指过去。

Windows PowerShell 里环境变量要分开设：`$env:GG_AGENT_PORT="8765"` 这样逐条来。

## 安全形状

- 只绑 `127.0.0.1`，每个请求都要 `X-GG-Token`，`secrets.compare_digest` 比较。
  持有 token 的就是本机 GUI，这不是多用户权限系统；下面的确认 token 防误点和重放，
  不是防 token 持有者本人。token 不进 URL 查询串，SSE 也是用 fetch 流带头订阅，
  没用带不了自定义头的 EventSource。
- 路径参数一律四区相对路径（`downloads/包.7z`、`games/游戏名`）。绝对路径、盘符、
  `..`、不在允许区、任一层是符号链接，全部在进服务层之前 422。服务层
  （`agent.tools` / `m5_library.uninstall`）自己还有一层核查，删除面不靠单层把关。
- 清理和卸载是计划 → 确认 → 执行。计划存在服务端（30 分钟过期），GUI 只能拿
  `plan_id`，改不了计划本体；确认 token 本地生成、一次性、绑定计划哈希，
  用的是既有确认门，没复制逻辑。执行过再重放同一 token 会拿到 409。
- 错误统一是 `{"error": {"code", "message", "details"}}`。`code` 给 GUI 分支，
  `message` 给人看。
- 解压密码只在内存里过手，不进 op_log、任务记录、SSE 事件或错误消息，
  全链路测试里专门断言过。

## 端点

| 端点 | 说明 |
|---|---|
| `GET /health` `/version` `/events` | 探活、版本、SSE 事件流（job/extract/cleanup/uninstall/library/pan） |
| `GET /api/status` | 版本、工作区、能力清单（没接的能力在这里明说） |
| `GET /api/files?zone=downloads` | 列某个区的文件 |
| `GET /api/library/games` · `POST /api/library/scan` | 游戏库列表、扫描登记 |
| `GET /api/library/storage` · `GET /api/library/junk` | 四区占用、垃圾候选（只列不删） |
| `POST /api/library/deploy` | extracted 目录部署到游戏区 |
| `POST /api/extract/plan` | 只读检查：格式/后端/清单/加密/缺卷/安全拦截原因 |
| `POST /api/extract/jobs` | 异步解压（可带密码、可 `deploy_as` 解完直接部署），202 + 任务 |
| `GET /api/jobs` · `GET /api/jobs/<id>` | 任务表（内存只留最近 100 个，100 条以前的任务从 jobs 查询拿不到，完整历史在 op_log） |
| `POST /api/downloads/detect` | 文案里识别直链和网盘链接+提取码 |
| `POST /api/downloads` · `GET /api/downloads` | 直链下载任务（续传/校验/进度）、任务列表 |
| `POST /api/cleanup/plan|confirm|execute` | 清理中间文件，可勾选子集，进隔离区 |
| `POST /api/uninstall/plan|confirm|execute` | 卸载游戏，存档在删除面内会拒绝执行 |
| `POST /api/translate/parse-share` | 路线A 文案解析 + 候选质量排序 |
| `POST /api/translate/engine` | 引擎检测 + Luna 配置预览 |
| `POST /api/translate/search` | 501：在线搜汉化还没有资源站源 |
| `GET /api/openlist/list?path=/` | OpenList 渠道枚举（挂载的网盘/目录，需配置环境变量） |
| `POST /api/openlist/download` | OpenList 渠道下载（异步任务 + 进度），文件落在下载区 |

长任务跑后台线程，进度经 SSE 推，任务表也能轮询。清理/卸载同步执行但发 SSE 事件：
同盘移动通常瞬间完成，跨盘大游戏会占住那一个请求线程，其它请求不受影响。
真觉得慢了再把它们也挪进任务表。

下载的进度是真字节数。解压的进度只到「第几层、哪个包」——7z 外部进程的百分比
没接，UI 也就不编百分比。

## 还没接的，别误会

- **网盘**：`GG_AGENT_PAN_ENGINE` 没配置时网盘链接直接 501 说明，不假装入队。
  配置了就走既有 `PanEngineClient`，协议用 mock 引擎在测试里验过，
  真账号扫码和百度都待真机。任务结果说的是 `submitted`（交给了引擎），不是下好了。
- **OpenList 渠道**：`GG_AGENT_OPENLIST_URL` + `GG_AGENT_OPENLIST_TOKEN`
  （token 用 `openlist admin token` 命令查）都配置后，`/api/openlist/*` 端点可用。
  用户在 OpenList 里自己登录迅雷/UC/115 等网盘，凭证只在 OpenList 内部；
  GG-Agent 只凭 token 枚举与下载。两者都缺时端点 501/503 如实报错。
- **LunaTranslator**：引擎检测和配置预览是真的，一键启动待 Windows 真机。
- **在线搜汉化**：没有资源站 fetch 源，501。贴文案解析那半边是真的。
- **M4 数据修改**：后端还没实现，这轮没放假页面。
- **密码库**：解压没给密码时会试库里的候选，但 GUI 还没有往库里加密码的入口
  （凭证存储要走 DPAPI/Secret Service，值得单独一轮）。
- **Tauri spawn**：Rust 代码写了（见下），没在 Windows 上跑过。

## Tauri

`src-tauri/src/main.rs` 启动时 spawn 侧车，从子进程 stdout 读
`GG_AGENT_PORT=` / `GG_AGENT_TOKEN=` 两行（侧车只在 `GG_AGENT_EMIT_TOKEN=1`
时报 token，这根管道归父进程独占），前端经 `sidecar_info` 命令拿地址和 token，
只存内存。退出时 Rust 收掉子进程。

侧车怎么找：`GG_AGENT_SIDECAR_EXE`（打包产物，PyInstaller/externalBin 还没做）优先，
否则 `GG_AGENT_PYTHON` 或 PATH 里的 `python -m gg_agent.server`，
仓库开发时再给 `GG_AGENT_SRC=<repo>/src`。

⚠️ 这份 Rust 是在没有工具链的 Linux 机器上写的，没 `cargo check` 过。
真机第一跑重点看三处：spawn 命令找不找得到 python、读 stdout 三行、
退出收不收得掉子进程。Python 半边有真进程测试覆盖。

## 测试

- `tests/test_sidecar_api.py`：全部走真 HTTP。攻击用例（无/错 token、路径穿越、
  符号链接、确认 token 伪造与重放、SSE 慢客户端灌满队列）+ 直链下载生命周期 +
  mock pan 边界 + 存档门，再加一条真进程全链路：真 7z 头部加密包经 HTTP
  计划→解压→部署→扫描→引擎检测→清理计划/确认/隔离区，SSE 事件也断言。
  没装 7-Zip 时真包用例 skip，不假绿。
- `frontend/tests/api.test.ts`（vitest）：SSE 分帧、错误形态、token 头。
  页面渲染没测，没引 testing-library。
