"""Day 11 路线A测试：分享文案解析、质量排序、版本兼容。"""

from gg_agent.m3_translator.find_cn import (
    PatchResource,
    parse_share_text,
    parse_version,
    patch_covers,
    quality_key,
    search_localization,
)


def test_parse_share_text_quark_with_pwd():
    urls, pwd = parse_share_text(
        "【下载链接】链接：https://pan.quark.cn/s/5a7f1973e406 提取码：ab12 请保存"
    )
    assert urls == ["https://pan.quark.cn/s/5a7f1973e406"]
    assert pwd == "ab12"


def test_parse_share_text_baidu_and_junk():
    urls, pwd = parse_share_text(
        "链接: https://pan.baidu.com/s/1GmxC-jAlSmVPKEIP9hPv9w?pwd=hngp 提取码: hngp 祝开心。"
    )
    assert len(urls) == 1 and "pan.baidu.com" in urls[0]
    assert pwd == "hngp"


def test_parse_share_text_no_link_no_pwd():
    assert parse_share_text("今天天气不错") == ([], "")


def test_patch_covers_semver():
    assert patch_covers("1.0", "1.3.1")  # 补丁 >= 本体
    assert patch_covers("v1.3.1", "1.3.1")  # 相等兼容
    assert patch_covers("1.0.0", "1.3")  # 补齐短版本
    assert not patch_covers("1.4", "1.3.1")  # 补丁低于本体
    assert not patch_covers("2.0", "1.9.9")  # 跨大版本
    assert not patch_covers("垃圾", "1.3")  # 本体解析不出


def test_parse_version_edge():
    assert parse_version("v1.3.1") == (1, 3, 1)
    assert parse_version("版本1.0") == (1, 0)
    assert parse_version("没有版本号") == (0,)


def test_quality_order_verified_beats_downloads():
    verified = PatchResource("A", urls=["https://pan.quark.cn/s/a"], verified=True, downloads=10)
    hot = PatchResource("B", urls=["https://pan.quark.cn/s/b"], downloads=99999)
    assert quality_key(verified) > quality_key(hot)


def test_quality_order_version_match_beats_hot():
    matched = PatchResource("A", urls=["x"], version="1.3.1", downloads=5)
    mismatched = PatchResource("B", urls=["x"], version="0.9.9", downloads=99999)
    assert quality_key(matched, game_version="1.0") > quality_key(mismatched, game_version="1.0")


def test_search_localization_sorted_and_truncated():
    items = [
        {"name": "机翻", "text": "链接：https://pan.quark.cn/s/aaabb 提取码：zz11"},
        {"name": "通关验证版", "text": "https://pan.quark.cn/s/ccc", "verified": True},
        {"name": "无链接纯描述", "text": "什么都没有"},
    ]

    def fake_fetch(title):
        assert title == "天川纱雪"
        return items

    out = search_localization("天川纱雪", fake_fetch, game_version="1.0")
    assert [r.name for r in out] == ["通关验证版", "机翻"]  # 无链接的过滤掉，验证版排前
    assert out[1].pwd == "zz11"  # 文案里的提取码被抽出
