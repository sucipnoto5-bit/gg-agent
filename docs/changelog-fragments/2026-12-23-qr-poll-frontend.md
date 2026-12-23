### Fixed
- 前端扫码登录改问 `qr/poll` 按 `waiting/scanned/confirmed/expired/
  rejected` 分支（此前误用验证码挂起列表 `qr/status`，出码 3 秒就清掉
  二维码误报登录已了结）；换 provider/卸载时清轮询定时器。
- 切工作区后 `ToolRegistry` 继续用 server 同一个 `scheduler`，解压/密码
  与 inspect 计划不再两套后端分叉；aria2 临时 conf 的 mkstemp fd 用完即关。
