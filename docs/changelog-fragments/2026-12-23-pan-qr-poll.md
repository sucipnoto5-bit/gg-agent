### Added
- 网盘扫码登录进度接口：`GET /api/downloads/qr/poll?provider=&qr_id=` 透传
  pan-engine `pollQR`，`state` 是 `waiting/scanned/confirmed/expired/
  rejected`，只有 `confirmed` 算登录生效（带回 `account`，不含令牌）。

### Fixed
- `GET /api/downloads/qr/status` 回的是验证码挂起列表（`pendingCaptchas`），
  不是扫码进度：二维码 id 不在里面，拿它当进度第一次轮询就会误报登录
  生效。没配引擎时它回 501（此前起空进程报 500）。
- mock pan-engine 的 `startQR` 按真引擎形状回 `{id,image,hint}`，补
  `pollQR`（`GG_MOCK_QR_STATES` 指定状态序列）。
