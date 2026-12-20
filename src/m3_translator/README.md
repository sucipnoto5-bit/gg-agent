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