## MCP：download/extract/deploy 改两段式计划卡（issue #179）

- 内置 MCP 的三个直写工具替换为 `download_plan` / `extract_plan` / `deploy_plan`（只读零落盘，出计划卡：来源与落盘位置、体积/条目数、覆盖与缺分卷警告；密码只留服务端、卡面不回显）+ `download_execute` / `extract_execute` / `deploy_execute`（破坏性标注，需 `plan_id + confirmation_code`）。工具总数 16 → 19。
- 确认码只在用户于 Agent 页「Agent 想请你确认」卡片点确认后由侧车签发（一次性、绑定计划、30 分钟过期）；跳过 plan、伪造/重放/过期/取消过的计划一律拒绝且零落盘，自动化测试覆盖。
- 计划状态存工作区 `.gg-agent/plans/`（文件制，HTTP 侧车与 MCP stdio 进程共享）；`cleanup` 的确认码也落盘，修复界面签发、MCP 进程执行时内存对不上的跨进程缺口。
- 界面新增待确认计划卡：标题按动作（下载/解压/入库）、落盘位置与警告、详情折叠 plan_id/有效期，取消为默认焦点、Esc=取消零写入、防连点；确认后显示一次性确认码与「发给 Agent」提示。六语言文案齐。
- 已知边界：`localize_apply` / `unity_localize_apply` 尚未接入同一确认门（另行切片）；Unity bundle 原地改写无自动备份回滚。
