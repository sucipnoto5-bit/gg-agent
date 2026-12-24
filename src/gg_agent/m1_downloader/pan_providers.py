"""网盘清单（#123/#124）：登录入口按 OpenList 驱动生成，不每家重写。

清单以 link-downloader 的网盘范围为底（百度/夸克/123/Mega/PikPak），
按 Sato 2026-12-23 纠正扩充国内与国外常见网盘。登录分三路：
- qr：pan-engine 扫码出码，凭证存引擎侧（DPAPI），GG-Agent 不碰；
- openlist：复用已有 OpenList 中转层驱动与 cookie/凭证（凭证只在
  OpenList 内部），GG-Agent 经 HTTP 枚举/下载；
- none：免登录（Mega 分享直下）；
- pending：引擎暂不支持，界面明说待接，不放假按钮（PikPak 浏览器授权）。
"""

from __future__ import annotations

PAN_PROVIDERS: list[dict] = [
    {"id": "baidu", "name": "百度网盘", "login": "qr", "driver": "BaiduNetdisk"},
    {"id": "quark", "name": "夸克网盘", "login": "qr", "driver": "Quark"},
    {"id": "pan123", "name": "123云盘", "login": "qr", "driver": "123Pan"},
    {"id": "aliyun", "name": "阿里云盘", "login": "openlist", "driver": "AliyundriveOpen"},
    {"id": "uc", "name": "UC网盘", "login": "openlist", "driver": "UC"},
    {"id": "tianyi", "name": "天翼云盘", "login": "openlist", "driver": "189Cloud"},
    {"id": "yidong", "name": "移动云盘", "login": "openlist", "driver": "139Yun"},
    {"id": "115", "name": "115网盘", "login": "openlist", "driver": "115 Cloud"},
    {"id": "gdrive", "name": "Google Drive", "login": "openlist", "driver": "GoogleDrive"},
    {"id": "onedrive", "name": "OneDrive", "login": "openlist", "driver": "OneDrive"},
    {"id": "dropbox", "name": "Dropbox", "login": "openlist", "driver": "Dropbox"},
    {"id": "mega", "name": "Mega", "login": "none", "driver": "Mega"},
    {"id": "pikpak", "name": "PikPak", "login": "pending", "driver": "PikPak"},
    {"id": "telegram", "name": "Telegram", "login": "telegram", "driver": "Telegram"},
]

QR_PROVIDERS = {p["id"] for p in PAN_PROVIDERS if p["login"] == "qr"}


def pan_providers(openlist_configured: bool, pan_engine_configured: bool) -> list[dict]:
    """给前端的清单：每家带当前可用状态，待接/未配置如实标注。"""
    out = []
    for p in PAN_PROVIDERS:
        if p["login"] == "qr":
            ready, note = pan_engine_configured, "" if pan_engine_configured else "网盘服务未配置"
        elif p["login"] == "openlist":
            ready = openlist_configured
            note = "" if openlist_configured else "经 OpenList 中转接入，尚未配置"
        elif p["login"] == "telegram":
            ready, note = True, "公开频道免登录贴 t.me 链接直接下；私有频道需登录凭证，待接"
        elif p["login"] == "none":
            ready, note = True, "免登录，贴分享链接直接下载"
        else:
            ready, note = False, "登录接入待接，贴分享链接可先试"
        out.append({**p, "ready": ready, "note": note})
    return out
