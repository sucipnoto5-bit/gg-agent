# P2：术语资产与模型质量基准

> 目标：把「通用模型 + 手工术语表」升级为可量化、可路由的翻译质量体系；不自带模型权重、不做商业模型训练。

---

## P2-1：galgame 领域术语自动挖掘 + 模型质量基准与路由

**主责**：`m3_translator` + 评测 ｜ **优先级**：P2 ｜ **依赖**：P0-2、P1-2

### 当前状态
- `default_configs()`（`builtin.py:65-75`）默认 `ollama` → `qwen2.5:7b`（通用 7B），用户可配 OpenAI 兼容 API 与两个非官方免费端点。
- `translate_glossary`（`migrations/009_translate_layer.py:42-47`）只能前端手工增删；`build_prompt()` 把术语表拼进 prompt，但只对 `openai_compatible`/`ollama` 生效（见 P0-2）。
- `auto_enable.py` 的路线决策器按 VNDB 中文资源与内置后端就绪状态选 `builtin` / `luna_ws`；`realtime.detect_engine` 按文件特征选引擎模板；均为确定性规则，无模型评测依据。
- `docs/reference-projects.md:56` 提到 ATT 的「术语挖掘设计」，但未实现。

### 缺口
1. 无术语自动挖掘：人名/专有名词/术语在长篇对白里前后不一致，只能靠用户手工补表。
2. 无模型基准：没有日→中 galgame 测试集，无法回答「哪个模型在什么档位更快更准」，429 降级只按轻量优先顺序切换候选（上限 4 个）。
3. 无针对 Agent 工具集（19 个 MCP 工具 + 确认门 + 四区规则）的专项提示评测集，技能包（P1-1）效果无法量化。

### 实现方案
1. **术语挖掘**（`m3_translator/term_mining.py`，只读文本分析、不联网）：
   - 输入：`translate_units` 的 `(src_text, tgt_text)` 对（P1-2 落地后）或本地 `.rpy` 模板；
   - 候选规则：日文汉字专有名词、片假名外来语、`《》`/「」内称谓、在同批文本中重复出现 ≥ 3 次且译法不一致的片段；
   - 输出：`translate_glossary` 候选行 `{"src_term", "tgt_term", "note": "mined:<project_id>:<count>"}`，**只写入候选表，不自动覆盖用户已确认术语**，前端提供「一键采纳/忽略」；
   - 对齐 `review_flags` 的 `glossary_conflict` 标记，形成闭环。
2. **翻译基准集**（`tests/fixtures/translation_bench/`）：
   - 20–50 条脱敏/自造的日→中 galgame 对白样本，覆盖：长按对白、占位符 `{}`、富文本标签、人名、菜单短句、数字/单位；附参考译文与硬性断言（占位符/标签保真、长度比、禁换行错乱）。
   - 评测脚本 `scripts/translate_bench.py --model <name> --backend <kind>`：输出逐条耗时、缓存命中率、硬断言通过率、术语一致率，JSON 报告落本地，不上传文本。
3. **路由建议**（确定性、可解释）：
   - 在 `TranslatorService` 的 `attempts` 与前端后端配置页展示最近一次基准结果；
   - 按任务类型给建议：短句/实时字幕优先低延迟本地模型，离线补丁优先高质量模型；**不强行自动改用户配置**，路由改动需用户确认。
4. **Agent 工具集评测**（轻量）：建 10 条固定指令 → 期望工具调用序列的测试集，验证技能包（P1-1）下不越权调用 `*_execute`、不把密码写进 prompt。

### 验收标准
- `tests/m3_translator/test_term_mining.py`：合成 10 条含重复人名与不一致译法的样本，能产出正确候选且不覆盖已确认术语。
- `scripts/translate_bench.py` 可对 Ollama 本地模型跑通并输出 JSON 报告；硬断言失败条目可定位到具体样本。
- `tests/agent/test_skill_tool_sequence.py`：10 条指令全部命中期望工具序列，0 次绕过确认门。
- 文档 `docs/efficiency-research.md` 增「翻译质量基准」小节，明确哪些模型测过、哪些未测。
