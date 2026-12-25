"""网盘清单与登录/转存能力声明（2026-12-25 全渠道打通）。

通道划分：
- engine（pan-engine 直连）：百度、夸克、123云盘、PikPak 扫码/OAuth/Cookie 登录，
  Mega 免登录；登录校验走引擎 accounts + refreshAccount；下载走引擎队列（含临时转存）；
  转存走引擎 saveShare（永久转存到指定网盘目录）。
- openlist（本地托管 OpenList 驱动桥接，凭证留在 OpenList 内）：阿里云盘、UC、天翼、移动、
  115、迅雷、Google Drive、OneDrive、Dropbox。登录方式按各驱动原生参数提供表单，
  提交后立即读根目录真实校验。115 额外支持 115 App 官方扫码。
- telegram（pan-engine tg*）：支持手机号验证码登录、扫码登录、代理与 API 配置，公开频道免登直下。

注意：接口里绝不返回 login="pending"；capabilities 只声明真实实现的链路。
"""

from __future__ import annotations

_OAUTH_TOOL_URL = "https://api.oplist.org/"

PAN_PROVIDERS: list[dict] = [
    {
        "id": "baidu",
        "name": "百度网盘",
        "channel": "engine",
        "login": "qr",
        "driver": "BaiduNetdisk",
        "login_modes": [
            {"kind": "qr", "label": "扫码登录", "hint": "用百度网盘 App 或百度 App 扫码"},
            {
                "kind": "token",
                "label": "Cookie / BDUSS 登录",
                "placeholder": "粘贴 BDUSS 值，或完整 Cookie 字符串",
                "help": "浏览器登录 pan.baidu.com 后按 F12 → Application → Cookies 复制 BDUSS",
            },
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": (
            "永久转存到指定目录（百度非会员下载大文件时引擎也会按需临时转存，副本需手动清理）"
        ),
    },
    {
        "id": "quark",
        "name": "夸克网盘",
        "channel": "engine",
        "login": "qr",
        "driver": "Quark",
        "login_modes": [
            {"kind": "qr", "label": "扫码登录", "hint": "用夸克 App 扫码"},
            {
                "kind": "token",
                "label": "Cookie 登录",
                "placeholder": "粘贴完整 Cookie（形如 __pus=…; __puus=…）",
                "help": "浏览器登录 pan.quark.cn 后 F12 → Network → 任意请求头复制 Cookie",
            },
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": "永久转存到指定夸克目录；下载时引擎优先直下、必要时临时转存并自动清理核对",
    },
    {
        "id": "pan123",
        "name": "123云盘",
        "channel": "engine",
        "login": "qr",
        "driver": "123Pan",
        "login_modes": [
            {
                "kind": "qr",
                "label": "扫码登录",
                "hint": "123云盘出码约需 1–2 分钟，请耐心稍候；用 123云盘 App 或微信扫码",
            },
            {
                "kind": "token",
                "label": "Token 登录",
                "placeholder": "粘贴 authorToken（不需要 Bearer 前缀也可）",
                "help": "浏览器登录 123pan.com 后 F12 → Local Storage 复制 authorToken",
            },
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": "永久转存到指定 123 云盘目录（下载受平台免费流量政策约束）",
    },
    {
        "id": "pikpak",
        "name": "PikPak",
        "channel": "engine",
        "login": "qr",
        "driver": "PikPak",
        "login_modes": [
            {
                "kind": "qr",
                "label": "网页授权登录（推荐）",
                "hint": (
                    "自动打开 PikPak 官方授权页，登录并点「授权」后自动回传"
                    "（国内需开代理），无需扫码或手填凭据"
                ),
                "auto_open": True,
            },
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": "永久转存到 PikPak 指定目录；图片、音频和 2 分钟内视频可免登录直下",
    },
    {
        "id": "mega",
        "name": "Mega",
        "channel": "engine",
        "login": "none",
        "driver": "Mega",
        "login_modes": [],
        "capabilities": {"login": False, "check": False, "download": True, "transfer": False},
        "transfer_hint": "Mega 公开分享免登录直接下载到本地，无需先转存",
    },
    {
        "id": "aliyun",
        "name": "阿里云盘",
        "channel": "openlist",
        "login": "form",
        "driver": "AliyundriveOpen",
        "share_driver": "AliyundriveShare",
        "login_modes": [
            {
                "kind": "form",
                "label": "Refresh Token 登录",
                "driver": "AliyundriveOpen",
                "oauth_url": _OAUTH_TOOL_URL,
                "oauth_label": "打开官方换票工具获取 refresh_token",
                "fields": [
                    {
                        "name": "refresh_token",
                        "label": "Refresh Token",
                        "type": "password",
                        "required": True,
                        "placeholder": "粘贴阿里云盘 refresh_token（40 位字符）",
                        "help": "点下方「获取 refresh_token」在官方换票页授权阿里云盘后复制",
                    }
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": "转存分享文件到阿里云盘根目录或指定目录（调官方分享复制接口）",
    },
    {
        "id": "uc",
        "name": "UC网盘",
        "channel": "openlist",
        "login": "form",
        "driver": "UC",
        "login_modes": [
            {
                "kind": "form",
                "label": "Cookie 登录",
                "driver": "UC",
                "fields": [
                    {
                        "name": "cookie",
                        "label": "UC 网盘 Cookie",
                        "type": "textarea",
                        "required": True,
                        "placeholder": "粘贴浏览器 drive.uc.cn 的完整 Cookie",
                        "help": "登录 drive.uc.cn 后按 F12 → Network → 请求头复制 Cookie",
                    }
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": "UC 分享链接可直接解析并转存到指定 UC 目录",
    },
    {
        "id": "tianyi",
        "name": "天翼云盘",
        "channel": "openlist",
        "login": "form",
        "driver": "189CloudPC",
        "login_modes": [
            {
                "kind": "form",
                "label": "账号密码登录",
                "driver": "189CloudPC",
                "fields": [
                    {
                        "name": "username",
                        "label": "手机号 / 账号",
                        "type": "text",
                        "required": True,
                        "placeholder": "天翼云盘账号",
                    },
                    {
                        "name": "password",
                        "label": "密码",
                        "type": "password",
                        "required": True,
                        "placeholder": "天翼云盘密码",
                    },
                    {
                        "name": "validate_code",
                        "label": "图形验证码（提示需要时再填）",
                        "type": "text",
                        "required": False,
                        "placeholder": "若提示需要图形验证码，在此填入后重试",
                    },
                    {
                        "name": "sms_code",
                        "label": "短信验证码（二次验证时填）",
                        "type": "text",
                        "required": False,
                        "placeholder": "若提示需要短信验证，收到后填入并再次保存",
                    },
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "登录后可浏览下载网盘内文件；分享受天翼风控限制建议先下载到本地",
    },
    {
        "id": "yidong",
        "name": "移动云盘",
        "channel": "openlist",
        "login": "form",
        "driver": "139Yun",
        "login_modes": [
            {
                "kind": "form",
                "label": "账号密码登录",
                "driver": "139Yun",
                "fields": [
                    {
                        "name": "authorization",
                        "label": "Authorization（可选，填了可免账密）",
                        "type": "password",
                        "required": False,
                        "placeholder": "浏览器登录云盘后请求头里的 Authorization",
                    },
                    {
                        "name": "username",
                        "label": "手机号",
                        "type": "text",
                        "required": False,
                        "placeholder": "未填 Authorization 时必填",
                    },
                    {
                        "name": "password",
                        "label": "密码",
                        "type": "password",
                        "required": False,
                        "placeholder": "未填 Authorization 时必填",
                    },
                    {
                        "name": "sms_code",
                        "label": "短信验证码（提示需要时再填）",
                        "type": "text",
                        "required": False,
                        "placeholder": "收到短信验证码后填入并再次保存",
                    },
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "登录后可浏览并下载移动云盘内文件；分享链接可先尝试解析直下",
    },
    {
        "id": "115",
        "name": "115网盘",
        "channel": "openlist",
        "login": "qr",
        "driver": "115 Cloud",
        "share_driver": "115 Share",
        "login_modes": [
            {"kind": "qr", "label": "115 App 扫码登录", "hint": "用 115 手机 App 扫码确认登录"},
            {
                "kind": "form",
                "label": "Cookie 登录",
                "driver": "115 Cloud",
                "fields": [
                    {
                        "name": "cookie",
                        "label": "115 Cookie",
                        "type": "textarea",
                        "required": True,
                        "placeholder": "粘贴 115.com 的完整 Cookie（含 UID、CID、SEID）",
                        "help": "浏览器登录 115.com 后 F12 复制 Cookie，扫码不方便时可用此项",
                    }
                ],
            },
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": True},
        "transfer_hint": "支持 115 分享链接解析下载，并可通过 115 分享转存接口保存到自己网盘",
    },
    {
        "id": "xunlei",
        "name": "迅雷云盘",
        "channel": "openlist",
        "login": "form",
        "driver": "Thunder",
        "login_modes": [
            {
                "kind": "form",
                "label": "账号密码登录",
                "driver": "Thunder",
                "fields": [
                    {
                        "name": "username",
                        "label": "迅雷账号 / 手机号",
                        "type": "text",
                        "required": True,
                        "placeholder": "迅雷账号",
                    },
                    {
                        "name": "password",
                        "label": "密码",
                        "type": "password",
                        "required": True,
                        "placeholder": "迅雷密码",
                    },
                    {
                        "name": "captcha_token",
                        "label": "验证码 token（提示风控时再填）",
                        "type": "textarea",
                        "required": False,
                        "placeholder": "仅在提示需要 captcha_token 时填写",
                    },
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "登录后可浏览并下载迅雷云盘内文件；迅雷分享链接也可先尝试解析",
    },
    {
        "id": "gdrive",
        "name": "Google Drive",
        "channel": "openlist",
        "login": "form",
        "driver": "GoogleDrive",
        "login_modes": [
            {
                "kind": "form",
                "label": "Google 账号授权",
                "driver": "GoogleDrive",
                "oauth_url": _OAUTH_TOOL_URL,
                "oauth_label": "打开 Google Drive 授权工具获取 refresh_token",
                "fields": [
                    {
                        "name": "refresh_token",
                        "label": "Refresh Token",
                        "type": "password",
                        "required": True,
                        "placeholder": "粘贴 Google Drive refresh_token",
                        "help": "需能访问 Google 服务的网络环境；授权后粘贴 refresh_token",
                    }
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "公开分享链接可直接下载到本地；登录后可下载自己网盘文件",
    },
    {
        "id": "onedrive",
        "name": "OneDrive",
        "channel": "openlist",
        "login": "form",
        "driver": "Onedrive",
        "login_modes": [
            {
                "kind": "form",
                "label": "微软账号授权",
                "driver": "Onedrive",
                "oauth_url": _OAUTH_TOOL_URL,
                "oauth_label": "打开 OneDrive 授权工具获取 refresh_token",
                "fields": [
                    {
                        "name": "refresh_token",
                        "label": "Refresh Token",
                        "type": "password",
                        "required": True,
                        "placeholder": "粘贴 OneDrive refresh_token",
                    }
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "OneDrive 分享链接免登录解析直下；登录后可下载自己网盘文件",
    },
    {
        "id": "dropbox",
        "name": "Dropbox",
        "channel": "openlist",
        "login": "form",
        "driver": "Dropbox",
        "login_modes": [
            {
                "kind": "form",
                "label": "Dropbox 授权",
                "driver": "Dropbox",
                "oauth_url": _OAUTH_TOOL_URL,
                "oauth_label": "打开 Dropbox 授权工具获取 refresh_token",
                "fields": [
                    {
                        "name": "refresh_token",
                        "label": "Refresh Token",
                        "type": "password",
                        "required": True,
                        "placeholder": "粘贴 Dropbox refresh_token",
                    }
                ],
            }
        ],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "Dropbox 公开分享链接自动转直链下载到本地；登录后可浏览下载自己网盘文件",
    },
    {
        "id": "telegram",
        "name": "Telegram",
        "channel": "telegram",
        "login": "telegram",
        "driver": "Telegram",
        "login_modes": [{"kind": "telegram", "label": "手机号验证码 / 扫码登录"}],
        "capabilities": {"login": True, "check": True, "download": True, "transfer": False},
        "transfer_hint": "Telegram 公开频道贴 t.me 链接免登录直接下；登录后支持私有频道浏览下载",
    },
]

# 保留供兼容查询：现在所有支持扫码/OAuth 的网盘 ID 集合（含 115 扫码与 PikPak 授权）
QR_PROVIDERS = {
    p["id"] for p in PAN_PROVIDERS if any(m["kind"] == "qr" for m in p.get("login_modes", []))
}

ENGINE_PROVIDER_IDS = {p["id"] for p in PAN_PROVIDERS if p["channel"] == "engine"}
OPENLIST_PROVIDER_IDS = {p["id"] for p in PAN_PROVIDERS if p["channel"] == "openlist"}


def get_provider(provider_id: str) -> dict | None:
    for p in PAN_PROVIDERS:
        if p["id"] == provider_id:
            return p
    return None


def pan_providers(
    pan_engine_configured: bool, openlist_configured: bool | None = None
) -> list[dict]:
    """给前端的清单：标明通道、登录方式与真实能力，不再出现 pending 假状态。"""
    if openlist_configured is None:
        import os

        from gg_agent.m1_downloader.openlist_client import find_openlist_binary

        openlist_configured = bool(
            os.environ.get("GG_AGENT_OPENLIST_URL", "").strip() or find_openlist_binary()
        )
    out = []
    for p in PAN_PROVIDERS:
        ch = p["channel"]
        if ch == "telegram":
            ready = bool(pan_engine_configured)
            note = (
                "公开频道免登录贴 t.me 链接直接下；登录后可访问私有频道"
                if ready
                else "网盘引擎未配置"
            )
        elif ch == "engine":
            ready = bool(pan_engine_configured)
            note = "" if ready else "网盘引擎未配置"
        else:
            ready = bool(openlist_configured)
            note = "" if ready else "未找到 OpenList 本地服务"
        row = {**p, "ready": ready, "note": note}
        out.append(row)
    return out
