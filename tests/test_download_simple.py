"""下载极简化（#124）：磁力识别/路由、网盘清单、扫码 provider 校验。"""

from __future__ import annotations

import pytest

from gg_agent.agent.tools import Workspace
from gg_agent.m1_downloader.pan_providers import PAN_PROVIDERS, pan_providers
from gg_agent.server import ApiError, SidecarApp


def _app(tmp_path):
    return SidecarApp(Workspace(tmp_path / "ws"))


def test_pan_providers_cover_common_drives():
    ids = [p["id"] for p in PAN_PROVIDERS]
    for want in [
        "baidu",
        "quark",
        "pan123",
        "aliyun",
        "uc",
        "tianyi",
        "yidong",
        "115",
        "gdrive",
        "onedrive",
        "dropbox",
        "mega",
        "pikpak",
    ]:
        assert want in ids


def test_pan_providers_status_honest():
    rows = {p["id"]: p for p in pan_providers(False, False)}
    assert rows["mega"]["ready"] is True
    assert rows["aliyun"]["ready"] is False and "OpenList" in rows["aliyun"]["note"]
    assert rows["pikpak"]["ready"] is False


def test_detect_magnet_and_pan(tmp_path):
    app = _app(tmp_path)
    found = app.detect_links("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")
    assert found["magnet"]
    found = app.detect_links("https://www.alipan.com/s/abc 提取码: 1234")
    assert found["pan"] and not found["direct"]


def test_qr_rejects_non_qr_provider(tmp_path):
    app = _app(tmp_path)
    with pytest.raises(ApiError) as e:
        app.qr_start("mega")
    assert e.value.code == "provider_not_qr"


def test_telegram_provider_and_detect(tmp_path):
    rows = {p["id"]: p for p in pan_providers(False, False)}
    assert rows["telegram"]["ready"] is True and "公开频道" in rows["telegram"]["note"]
    app = _app(tmp_path)
    found = app.detect_links("看这个 https://t.me/somegamechan/123 好东西")
    assert found["telegram"]["kind"] == "public" and not found["direct"]
    found = app.detect_links("https://t.me/c/123456/78")
    assert found["telegram"]["kind"] == "private"


def test_telegram_private_honest_error(tmp_path):
    app = _app(tmp_path)
    with pytest.raises(ApiError) as e:
        app.download_job({"text": "https://t.me/+AbCdEfGh"})
    assert e.value.code == "telegram_login_required"


def test_telegram_embed_parse():
    from gg_agent.m1_downloader.telegram import parse_embed_html, parse_telegram_link

    page = (
        '<a class="tgme_widget_message_document_wrap" '
        'href="https://cdn.example/f.zip">x</a>'
        '<div class="tgme_widget_message_document_title">game.zip</div>'
    )
    assert parse_embed_html(page) == {"url": "https://cdn.example/f.zip", "name": "game.zip"}
    assert parse_embed_html("<p>只有文字</p>") is None
    assert parse_telegram_link("https://t.me/s/chan_name/9").kind == "public"
