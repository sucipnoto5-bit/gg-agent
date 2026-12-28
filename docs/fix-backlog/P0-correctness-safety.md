# P0：正确性与安全护栏（必须先修）

> 三项均为数据完整性/产品承诺级问题；建议各自独立 PR，不夹带重构。

---

## P0-1：Unity Localization 写回接入 `guarded_write` 并修复写前哈希

**主责**：`m3_translator` + `core.safety` ｜ **优先级**：P0 ｜ **阻塞**：写回失败会损坏 bundle 且不可恢复

### 当前状态
- `src/gg_agent/m3_translator/unity_localization.py:137-185` 的 `apply()` 已实现：UnityPy 读 Addressables bundle → 校验 id 存在 → `validate_text()` 检查占位符多重集合与富文本标签序列 → 改 `m_Localized` → `obj.save_typetree(data)` → `env.file.save(packer="lz4")` → 写 `.gga.tmp` → `os.replace(tmp, bundle)` → 重载校验。
- 经 `src/gg_agent/agent/tools.py:543-555` 的 `unity_localize_apply` MCP 工具暴露；`tests/m3_translator/test_unity_localization.py` 有回归。
- 对照：`src/gg_agent/m3_translator/xunity.py` 与 `renpy_patch.py` 均通过 `core.safety.guarded_write` 写入。

### 缺口（逐条）
1. **未走四步护栏**：`apply()` 直接 `tmp.write_bytes()` + `os.replace()`，没有写前备份，也没有失败回滚，违反 `docs/architecture.md` 安全红线 2 与 `m4_gamedata/README.md`「写操作四步」。
2. **写前哈希计算时机错误**：`unity_localization.py:167` 的 `before = hashlib.sha256(bundle.read_bytes()).hexdigest()` 位于 `os.replace(tmp, bundle)`（第 170 行）**之后**，返回的 `sha256_before` 实际是写后哈希，无法用于变更审计或回滚比对。
3. **失败重载校验无回滚**：第 172-177 行重载校验失败时抛异常，但原 bundle 已被覆盖，没有恢复动作。
4. **备份目录未明确**：`apply()` 签名无 `backup_dir`，需要由调用方（`tools.py` 或 `server.py`）注入工作区备份区路径。

### 实现方案
1. 在 `apply()` 入口、**修改前**计算 `before = sha256_file(bundle)`；把 `env.file.save(packer="lz4")` 的结果作为 `data: bytes` 交给 `core.safety.guarded_write(bundle, data, backup_dir, expected_sha256=None)`。
2. `guarded_write` 已完成「备份（copy2 + SHA256 校验）→ 临时文件原子写 → 写后 SHA256 校验 → 落盘后校验 → 失败回滚」，因此删除 `apply()` 内的 `tmp`/`os.replace`/`before` 逻辑，只保留 UnityPy 重载校验。
3. 重载校验失败时：若 `bak := guarded_write(...)` 返回备份对象，调用 `core.safety.rollback(bak)` 并返回可读错误；同时把 `sha256_before` 设为 `before`、`sha256_after` 设为当前文件哈希。
4. 返回值扩展：`{"locale", "table", "updated", "bundle", "sha256_before", "sha256_after", "backup_path"}`；`backup_path` 为 `str(bak.backup_path)` 或 `None`（文件原不存在时）。
5. `agent/tools.py:543` 的 `unity_localize_apply` 传入 `backup_dir=str(self.ws.root / "backups" / "unity_localization")`（若工作区已有统一备份区命名，按现有口径对齐，不新造目录层级）。
6. `validate_text()` 保留；一次最多 200 条与 4000 字上限保留。

### 验收标准
- 新增/扩展 `tests/m3_translator/test_unity_localization.py`：
  - 成功写回后 `sha256_before != sha256_after` 且 `sha256_before` 等于写入前文件真实 SHA256；
  - 备份区出现 `.bak` 文件，其 SHA256 等于 `sha256_before`；
  - 注入「重载校验失败」（monkeypatch `_tables`）时必须抛异常且原 bundle 字节完全恢复、备份可用。
- 回归 `uv run pytest tests/m3_translator/test_unity_localization.py tests/core/test_safety.py`。
- 安全扫描不得出现新真删调用。

---

## P0-2：翻译后端术语表/上下文能力一致性

**主责**：`m3_translator` + `server.py` ｜ **优先级**：P0 ｜ **阻塞**：用户术语表在两条后端上静默失效

### 当前状态
- `src/gg_agent/m3_translator/builtin.py:100-112` `build_prompt()` 把 `glossary` 与 `context` 拼进 prompt；`OpenAICompatibleBackend.translate`（第 123-157 行）使用它。
- `MicrosoftFreeBackend.translate`（第 188-204 行）与 `GoogleFreeBackend.translate`（第 218-231 行）签名接收 `context, glossary`，但**函数体完全未使用**二者。
- `server.py:3960` `translate_backends()` 的 `public_dict()` 只暴露 `unofficial`；`tests/m3_translator/test_builtin_translate.py` 未覆盖免费端点的术语/上下文行为。

### 缺口
1. 启用 `microsoft_free` 或 `google_free` 时，用户手工维护的 `translate_glossary` 与 5 对上下文静默不生效，译名漂移且无任何提示。
2. 免费端点为非官方接口，随时限流/封禁；目前与 Ollama 混在同一降级链中，可能抢先命中导致质量回退。
3. 前端没有能力字段，无法提示「该后端不支持术语表/上下文」。

### 实现方案
1. 在 `BackendConfig.public_dict()` 增加能力声明字段：`supports_glossary: bool`、`supports_context: bool`、`unofficial: bool`；`default_configs()` 中 `ollama`/`openai_compatible` 为 `True/True`，`microsoft_free`/`google_free` 为 `False/False`。
2. 在 `TranslatorService.translate()` 中，当选定后端的对应能力为 `False` 且 `glossary` 非空或 `use_context=True` 时：
   - 在返回的 `TranslateResult.attempts` 条目里写入 `ignored: ["glossary", "context"]`（按实际忽略项）；
   - 通过 `publish_event("translate", out)` 把该字段传给前端（`server.py:4060-4110` 的 `translate_text` 已把 `result.to_dict()` 展开）。
3. 前端 `TranslateOverlay.tsx` / `TranslatePage`（`App.tsx:971`）展示后端能力标签；若启用免费端点且术语表非空，给出明确提示。
4. 保持默认关闭策略不变；不把免费端点设为默认或推荐后端，不改降级链排序逻辑（由用户显式启用并承担风险）。

### 验收标准
- `tests/m3_translator/test_builtin_translate.py` 新增用例：传入非空 glossary + 上下文时，`OpenAICompatibleBackend` 的 prompt 含术语行；`MicrosoftFreeBackend` / `GoogleFreeBackend` 的 `attempts[0]["ignored"]` 含 `glossary` 与 `context`，且 `public_dict()` 能力字段正确。
- `tests/test_builtin_translate_api.py` 校验 `/api/translate/backends` 返回能力字段、SSE `translate` 事件包含 `ignored`。
- 不破坏现有缓存 key 契约（`cache_key` 仍含 backend_kind/languages/glossary/text）。

---

## P0-3：存档只读解析（ADR-0002 决策三承诺的 MVP 边界）

**主责**：`m4_gamedata` + `m5_library` ｜ **优先级**：P0 ｜ **阻塞**：MVP 承诺「只读解析 + 备份」，目前只交付了备份

### 当前状态
- `src/gg_agent/m4_gamedata/` 仅 `README.md` 与空 `__init__.py`；`docs/sidecar-api.md:212` 如实写着「M4 数据修改：后端还没实现」。
- `src/gg_agent/m5_library/save_backup.py` 已实现多位置探测（`discover_save_locations`）、打包（zip + SHA256 清单 `create_backup_archive`）、校验与恢复（`verify_archive` / `restore_archive`）；`server.py:1503-1890` 已接三段式恢复 API。
- ADR-0002 决策三：`docs/adr/0002-ipc-luna-m4-safety.md:24-28`，MVP 内 M4 边界 = 存档只读解析 + 备份，内存修改与存档写入后置。

### 缺口
1. 无法读取存档内容：看不到金币/HP/道具/已解锁 CG/角色好感等关键字段，开发者与玩家都缺少后续写入修改的安全基线。
2. 无统一「格式识别 → 只读摘要」接口，MCP 工具清单无 `save_inspect`。

### 实现方案（严格只读，禁止写入）
1. 新建 `src/gg_agent/m4_gamedata/save_inspect.py`，提供 `inspect_save_file(path: Path) -> dict` 与 `inspect_save_location(path: Path) -> dict`：
   - **格式识别先于解析**：按魔数/文件名/扩展名判定，支持范围分三档：
     - `rpgmaker_mv_mz_json`：`save*.json`（明文 JSON，MV/MZ 常见）与 `*.rpgsave`（base64 解码后可能 zlib/JSON）；
     - `es3_json`：Easy Save 3 的 JSON 形态（若文件以 `{` 或 `<?xml` 开头按 JSON/XML 解析）；
     - `unknown_binary`：只报格式签名、大小、SHA256、前 16 字节 hex，明确「已识别为二进制，解析器待补」，**绝不盲扫或猜测字段**。
   - **硬限制**：单文件 ≤ 32MB、JSON 解析深度 ≤ 32、数组元素 ≤ 10000、只提取标量与短字符串（≤ 200 字符），超限时返回 `truncated=True` 与原因，不抛未捕获异常。
   - **禁止反序列化不可信对象**：不调用 `pickle.loads` / `marshal.loads` / `eval`；Ren'Py `.save` 二进制与 Ruby Marshal（`.rvdata2`）本轮只归类为 `unknown_binary`。
   - **只读**：所有文件仅 `open(path, "rb")`，不创建、不重命名、不写入任何文件；返回结构 `{"format", "sha256", "size", "truncated", "fields": {path: value}, "warnings": [...]}`。
2. 在 `src/gg_agent/agent/tools.py` 注册只读 MCP 工具 `save_inspect`（参数 `game` + 可选 `location`），annotations 标 `readOnlyHint=True, destructiveHint=False`；在 `mcp_server.py` 的 `_TOOL_SPECS` 补中英描述与参数 schema。
3. 若接入侧车 API，新增 `POST /api/library/games/<name>/saves/inspect`，复用 `server.py:1536` 的 `game_saves` 位置合并与 `_validate_external_save_path` 校验；失败返回人话与格式码，不泄露堆栈。
4. 同步 `docs/sidecar-api.md` 与 `src/gg_agent/m4_gamedata/README.md`，把「只读解析已落地」与「写入/内存修改仍未实现」分开写清。

### 验收标准
- `tests/m4_gamedata/test_save_inspect.py`（新建目录与 `__init__.py`）：
  - 合成 RPG Maker MV/MZ JSON 存档，能读出顶层数值/字符串字段，且原文件 SHA256 前后不变；
  - 合成 `*.rpgsave`（base64 + zlib）能解出 JSON；
  - 随机二进制/超深 JSON/超限文件返回 `unknown_binary` 或 `truncated`，不崩溃、不执行反序列化；
  - 断言生产代码中无 `pickle.loads` / `marshal.loads` / 写文件调用。
- MCP `tools/list` 可见 `save_inspect` 且 `readOnlyHint=True`；调用只读样例返回预期字段。
- 全量门禁与 `scripts/safety_scan.py` 通过。
