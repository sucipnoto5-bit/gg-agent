### Added
- Luna WebSocket 原文消费端（#87）：探活/重连/清洗去重/HOOK 判定降级，
  `GET /api/translate/luna-ws/status` 与 `probe|start|stop`；mock 服务
  验过，Luna 真游戏原文待 Windows 真机。

### Fixed
- 百度目录分享下载（#88）：目录条目不过滤，交给 pan-engine 展开。
- 清理计划排除存档目录（#81），源包默认不进清理计划、pan123 扫码
  超时放宽到 180s（#82）。
