## 网盘全渠道打通与网页/OAuth 自动登录

- 15 个网盘/Telegram 渠道统一为可用入口（不再出现 `pending` 占位）：百度/夸克/123/PikPak/Mega 走 pan-engine 直连；阿里/UC/天翼/移动/115/迅雷/Google Drive/OneDrive/Dropbox 走本地托管 OpenList 驱动桥接（独立进程、仅本机回环通信、凭证留在引擎侧）；Telegram 支持公开频道免登与手机号/扫码。
- 新增「解析分享 / 转存到自己网盘 / 浏览网盘目录下载」链路（引擎 `openShare/listDir/saveShare` 与原生分享解析补充）；新增网页登录自动回传（6 家官方网页登录后自动抓取凭证回填并真实校验）与自有 OAuth 本地回调（Google Drive/OneDrive/Dropbox，PKCE + state 校验，127.0.0.1 本地端口）。
- 修复窗口/任务栏图标与界面 G 标不一致（`icon.ico`/`icon.png` 同源并加回归测试）；桌面壳侧车 stderr 落 `%TEMP%/gg-agent-sidecar.log` 便于排查启动失败；pan-engine 断流立即唤醒等待请求并支持自动重启恢复。
