# P3：M4 数据写入与架构增量优化

> 阶段 4 范围；必须在 P0-3 只读解析与备份闭环通过、且有真实游戏样本验证后才启动。

---

## P3-1：M4 内存修改 + 存档字段级写入 + 修改模板库

**主责**：`m4_gamedata` ｜ **优先级**：P3 ｜ **依赖**：P0-3、P1-1

### 当前状态
- `src/gg_agent/m4_gamedata/` 只有 `README.md`（定义了内存修改、存档编辑、模板库与六条红线），`__init__.py` 为空。
- `docs/adr/0002-ipc-luna-m4-safety.md:24-28` 明确：内存修改（CE 式扫描/锁定）与存档写入修改**后置到阶段 4**。
- `docs/reference-projects.md:74-83`：Cheat Engine 无 LICENSE（只参考 table 格式与思路，不抄代码）；RPG Maker 存档编辑器选型待核实。

### 缺口
1. 无内存扫描/锁定封装；无存档字段级写入；无金币/HP/道具/全 CG 解锁模板库。
2. 六条红线中的「只改数据段不碰代码段」「Agent 提议 → 用户逐点确认」尚无代码落点。

### 实现方案（先存档写入，后内存修改）
1. **存档字段级写入**（基于 P0-3 的 `save_inspect`）：
   - 支持范围限定为 P0-3 已验证可解析的明文/JSON 系格式；二进制格式不开放写入。
   - 复用 `core.safety.guarded_write` 四步：备份 → 原子写 → SHA256 校验 → 失败 `rollback`；写前额外用 `save_backup.create_backup_archive` 打一份存档包。
   - 字段路径白名单（只允许 `save_inspect` 输出的标量字段路径），拒绝新增/删除键、拒绝数组长度变化、拒绝超过阈值数值。
   - MCP 工具两段式：`save_edit_plan`（出计划卡 + 变更前后值对比 + 影响面）→ 用户确认 → `save_edit_execute`（一次性 token + 计划哈希校验）。
2. **模板库**：`assets/gamedata_templates/` 放声明式 JSON 模板（引擎、存档格式、字段路径、值域、说明），不打包任何游戏数据或 CE 驱动。
3. **内存修改（最后做）**：独立子进程做只读扫描 + 显式写，Windows 走 `ReadProcessMemory`/`WriteProcessMemory` 封装；只针对用户明确选定的进程 PID 与地址，禁止内核驱动/反作弊绕过；SECURITY 审核单独立项。
4. 所有写操作进 `op_log`（append-only），记录 `backup_path` 与操作 ID，不记录存档内容明文。

### 验收标准
- 合成 RPG Maker JSON 存档：改金币值成功、备份与 SHA256 校验通过；篡改计划卡或重放 token 被拒；数值越界/未知字段路径被拒；写入后人为破坏落盘能回滚。
- 模板 JSON 通过 schema 校验，不含可执行代码。
- 内存修改未真机验收前不得在 README 标「已可用」。

---

## P3-2：架构增量优化（基于真机采样，不提前重写）

**主责**：架构 + 侧车 ｜ **优先级**：P3 ｜ **依赖**：P1-3

### 当前状态
- `docs/efficiency-research.md` 结论：当前 `Tauri(Rust) 壳 + Python 侧车 + SQLite + React` 短期够用，瓶颈在 I/O 与交互，不在语言。
- 已落地高效设计（勿退化）：aria2 多连接（默认 8 上限 16）、py7zr 进程内解压、Luna WS/SSE 推送、SQLite 单连接复用与串行锁（`core/db.py`）、翻译网络请求移出上下文锁（`builtin.py:297-299`）、侧车启动就绪探测（`scripts/dev.py` + `frontend/src/api.ts:sidecarReady`）。
- 实测瓶颈：GUI 真机交互链路未自动化、百度免费档大文件限制（渠道侧）、侧车冷启动 1–2s、Tauri 首次编译慢（CI 缓存可解）。

### 缺口
1. 无侧车内存/CPU 真机采样数据，无法判断是否需要 Rust 下沉。
2. 下载/解压/翻译三路并发时的资源上限与背压未量化（队列满丢最旧已实现于 `ClipboardWatcher`）。

### 实现方案
1. 在 P1-3 验收脚本中采集侧车进程 CPU/内存峰值与阶段耗时，写入 JSON 报告；以真实数据决定是否做 pyo3 下沉或拆分独立服务进程。
2. 维持现架构做增量优化：Tauri 构建 `Swatinem/rust-cache`、冷启动并发初始化（不牺牲 `sidecarReady` 门控）、SQLite 索引与批量写事务合并。
3. 不迁移到 Electron；不链接 GPL/AGPL 组件。

### 验收标准
- 采样报告落 `docs/efficiency-research.md`：各阶段耗时、内存/CPU 峰值、与优化前对比。
- 任何架构改动前后全量门禁与安装版真实点击验收（含 Agent 内核检测）均通过。
