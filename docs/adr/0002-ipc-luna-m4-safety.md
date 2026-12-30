# 0002: 侧车 IPC、LunaTranslator 集成形态、M4 边界与软删除策略

- 状态：accepted（Owner 已拍板，依据 issue #1 Muse 审核意见）
- 日期：2026-12-20
- 背景：issue #1（Muse 只读审核）提出六个待拍板决策项，其中四项涉及架构设计，
  必须在写代码前定死，否则 Day 2 之后返工成本极高。

## 决策一：侧车 IPC 用本地 HTTP（非 Tauri invoke）

- Tauri shell spawn Python 后端（`gg-agent serve`），绑定 `127.0.0.1:随机端口`，
  前后端业务通道全走 HTTP/WebSocket。
- Tauri invoke 只保留给壳自身能力（窗口管理/托盘/打包钩子），业务零 invoke。
- 理由：①MCP server 与 HTTP 同构，stdio→HTTP 桥接零成本；②后端脱离 Tauri 独立可测
  （curl 直接打）；③浏览器调试友好；④职责清晰，避免 invoke 通道膨胀成泥球。
- Day 2 落地：`gg_agent/server.py`（FastAPI/uvicorn，localhost-only，token 握手防跨站）。

## 决策二：LunaTranslator 集成形态 = 外部进程 + 配置文件驱动

> 状态更新（2026-12-29，#241，superseded-in-part 待 Owner 定性）：本节写的是 GG-Agent 自己的行为边界——GG-Agent 亲手不做注入，把 Luna 当黑盒外部进程这一点不变。LunaTranslator 自身作为独立工具对游戏进程的注入是 Luna 自己的行为（用户自行启用），与 GG-Agent 的集成方式（spawn/配置文件/网络服务）不构成代码链接。分工表与降级顺序见 [translation-boundary.md](../translation-boundary.md)。

- **不注入 GPL DLL 进游戏进程**（许可证最说不清的路，Muse 指出的矛盾点）。
- GG-Agent 把 LunaTranslator 当**黑盒外部进程**：写它的配置文件/命令行参数 → spawn → 监控。
- 同理适用所有 GPL 组件（aria2/7-Zip 本来就是 CLI 黑盒，无新增成本）。
- 代价：失去"深度内嵌"能力（如自定义翻译弹窗样式），换取许可证干净。可接受。

## 决策三：M4 在 MVP（15天）内的边界 = 只读解析 + 备份，内存修改后置

- MVP 内 M4 只做：存档文件**只读解析**（.es3/RPG Maker JSON 系）+ **备份**（core.safety 四步）。
- 内存修改（CE 式扫描/锁定）、存档写入修改 → **后置到 MVP 之后**（阶段4 再评估）。
- 理由：内存修改是"难度太大"类需求（Owner 原则：简单的先做，难的逐一讲，真做不了再讲）；
  且 CE 集成涉及驱动级操作，安全护栏成本高，不该挤占 MVP。
- architecture §6 阶段规划已同步此边界（不是砍范围，是定边界）。

## 决策四：软删除 = 回收站优先 + 盘类型前置检查 + 隔离区兜底

- 删除前检查：目标盘类型（固定盘/网络盘/USB/可移动）+ 回收站配额。
- 网络盘/USB/超配额 → **拒绝回收站删除**，改走**自建隔离区**（`隔离区/日期/` 移动 + 保留期 30 天）。
- 理由：Muse 指出回收站红线在目标场景最不可靠——要删的正是几 GB 游戏包，
  网络盘/超配额时 send2trash 可能永久删除（有上游 issue 记录）。
- 隔离区是"回收站不可用"时的兜底，不是替代：本地固定盘仍走回收站（用户可还原）。
- send2trash 无还原 API → op_log 记录隔离区路径，"日志可撤销"通过**移动而非删除**实现。

## 决策项归属表（issue #1 六项全部落定）

| # | 决策项 | 结论 | 落点 |
|---|---|---|---|
| 1 | 分支保护与凭证拆分 | Owner 手动开 ruleset；agent 凭证降级 fine-grained（无 admin/workflow） | issue 回复 + Owner 操作 |
| 2 | 15天并行轨道 + IPC | 三轨（后端/GUI/验证spike）；IPC=本地 HTTP | 本 ADR + dev-schedule 修订 |
| 3 | M4 边界 | 只读解析+备份，内存修改后置 | 本 ADR + architecture §6 |
| 4 | LunaTranslator 形态 | 外部进程+配置文件（不注入 GPL DLL） | 本 ADR |
| 5 | 软删除 | 回收站+盘检查+隔离区兜底 | 本 ADR + Day2 core.safety 设计 |
| 6 | 主体许可证 | MIT（LICENSE 已补，与 pyproject 一致） | LICENSE 文件 |

## 后果

- 正面：设计先于代码，Day2 起返工风险大幅降低；许可证矛盾点全部消除。
- 负面：LunaTranslator 深度内嵌能力放弃（可接受）；M4 内存修改延后（用户感知小）。
- 遗留：OpenList/Translumo/VNDB 等新底座建议采纳但**未实测**，排入第一周 spike（见 dev-schedule 修订）。