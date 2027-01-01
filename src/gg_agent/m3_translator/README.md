# M3 AI 翻译（三路线 + Agent 决策）

## 三路线

| 路线 | 适用 | 实现 |
|---|---|---|
| A 找现成中文 | 有成熟汉化 | 搜索→质量排序（已通关验证 > AI机翻）→部署 |
| B AI完整翻译+写回 | 引擎可写回 | 提取→翻译→写回→校验（集成 GoBlingChair/ATT 后端） |
| C 游戏内实时翻译 | IL2CPP/加密/写回风险高 | 集成 LunaTranslator/XUnity.AutoTranslator |

## Agent 路线决策器

引擎检测 → 自动选路线：
- RPG Maker / KiriKiri / Ren'Py（明文易写回）→ B 优先
- Unity IL2CPP + stripped typetree → C 优先（写回风险高）
- 有现成高质量汉化 → A 无条件优先

## 翻译后端

Ollama 本地（离线兜底）+ DeepL/OpenAI 兼容 API（高质量可选）+ 翻译专用小模型（速度档）。

## 技术资产（汉化项目实测沉淀，Unity IL2CPP 写回全链路）

- bundle 解压：自研 UnityFS 头解析 + LZ4HC 分块解压（绕开 UnityPy 4GB 限制）
- 文本定位：`[int32 LE 长度][UTF-8]` 前缀识别 + 字段级富文本扫描
- 安全写回：lz4hc 重压缩 + 目录累积偏移修正 + 重载校验
- **已验证结论**：
  - pack='none' 必炸（9.28GB 超 uint32 块头上限）
  - pack='lz4hc' 可行（128KB 分块，对象数校验通过）
  - 字节流盲扫必坏档（误匹配压缩噪声），必须对象级 raw_data 修改
  - 等长替换不可行（中文译文天然短于日文，填充垃圾字质量不可接受）
## VNDB 数据源与补丁标注（issue #38）

- `patch_types.py`：补丁类型标注层（人工/AI 润色/纯机翻/未知 + 适用发行版
  Steam/DL/打包版 + 来源/置信度）。VNDB 与资源站都没有现成类型字段，
  靠文案声明/人工纠正标注；未知不冒充人工，AI 补丁永远明标。
- `vndb.py`：Kana API 客户端（限流自律 180/300s、429 冷却、内存+磁盘缓存、
  过期缓存降级）+ 标题匹配（置信度、歧义不自动绑定）+ release 发行版
  形态推断（标 inferred）。侧车端点 `POST /api/vndb/match`、
  `POST /api/translate/patch-check`。
- 在线补丁数据源本身未接：等 Sato 拍板与站点许可，不做未许可抓取。

## 内置轻量翻译层（issue #36，`builtin.py`）
不依赖 Luna 外部进程：后端可插拔（Ollama 本地 / OpenAI 兼容 API 自备 key /
微软·谷歌免费非官方端点默认关闭显式启用）+ 降级链 + 原文哈希缓存 +
上下文窗口 + 术语表 + 拒答检出。原文来源：Luna WS（有启用后端时自动翻译）、
剪贴板监听、手动输入；OCR 只留接口。key 走 core.crypto 加密落库只写不读。
端点：POST /api/translate、GET/POST /api/translate/backends、
POST /api/translate/backends/test、剪贴板 start/stop/status，SSE translate 广播。
前端悬浮译文窗 TranslateOverlay（Tauri 置顶待 Windows 真机）。

### 拒答检出与降级（#240 E 线，`quality.py`）

商用 API 的内容审查不绕、也不该绕（违反服务条款且不可持续）。模型拒答时
如实检出（多语言拒绝措辞 / AI 自我标识与政策声明 / 原样复读原文 / 空或
纯符号输出），带上下文的先去上下文重试一次，仍拒就换链上下一个后端；
全链拒答抛 `backend_refused`，与真失败分开报——拒答的输出绝不进缓存，
绝不假绿。整包流水线另有一层批次级编排（`BatchChainTranslator`）：拒答
条目按「批次减半 + 去上下文」重试一轮，主后端连续 N 批没翻出来自动切
下一个启用后端，重试与切换事件进 SSE `translate_pipeline` 进度流；
N 与占位符重试开关在 `POST /api/translate/backends` 的 `chain` 字段配置。

### 本地特化模型推荐配置（galgame 正解）

galgame 翻译的质量与「拒答」问题，社区标准解法是本地开源特化模型：
没有内容审查，对游戏文本的语感也更好——根本没有甲可破。推荐
**sakura 系列**（Galgame 特化，日译中效果最好）：

```bash
# Ollama（侧车默认端点 http://127.0.0.1:11434/v1，零配置本地）
ollama pull qwen2.5:7b          # 通用兜底
# sakura 出 gguf 后：用 Modelfile 导入，或直接选支持 OpenAI 兼容的推理壳
# LM Studio：本地起服务后端点填 http://127.0.0.1:1234/v1
```

- 翻译设置里启用「Ollama」后端，base_url 保持 `http://127.0.0.1:11434/v1`，
  模型名填已拉取的模型；LM Studio 用 openai_compatible 后端填 `/v1` 端点。
  回环端点视为本地：即使误填了 key 也不发 Authorization 头。
  `list_models(base_url)` 可列端点可用模型（GET `/v1/models`）。
- 7B 级模型显存不够就选更小量化（q4）；翻译速度本地 GPU 一般每秒数条，
  整包流水线逐条进度落库，中断续翻不重头。
- 免费在线端点（微软/谷歌）默认关闭、显式启用才用，随时可能被限流。

## Ren'Py 启动前翻译（CLI）

使用 Ren'Py SDK 为可信的、有源码的项目生成一套新模板，语言标识例如 `template`。
GG-Agent 读取 `game/tl/template/` 下的 `.rpy` 翻译模板，不执行游戏、不拆封包。
当前支持简单的对白和 `old`/`new` 字符串块；菜单、设置和选项只有在引擎已抽取成
可翻译字符串时才会进入补丁。复杂对白块、已有译文的模板和无法识别的语句会拒绝处理。

```bash
# 预览：输出条目 ID 和原文，不调用模型、不写入游戏。
uv run gg-agent renpy-localize /path/to/project template zh_hans

# 本机运行 Ollama、已有支持结构化输出的模型时：
uv run gg-agent renpy-localize /path/to/project template zh_hans \
  --model your-local-model --guidance '人名保留原文，菜单用简短译法' --apply

# 不需要模型：从本地 JSON 导入译文。格式为 {"条目 ID": "译文"}。
uv run gg-agent renpy-localize /path/to/project template zh_hans \
  --translations /path/to/translations.json --apply
```

若下载包已包含这个模板，也可显式选择在解压入库后生成补丁：

```bash
uv run gg-agent pipeline /path/to/workspace /path/to/game.zip demo \
  --renpy-localize template zh_hans your-local-model --guidance '菜单用简短译法'
```

不加 `--renpy-localize` 就只入库。若翻译失败，结果会指出 `localization` 阶段失败，
已入库的原版仍在；修好模型或模板后可在该目录运行 `renpy-localize`，不用重新下载。

补丁只写入新建的 `game/tl/gga_zh_hans/localization.rpy`，不覆盖已有语言目录。
引擎可用 `RENPY_LANGUAGE=gga_zh_hans` 选择该语言（游戏自己的 `config.language`
可能有更高优先级）；若要撤销，在关闭游戏后把整个 `gga_zh_hans` 目录移到 `game/`
之外，连同 Ren'Py 可能生成的 `.rpyc` 一起移走。当前不处理字体、图片内文字；
CLI 本身是单次执行，断点续跑在下面的侧车整包流水线里；桌面任务队列与
启动器自动选语言未接。

## Ren'Py 整包机翻流水线（侧车，#240 T1）

启动前批量出中文版：扫描游戏目录定位 `game/tl/<模板>/` 翻译模板，经翻译
后端批量机翻，写回独立的 `gga_<目标>` 语言目录。与 Luna 实时线完全独立
（见 `docs/translation-boundary.md`：整包机翻属内置层批量线）：只读模板、
只新增文件，不启动游戏、不碰运行时文本。

- 断点续翻：逐条进度落工作区库；侧车重启（上个进程留下的 running 会对账成
  interrupted）、取消或部分失败后重新开始，只补没翻完的条目，已翻好的不重翻。
- 部分失败如实计数：哪条失败记哪条，整包绝不带失败条目写回补丁。
- 质量线（#240 E 线）：每游戏可选 `glossary.json`（放游戏目录根，术语 →
  固定译法），机翻时注入提示词并做译后校验，漏翻计 warning 不拦写回；
  占位符/标签（Ren'Py `[player]`、`{w=2}`、`\n`）译后校验，坏了可选单条
  重试（翻译设置的 `chain.retry_invalid`），仍坏如实计失败——坏译文绝不
  上屏；拒答检出与降级链见上文「拒答检出与降级」。status/SSE 快照带
  `warnings` 计数，供人工核对。
- 回滚：把游戏里的 `gga_<目标>` 目录整体移进工作区 `backups/translate-pipeline/`
  （只移动不删除），游戏回到打补丁前状态；回滚后重新开始用已存译文直接重装。
- 抽检：完成后随机抽 N 条原文/译文供人工核对；机器翻译质量要人看过才算数。

侧车端点：`POST /api/translate/pipeline/start`（`game`=工作区相对路径、
`target`=目标语言、`backend`=内置后端名、`template` 可省——只有一个模板时
自动选定）、`GET /api/translate/pipeline/status`（阶段/已翻/总数/失败数/
警告数，可轮询）、`POST .../cancel`（协作式：当前批次收尾后停）、
`POST .../rollback`、`GET .../sample?count&seed`、
`GET/PUT /api/translate/glossary?game=…`（每游戏术语表读写）。
进度同时经 SSE `translate_pipeline` 事件广播。

翻译后端默认走内置翻译层，要先在翻译设置里启用并配置（未启用回 409 明说，
不静默换后端）。当前不做：GUI 界面、RPG Maker 等其他引擎、字体/图片内文字。
真游戏样本验证归后续（本机回归全部用假后端，不调网络）。

Mac 无窗口回归：`uv run pytest tests/m3_translator/test_renpy_patch.py`。
样例经过本地 HTTP 下载、解压入库及补丁生成，模型响应为测试替身；该回归不代替
Ren'Py SDK 加载校验或 Windows 游戏画面验收。
