### Added
- 侧车业务 API：游戏库扫描/列表/存储分析、解压计划与异步任务、直链下载任务、
  清理/卸载的计划-确认-执行、翻译文案解析与引擎检测，进度经 SSE 推送。
  路径参数限定四区，确认 token 一次性绑定计划哈希。
- GUI 五页接真数据：资源/解压/翻译/游戏库/设置，侧车没起、token 错、后端错误
  都有明确状态。开发模式纯浏览器 + 侧车就能跑（Vite 代理）。
- Tauri shell 会 spawn 侧车并把地址/token 交给前端（待 Windows 真机验证）。

### Fixed
- MCP server 和 mock pan-engine 在 Windows cp1252 管道上写中文直接崩——
  这是 main 上 Windows pytest 红的最可能原因，协议编码现在写死 UTF-8。
- 7-Zip 控制台输出固定 UTF-8（`-sccUTF-8`），Windows 上日文清单名不再花。
