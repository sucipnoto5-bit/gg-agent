## Ren'Py / Unity 静态翻译与 Agent 会话修复

- 新增 `gg-agent renpy-localize`：读取 Ren'Py SDK 生成的空翻译模板，生成独立的 `game/tl/gga_<target>/localization.rpy` 语言补丁；支持本地 Ollama 模型或导入 JSON 译文，`pipeline` 加 `--renpy-localize`。补丁只新建语言目录、不改原脚本；台词带的 `nointeract`、`id "…"` 等语句属性原样带回；首次启动默认使用补丁语言。
- 内置 MCP 新增 `localize_preview` / `localize_apply`（Ren'Py）和 `unity_localize_preview` / `unity_localize_apply`（Unity Localization 字符串表，可选依赖 `unity`/UnityPy）。Agent 可以自己取待译条目、翻译并校验写回。
- Agent 会话只挂 `gg-agent` 一个会话工具；打包侧车支持 `mcp`/`mcp-fetch`/`mcp-fs` 子命令；事件广播带时间戳，回复末尾显示用时与上下文 Token，对话区滚到底部。
- 下载页识别樱之歌的下载页面后改为「在浏览器打开下载页」，不再把 HTML 当直链下载。
