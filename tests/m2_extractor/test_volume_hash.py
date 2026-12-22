"""逐卷哈希点名（issue #39）：真分卷、真翻字节、真贴列表断言点名。

样例是真造的：真 zip 切成 .001/.002/.003 三卷，校验列表按发布页
形态拼，翻掉一卷的字节后必须只点名那一卷——其余卷不许陪绑，
更不许退回「整包重下」。
"""

import hashlib
import os
import zipfile

import pytest

from gg_agent.m2_extractor.volume_hash import parse_checklist, verify_checklist


def digest(data: bytes, algo: str = "md5") -> str:
    return hashlib.new(algo, data, usedforsecurity=False).hexdigest()


def make_volumes(tmp_path, names=("game.7z.001", "game.7z.002", "game.7z.003")):
    """真 zip 切三卷。回 (目录, {卷名: 原始字节})。"""
    src = tmp_path / "src.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("game.exe", os.urandom(200_000))
        z.writestr("说明.txt", "中文说明" * 1000)
    data = src.read_bytes()
    step = len(data) // len(names)
    chunks = [data[i * step : (i + 1) * step] for i in range(len(names) - 1)]
    chunks.append(data[(len(names) - 1) * step :])
    down = tmp_path / "downloads"
    down.mkdir()
    originals = {}
    for name, chunk in zip(names, chunks, strict=True):
        (down / name).write_bytes(chunk)
        originals[name] = chunk
    return down, originals


def test_flip_one_volume_byte_names_only_that_volume(tmp_path):
    down, originals = make_volumes(tmp_path)
    checklist = "\n".join(f"{digest(b)}  {n}" for n, b in originals.items())
    bad = bytearray(originals["game.7z.002"])
    bad[len(bad) // 2] ^= 0xFF
    (down / "game.7z.002").write_bytes(bytes(bad))

    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["status"] == "problems"
    assert report["bad_volumes"] == ["game.7z.002"]
    assert report["missing"] == [] and report["extra"] == []
    assert sorted(report["ok"]) == ["game.7z.001", "game.7z.003"]
    by_name = {e["name"]: e for e in report["entries"]}
    assert by_name["game.7z.002"]["status"] == "mismatch"
    assert by_name["game.7z.002"]["volume"] == 2
    assert by_name["game.7z.002"]["actual"] == digest(bytes(bad))
    diag = report["diagnosis"]
    assert diag["code"] == "archive_crc_mismatch"
    assert "只重下坏的那几卷" in diag["suggestion"]


def test_all_ok_is_archive_ok_not_false_alarm(tmp_path):
    down, originals = make_volumes(tmp_path)
    checklist = "\n".join(f"{n} {digest(b, 'sha256')}" for n, b in originals.items())
    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["status"] == "ok"
    assert report["diagnosis"]["code"] == "archive_ok"
    assert report["bad_volumes"] == report["missing"] == report["extra"] == []


def test_missing_and_extra_and_bad_listed_separately(tmp_path):
    down, originals = make_volumes(
        tmp_path, names=("g.part1.rar", "g.part2.rar", "g.part3.rar", "g.part4.rar")
    )
    checklist = "\n".join(f"{digest(b)} *{n}" for n, b in originals.items())
    (down / "g.part3.rar").rename(tmp_path / "g.part3.rar.gone")  # 缺卷
    bad = bytearray(originals["g.part2.rar"])
    bad[0] ^= 1
    (down / "g.part2.rar").write_bytes(bytes(bad))  # 坏卷
    (down / "g.part5.rar").write_bytes(b"stray")  # 列表外多余卷
    (down / "说明.txt").write_text("不是卷，不该进 extra", encoding="utf-8")
    (down / "g.part2.rar.rev").write_bytes(b"rev")  # 恢复卷也不算多余

    report = verify_checklist(down / "g.part1.rar", checklist)
    assert report["missing"] == ["g.part3.rar"]
    assert report["bad_volumes"] == ["g.part2.rar"]
    assert [e["name"] for e in report["extra"]] == ["g.part5.rar"]
    assert report["diagnosis"]["code"] == "archive_volume_problems"
    assert "缺少" in report["diagnosis"]["message"]
    assert "损坏" in report["diagnosis"]["message"]


def test_no_checklist_claims_nothing(tmp_path):
    down, _ = make_volumes(tmp_path)
    for text in ("", "   \n", "发布页说明：解压密码见评论区\n没有校验值"):
        report = verify_checklist(down / "game.7z.001", text)
        assert report["status"] == "no_checklist"
        assert report["bad_volumes"] == report["missing"] == []
        assert report["diagnosis"]["code"] == "volume_hash_no_checklist"
        assert "定位不了" in report["diagnosis"]["message"]


@pytest.mark.parametrize(
    "line",
    [
        "{h}  {n}",  # GNU 双空格
        "{h} *{n}",  # GNU 二进制标记
        "{h}\t{n}",
        "{h}　{n}",  # 全角空格
        "{n}  {h}",
        "{n}: {h}",
        "{n}：{h}",  # 全角冒号
        "{n} = {h}",
        "MD5 ({n}) = {h}",  # BSD
        "MD5({n})={h}",
        "{n} MD5: {h}",
        "MD5: {h} {n}",
        '"{n}" {h}',
        "- {h} {n}",
        "1. {h} {n}",
        "| {n} | {h} |",
        "| {h} | {n} |",
        "{H}  {n}",  # 大写 hash
        "文件名：{n} MD5：{h}",
        "{n} (1.2 GB) {h}",
        "{h} {n} (1.2 GB)",
        "【MD5】{h} {n}",
        "{n}的MD5是{h}",
    ],
)
def test_format_variants(tmp_path, line):
    down, originals = make_volumes(tmp_path)
    lines = []
    for n, b in originals.items():
        lines.append(line.format(h=digest(b), H=digest(b).upper(), n=n))
    report = verify_checklist(down / "game.7z.001", "\n".join(lines))
    assert report["status"] == "ok", report
    assert len(report["ok"]) == 3


def test_chinese_filenames_and_case_insensitive_local(tmp_path):
    names = ("中文游戏.part1.rar", "中文游戏.part2.rar", "中文游戏.part3.rar")
    down, originals = make_volumes(tmp_path, names=names)
    # 发布页大小写与本地不同（Windows 下载常见），hash 也大写
    lines = [f"{digest(b).upper()}  {n.upper()}" for n, b in originals.items()]
    report = verify_checklist(down / names[0], "\n".join(lines))
    assert report["status"] == "ok", report
    assert sorted(report["ok"]) == sorted(names)


def test_sha1_and_mixed_algorithms_and_dual_hash_line(tmp_path):
    down, originals = make_volumes(tmp_path)
    items = list(originals.items())
    lines = [
        f"{items[0][0]} MD5: {digest(items[0][1])} SHA256: {digest(items[0][1], 'sha256')}",
        f"{digest(items[1][1], 'sha1')}  {items[1][0]}",
        f"SHA-256 ({items[2][0]}) = {digest(items[2][1], 'sha256')}",
    ]
    report = verify_checklist(down / "game.7z.001", "\n".join(lines))
    assert report["status"] == "ok", report
    assert len(report["entries"]) == 4  # 第一卷两个算法都验


def test_pure_hashes_in_volume_order(tmp_path):
    down, originals = make_volumes(tmp_path)
    checklist = "\n".join(digest(b) for b in originals.values())
    bad = bytearray(originals["game.7z.003"])
    bad[-1] ^= 0x80
    (down / "game.7z.003").write_bytes(bytes(bad))
    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["bad_volumes"] == ["game.7z.003"]


def test_pure_hash_count_mismatch_does_not_guess(tmp_path):
    """纯 hash 条数对不上：中间缺卷会错位，不许把后面全报成坏卷。"""
    down, originals = make_volumes(tmp_path)
    (down / "game.7z.002").rename(tmp_path / "game.7z.002.gone")
    checklist = "\n".join(digest(b) for b in originals.values())
    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["bad_volumes"] == [] and report["missing"] == []
    assert len(report["ambiguous"]) == 3
    assert any("条数对不上" in i for i in report["issues"])


def test_mixed_named_and_pure_does_not_guess_pure(tmp_path):
    down, originals = make_volumes(tmp_path)
    items = list(originals.items())
    checklist = f"{digest(items[0][1])}  {items[0][0]}\n{digest(items[1][1])}"
    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["ok"] == ["game.7z.001"]
    assert len(report["ambiguous"]) == 1
    assert report["bad_volumes"] == []


def test_conflicting_hashes_for_same_file_are_ambiguous(tmp_path):
    down, originals = make_volumes(tmp_path)
    items = list(originals.items())
    checklist = "\n".join(
        [f"{digest(items[0][1])}  {items[0][0]}", f"{digest(b'other')}  {items[0][0]}"]
        + [f"{digest(b)}  {n}" for n, b in items[1:]]
    )
    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["bad_volumes"] == []  # 哪个 hash 是真的分不出来，不定罪
    assert [a["name"] for a in report["ambiguous"]] == ["game.7z.001"]


def test_unparsed_hex_line_reported_not_guessed(tmp_path):
    down, originals = make_volumes(tmp_path)
    checklist = "\n".join(f"{digest(b)}  {n}" for n, b in originals.items())
    checklist += "\n校验值 abcdef0123456789abcdef0123456789zz 不是标准形态"
    report = verify_checklist(down / "game.7z.001", checklist)
    assert report["status"] == "ok"
    assert len(report["unparsed_lines"]) == 1


def test_label_length_mismatch_not_trusted():
    parsed = parse_checklist(f"MD5: {digest(b'x', 'sha256')} game.7z.001")
    assert parsed.entries == []
    assert parsed.issues and "没采信" in parsed.issues[0]


def test_path_in_entry_stays_in_anchor_dir(tmp_path):
    down, originals = make_volumes(tmp_path)
    outside = tmp_path / "game.7z.002"
    outside.write_bytes(b"outside, must not be read")
    lines = [f"{digest(b)}  ../../{n}" for n, b in originals.items()]
    report = verify_checklist(down / "game.7z.001", "\n".join(lines))
    assert report["status"] == "ok", report  # 验的是目录内那份，不是外面那份


@pytest.mark.skipif(os.name == "nt", reason="Windows 建符号链接要权限，真机另验")
def test_symlink_volume_refused_not_followed(tmp_path):
    down, originals = make_volumes(tmp_path)
    target = tmp_path / "elsewhere.bin"
    target.write_bytes(originals["game.7z.002"])  # 内容是对的也不跟随
    (down / "game.7z.002").rename(tmp_path / "game.7z.002.gone")
    (down / "game.7z.002").symlink_to(target)
    checklist = "\n".join(f"{digest(b)}  {n}" for n, b in originals.items())
    report = verify_checklist(down / "game.7z.001", checklist)
    by_name = {e["name"]: e for e in report["entries"]}
    assert by_name["game.7z.002"]["status"] == "symlink_refused"
    assert report["bad_volumes"] == []
    assert report["status"] == "problems"


def test_streaming_hash_crosses_chunk_boundary(tmp_path):
    down = tmp_path / "downloads"
    down.mkdir()
    data = os.urandom(2_500_000)  # > 1 MiB 分块
    (down / "big.7z.001").write_bytes(data)
    (down / "big.7z.002").write_bytes(b"tail")
    checklist = f"{digest(data, 'sha256')}  big.7z.001\n{digest(b'tail', 'sha256')}  big.7z.002"
    seen = []
    report = verify_checklist(
        down / "big.7z.001", checklist, on_progress=lambda d, t, n: seen.append((d, t))
    )
    assert report["status"] == "ok"
    assert seen and seen[-1][0] == seen[-1][1] == len(data) + 4
    assert len(seen) >= 3  # 分块回调，不是整文件一次读完
