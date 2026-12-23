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
上下文窗口 + 术语表。原文来源：Luna WS（有启用后端时自动翻译）、
剪贴板监听、手动输入；OCR 只留接口。key 走 core.crypto 加密落库只写不读。
端点：POST /api/translate、GET/POST /api/translate/backends、
POST /api/translate/backends/test、剪贴板 start/stop/status，SSE translate 广播。
前端悬浮译文窗 TranslateOverlay（Tauri 置顶待 Windows 真机）。
