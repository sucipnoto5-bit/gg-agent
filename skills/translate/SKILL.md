---
name: translate
description: galgame 汉化流程——选路线（内置翻译层/Ren'Py 补丁/Unity 字符串表/Luna 实时）、术语表、占位符校验与确认门
---

# 翻译（galgame 汉化）

## 先选路线
- 游戏已有中文/汉化补丁：先查库里版本，别重复机翻。
- Ren'Py 游戏：`localize_preview` 读模板 → 逐条译 → `localize_apply`（计划卡+用户确认 token）装 `game/tl/gga_<target>/`，不改原脚本、不覆盖已有补丁。
- Unity Localization：`unity_localize_preview` 分段读表 → `unity_localize_apply` 写回（同样过确认门，单次 ≤200 条）。
- 其它引擎实时翻译：Luna 通道 + 内置翻译层；逐句翻译走翻译层后端，不要用 Agent 模型逐句翻整段文本。

## 译文规矩
- 保留占位符（`[player]`、`{name}`）、标签（`{color}`、`<b>`）、换行；校验不过就修，不要绕过校验强写。
- 人名/地名/技能名进术语表并全程一致；语气贴合 galgame 对话，口语自然。
- 提示词在提示词包里改（translate / translate_realtime），不要在对话里临时拼一套。

## 确认门
- 所有写回（localize_apply / unity_localize_apply）先 `action_plan` 出计划卡，把 summary 给用户看，用户确认拿到一次性 token 再执行；无 token 被拒是正常行为，不要重试绕过。
