# 三轨接口（D2 定，侧车业务端点轮更新）

- 侧车：`gg_agent.server`，127.0.0.1，`X-GG-Token` 握手。业务端点已经接通
  （游戏库/解压/下载/清理卸载/翻译检测，SSE 进度），GUI 只认 HTTP。
  端点表、安全形状和没接的部分见 [sidecar-api.md](sidecar-api.md)。
- 安全：所有删除走 `core.safety.recycle`，所有写用户文件走 `guarded_write`，解压先 `validate_archive_entries`。
- 解压：`m2_extractor` 暴露 detect/inspect/extract，返回结构化结果，不抛裸异常给 GUI。
- 下载：`m1_downloader` 的 NetDiskDriver 统一 detect/download/进度事件，三路同接口。
- 编排/MCP：工具注册表是唯一能力面，CLI、HTTP、MCP 都调它；破坏性操作必须带确认 token。
  HTTP 层只做四区路径限定、任务表和计划保管，删除/解压逻辑都在服务层。
