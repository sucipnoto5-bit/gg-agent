### Added
- 转区启动模块（#85）：LE/LR/Ntleas 降级链 + 工具探测 + 每游戏启动
  记忆 + 失败分类反馈，Windows 真机效果待 #40。
- 逐卷哈希点名（#68）：粘贴校验列表点名坏卷/缺卷/多余卷
  （`POST /api/extract/volumes/verify`）。

### Fixed
- `gg-agent mcp`/`pipeline` CLI 入口接通（#76，cli_registry 挂载）。
- 桌面壳异常退出后侧车靠父进程看门狗自退，不留孤儿进程占端口（#69）；
  Windows/macOS 异常退出路径待真机复验。
