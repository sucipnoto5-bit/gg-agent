"""网盘清单（#123/#124，2026-12-24 架构决策 #162：弃用 OpenList 单轨）。

OpenList 干不了分享链接转存（APP 端核心需求），且用户没有挂载需求，
渠道层移除。各网盘登录模块独立维护：百度/夸克/123 走 pan-engine 扫码
直连（凭证存引擎侧 DPAPI）；其余网盘待接各官方 MCP（都走官方源），
接入前界面明说待接，不放假按钮。

登录分四路：
- qr：pan-engine 扫码出码，凭证存引擎侧（DPAPI），GG-Agent 不碰；
- none：免登录（Mega 分享直下）；
- telegram：独立渠道（#131），公开频道免登录贴 t.me 链接直接下；
- pending：引擎暂不支持，界面明说待接，不放假按钮（PikPak 浏览器
  授权、阿里/UC/天翼等待接官方 MCP；迅雷网页版支持手机验证码/
  账号密码/微信扫码，分享为 pan.xunlei.com/s/，接入前贴链接可先试）。
"""

from __future__ import annotations

PAN_PROVIDERS: list[dict] = [
    {"id": "baidu", "name": "百度网盘", "login": "qr", "driver": "BaiduNetdisk"},
    {"id": "quark", "name": "夸克网盘", "login": "qr", "driver": "Quark"},
    {"id": "pan123", "name": "123云盘", "login": "qr", "driver": "123Pan"},
    {"id": "aliyun", "name": "阿里云盘", "login": "pending", "driver": "AliyundriveOpen"},
    {"id": "uc", "name": "UC网盘", "login": "pending", "driver": "UC"},
    {"id": "tianyi", "name": "天翼云盘", "login": "pending", "driver": "189Cloud"},
    {"id": "yidong", "name": "移动云盘", "login": "pending", "driver": "139Yun"},
    {"id": "115", "name": "115网盘", "login": "pending", "driver": "115 Cloud"},
    {"id": "xunlei", "name": "迅雷云盘", "login": "pending", "driver": "Xunlei"},
    {"id": "gdrive", "name": "Google Drive", "login": "pending", "driver": "GoogleDrive"},
    {"id": "onedrive", "name": "OneDrive", "login": "pending", "driver": "OneDrive"},
    {"id": "dropbox", "name": "Dropbox", "login": "pending", "driver": "Dropbox"},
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
        elif p["login"] == "telegram":
            ready, note = True, "公开频道免登录贴 t.me 链接直接下；私有频道需登录凭证，待接"
        elif p["login"] == "none":
            ready, note = True, "免登录，贴分享链接直接下载"
        elif p["login"] == "pending":
            ready, note = False, "登录待接官方 MCP，贴分享链接可先试"
        else:
            ready, note = False, "登录接入待接，贴分享链接可先试"
        out.append({**p, "ready": ready, "note": note})
    return out
