"""网盘清单（#123/#124/#162）：各网盘独立登录模块，不走中转。

2026-12-24 Sato 定：OpenList 弃用——分享链接转存它干不了，用户也
没那么多挂载需求。下载页只留贴链接 + 各网盘图标登录 + Telegram。
核心路径是分享链接解析转存，扫码登录保存凭证。清单以
link-downloader 的网盘范围为底（百度/夸克/123/Mega/PikPak），
扩充国内与国外常见网盘。登录分四路（每家独立维护，
见 docs/pan-login-upstreams.md）：
- qr：pan-engine 扫码出码，凭证存引擎侧（DPAPI），GG-Agent 不碰；
- web：独立网页登录模块待接（阿里/UC/天翼/移动/115/迅雷/GDrive/
  OneDrive/Dropbox），明说待接、贴分享链接可先试，不放假按钮；
  迅雷云盘网页版支持手机验证码/账号密码/微信扫码，分享为
  pan.xunlei.com/s/，独立模块接入前贴分享链接可先试；
- none：免登录（Mega 分享直下）；
- telegram：独立渠道，公开频道免登录；
- pending：引擎暂不支持，界面明说待接（PikPak 浏览器授权）。

driver 字段是各家独立模块标识（沿用旧名便于对照上游清单），
不再表示经任何中转层。
"""

from __future__ import annotations

PAN_PROVIDERS: list[dict] = [
    {"id": "baidu", "name": "百度网盘", "login": "qr", "driver": "BaiduNetdisk"},
    {"id": "quark", "name": "夸克网盘", "login": "qr", "driver": "Quark"},
    {"id": "pan123", "name": "123云盘", "login": "qr", "driver": "123Pan"},
    {"id": "aliyun", "name": "阿里云盘", "login": "web", "driver": "AliyundriveOpen"},
    {"id": "uc", "name": "UC网盘", "login": "web", "driver": "UC"},
    {"id": "tianyi", "name": "天翼云盘", "login": "web", "driver": "189Cloud"},
    {"id": "yidong", "name": "移动云盘", "login": "web", "driver": "139Yun"},
    {"id": "115", "name": "115网盘", "login": "web", "driver": "115 Cloud"},
    {"id": "xunlei", "name": "迅雷云盘", "login": "web", "driver": "Xunlei"},
    {"id": "gdrive", "name": "Google Drive", "login": "web", "driver": "GoogleDrive"},
    {"id": "onedrive", "name": "OneDrive", "login": "web", "driver": "OneDrive"},
    {"id": "dropbox", "name": "Dropbox", "login": "web", "driver": "Dropbox"},
    {"id": "mega", "name": "Mega", "login": "none", "driver": "Mega"},
    {"id": "pikpak", "name": "PikPak", "login": "pending", "driver": "PikPak"},
    {"id": "telegram", "name": "Telegram", "login": "telegram", "driver": "Telegram"},
]

QR_PROVIDERS = {p["id"] for p in PAN_PROVIDERS if p["login"] == "qr"}


def pan_providers(pan_engine_configured: bool) -> list[dict]:
    """给前端的清单：每家带当前可用状态，待接/未配置如实标注。"""
    out = []
    for p in PAN_PROVIDERS:
        if p["login"] == "qr":
            ready, note = pan_engine_configured, "" if pan_engine_configured else "网盘服务未配置"
        elif p["login"] == "web":
            ready, note = False, "独立登录模块接入中，贴分享链接可先试"
        elif p["login"] == "telegram":
            ready, note = True, "公开频道免登录贴 t.me 链接直接下；私有频道需登录凭证，待接"
        elif p["login"] == "none":
            ready, note = True, "免登录，贴分享链接直接下载"
        else:
            ready, note = False, "登录接入待接，贴分享链接可先试"
        out.append({**p, "ready": ready, "note": note})
    return out
