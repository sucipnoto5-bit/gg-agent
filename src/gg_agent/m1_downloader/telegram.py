"""Telegram 纸飞机渠道（#123/#124 补齐）。

link-downloader 支持 Telegram 公开/私有频道文件。GG-Agent 分两路：
- 公开频道消息链接 t.me/<channel>/<id>：免登录，抓官方 embed 预览页
  （t.me/<channel>/<id>?embed=1）解析文档/视频直链后走直链下载；
  解析不到文件就如实报错，不假装入队。
- 私有频道 t.me/c/<id>/<msg> 与邀请链接 t.me/+<hash>：必须登录账号
  （MTProto 凭证），当前明说待接并给下一步，不放假按钮、不存明文凭证。
"""

from __future__ import annotations

import html
import re
import urllib.request
from dataclasses import dataclass

_TME = re.compile(
    r"https?://(?:t\.me|telegram\.me)/(?:s/)?"
    r"(?:(?P<private>c/\d+/\d+)|(?P<invite>\+[A-Za-z0-9_-]+|joinchat/[A-Za-z0-9_-]+)"
    r"|(?P<channel>[A-Za-z][A-Za-z0-9_]{3,})/(?P<msg>\d+))",
    re.IGNORECASE,
)


@dataclass
class TelegramLink:
    url: str
    kind: str  # public | private | invite
    channel: str = ""
    message_id: int = 0


def parse_telegram_link(text: str) -> TelegramLink | None:
    m = _TME.search(text or "")
    if not m:
        return None
    if m.group("private"):
        return TelegramLink(url=m.group(0), kind="private")
    if m.group("invite"):
        return TelegramLink(url=m.group(0), kind="invite")
    return TelegramLink(
        url=m.group(0),
        kind="public",
        channel=m.group("channel"),
        message_id=int(m.group("msg")),
    )


def parse_embed_html(page: str) -> dict | None:
    """从 t.me embed 预览页解析文件直链与文件名；没有返回 None。"""
    page = html.unescape(page)
    doc = re.search(
        r'class="tgme_widget_message_document_wrap"[^>]*href="(?P<href>[^"]+)"', page
    ) or re.search(r'href="(?P<href>[^"]+)"[^>]*class="tgme_widget_message_document_wrap"', page)
    title = re.search(r'class="tgme_widget_message_document_title[^"]*"[^>]*>([^<]+)<', page)
    if doc:
        return {"url": doc.group("href"), "name": (title.group(1).strip() if title else "")}
    video = re.search(r'<video[^>]+src="(?P<src>[^"]+)"', page)
    if video:
        return {"url": video.group("src"), "name": ""}
    return None


def resolve_public(link: TelegramLink, timeout: float = 20) -> dict:
    """公开频道消息 -> 文件直链。失败抛 RuntimeError 带人话下一步。"""
    if link.kind != "public":
        raise RuntimeError(
            "私有频道/邀请链接需要先登录 Telegram 账号获取凭证，"
            "当前渠道待接：先在 Telegram 里把文件转发到公开频道或手动下载到 downloads 区。"
        )
    embed = f"https://t.me/{link.channel}/{link.message_id}?embed=1"
    req = urllib.request.Request(embed, headers={"User-Agent": "gg-agent/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 官方 t.me
            page = resp.read(2 << 20).decode("utf-8", "replace")
    except OSError as e:
        raise RuntimeError(f"打不开 Telegram 预览页（{e}），检查网络/代理后重试。") from e
    found = parse_embed_html(page)
    if not found:
        raise RuntimeError(
            "这条 Telegram 消息的预览页里没有可直下的文件"
            "（可能只有文字/图片，或频道关闭了预览）。换一条带文件的消息链接再试。"
        )
    return found
