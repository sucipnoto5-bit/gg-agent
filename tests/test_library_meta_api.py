"""issue #58 游戏资料与封面：真 HTTP + 真文件系统 + 真图片。

PNG 在测试里按规范逐块构造（IHDR/IDAT/IEND 带 CRC，可被解码器打开），
JPEG 是 Pillow 生成的 320x448 纯色图内嵌 base64。封面三档优先级、
meta 往返、非法字段、路径穿越/符号链接逃逸都走真链路，不用 mock。
"""

import base64
import json
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

import pytest

from gg_agent.server import make_server

TOK = "t" * 24

# Pillow 生成的真 JPEG（320x448 纯色，quality=85），不是拼的头。
JPEG_320x448 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAUDBAQEAwUEBAQFBQUGBwwIBwcHBw8LCwkMEQ8SEhEPERETFhwXExQa"
    "FRERGCEYGh0dHx8fExciJCIeJBweHx7/2wBDAQUFBQcGBw4ICA4eFBEUHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4e"
    "Hh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh7/wAARCAHAAUADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAA"
    "AAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk"
    "M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKT"
    "lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QA"
    "HwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdh"
    "cRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hp"
    "anN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk"
    "5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDzmiiivJP6FCiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
    "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKK"
    "ACiiigAooooAKKKKACiiigAooooAKKKKACiiigD/2Q=="
)


def make_png(width: int, height: int, rgb=(30, 90, 200)) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        if method in ("POST", "PATCH") and data is None:
            data = b"{}"
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json", "X-GG-Token": TOK},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def meta(self, name):
        return self.call("GET", f"/api/library/games/{urllib.parse.quote(name, safe='')}/meta")

    def patch_meta(self, name, body):
        return self.call(
            "PATCH", f"/api/library/games/{urllib.parse.quote(name, safe='')}/meta", body
        )


@pytest.fixture()
def api(tmp_path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


def install_game(ws: Path, name="海风来信", files: dict | None = None) -> Path:
    game = ws / "games" / name
    game.mkdir(parents=True, exist_ok=True)
    (game / "game.exe").write_bytes(b"MZ" + b"\x00" * 64)
    for rel, data in (files or {}).items():
        target = game / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return game


def scan(c: Client):
    code, data = c.call("POST", "/api/library/scan", {})
    assert code == 200, data
    return data


def test_meta_roundtrip_and_partial_patch(api):
    c, ws = api
    install_game(ws)
    scan(c)
    code, data = c.meta("海风来信")
    assert code == 200, data
    assert data["meta"] == {
        "maker": None,
        "title": None,
        "release_date": None,
        "tags": [],
        "memo": None,
    }
    assert data["cover"]["source"] == "placeholder"
    assert data["cover"]["data_url"] is None

    code, data = c.patch_meta(
        "海风来信",
        {
            "maker": "  海风社 ",
            "title": "海风来信 ～初回版～",
            "release_date": "2024-02-29",
            "tags": ["纯爱", "学园", "纯爱"],
            "memo": "第一行\n第二行",
        },
    )
    assert code == 200, data
    assert data["meta"]["maker"] == "海风社"
    assert data["meta"]["tags"] == ["纯爱", "学园"]  # 去重保序

    # 部分更新：只改 memo，其余不动；null 清除单字段
    code, data = c.patch_meta("海风来信", {"memo": None, "maker": ""})
    assert code == 200, data
    assert data["meta"]["memo"] is None and data["meta"]["maker"] is None
    assert data["meta"]["title"] == "海风来信 ～初回版～"

    # 列表带 meta 与封面来源（不带图数据）
    code, data = c.call("GET", "/api/library/games")
    assert code == 200
    game = data["games"][0]
    assert game["title"] == "海风来信 ～初回版～"
    assert game["release_date"] == "2024-02-29"
    assert game["cover"]["source"] == "placeholder"
    assert game["cover"]["data_url"] is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"unknown_field": "x"},
        {"maker": "x" * 201},
        {"title": 123},
        {"release_date": "2024-02-30"},
        {"release_date": "2024/02/01"},
        {"release_date": "1800-01-01"},
        {"tags": "纯爱"},
        {"tags": ["x"] * 33},
        {"tags": [""]},
        {"tags": ["x" * 51]},
        {"memo": "x" * 2001},
        {"memo": "bad\x00memo"},
        {"maker": "bad\x07maker"},
        {"cover_path": "games/x/cover.png", "cover_data_url": "data:image/png;base64,AAAA"},
    ],
)
def test_meta_invalid_fields_rejected(api, body):
    c, ws = api
    install_game(ws)
    scan(c)
    code, data = c.patch_meta("海风来信", body)
    assert code == 422, data
    assert data["error"]["code"] in ("invalid_meta", "invalid_cover")


def test_meta_unknown_game_and_name_traversal(api):
    c, ws = api
    install_game(ws)
    scan(c)
    assert c.meta("不存在的游戏")[0] == 404
    assert c.patch_meta("不存在的游戏", {"maker": "x"})[0] == 404
    for evil in ("../海风来信", "..", ".", "a/b", "a\\b", "C:evil"):
        code, data = c.meta(evil)
        assert code == 422, (evil, data)
        assert data["error"]["code"] == "invalid_game_name"
    # 未编码的斜杠也进不了别的路由
    code, _ = c.call("GET", "/api/library/games/../meta")
    assert code in (404, 422)


def test_directory_cover_discovery_rules(api):
    c, ws = api
    install_game(
        ws,
        files={
            "title.png": make_png(800, 600),  # title 组，尺寸合格
            "cover.jpg": make_png(400, 560),  # PNG 内容冒充 .jpg：头与后缀不符，淘汰
            "icon.png": make_png(64, 64),  # 文件名不命中且太小
            "screenshot.png": make_png(1280, 720),  # 截图不算封面
        },
    )
    scan(c)
    code, data = c.meta("海风来信")
    assert code == 200, data
    cover = data["cover"]
    assert cover["source"] == "directory"
    assert cover["path"] == "games/海风来信/title.png"
    assert (cover["width"], cover["height"], cover["format"]) == (800, 600, "png")
    assert cover["aspect_ratio"] == round(800 / 600, 4)
    assert cover["data_url"].startswith("data:image/png;base64,")
    assert base64.b64decode(cover["data_url"].split(",", 1)[1]) == make_png(800, 600)

    # 真 cover.jpg（JPEG 头）优先于 title.png
    (ws / "games" / "海风来信" / "cover.jpg").write_bytes(JPEG_320x448)
    code, data = c.meta("海风来信")
    cover = data["cover"]
    assert cover["source"] == "directory" and cover["format"] == "jpeg"
    assert (cover["width"], cover["height"]) == (320, 448)
    assert cover["data_url"].startswith("data:image/jpeg;base64,")


def test_directory_cover_size_rules_and_subdir(api):
    c, ws = api
    install_game(
        ws,
        files={
            "cover.png": make_png(100, 140),  # 太小，淘汰
            "image/title_bg.png": make_png(640, 480),  # 一层子目录可认
            "deep/nested/cover.png": make_png(400, 560),  # 两层不看
        },
    )
    scan(c)
    code, data = c.meta("海风来信")
    assert code == 200, data
    assert data["cover"]["path"] == "games/海风来信/image/title_bg.png"


def test_user_cover_path_beats_directory_and_clear_falls_back(api):
    c, ws = api
    install_game(ws, files={"cover.png": make_png(400, 560)})
    picked = ws / "downloads" / "我选的图.png"
    picked.parent.mkdir(parents=True, exist_ok=True)
    picked.write_bytes(make_png(300, 300, rgb=(10, 200, 10)))
    scan(c)

    code, data = c.patch_meta("海风来信", {"cover_path": "downloads/我选的图.png"})
    assert code == 200, data
    assert data["cover"]["source"] == "user"
    assert data["cover"]["path"] == "downloads/我选的图.png"
    assert (data["cover"]["width"], data["cover"]["height"]) == (300, 300)

    code, data = c.patch_meta("海风来信", {"cover_path": None})
    assert code == 200, data
    assert data["cover"]["source"] == "directory"  # 清除手选后回落目录识别


def test_user_cover_upload_data_url(api):
    c, ws = api
    install_game(ws, files={"cover.png": make_png(400, 560)})
    scan(c)
    upload = make_png(240, 336, rgb=(200, 160, 20))
    data_url = "data:image/png;base64," + base64.b64encode(upload).decode()
    code, data = c.patch_meta("海风来信", {"cover_data_url": data_url})
    assert code == 200, data
    assert data["cover"]["source"] == "user"
    assert data["cover"]["path"].startswith(".covers/")
    assert base64.b64decode(data["cover"]["data_url"].split(",", 1)[1]) == upload
    # 上传件真落盘在工作区 .covers/ 内
    stored = ws / data["cover"]["path"]
    assert stored.read_bytes() == upload

    # 声明 png 实际 jpeg、假图、超大都拒
    fake = "data:image/png;base64," + base64.b64encode(JPEG_320x448).decode()
    assert c.patch_meta("海风来信", {"cover_data_url": fake})[0] == 422
    not_image = "data:image/png;base64," + base64.b64encode(b"hello world").decode()
    assert c.patch_meta("海风来信", {"cover_data_url": not_image})[0] == 422
    assert c.patch_meta("海风来信", {"cover_data_url": "https://example.com/x.png"})[0] == 422


@pytest.mark.parametrize(
    "evil",
    [
        "../secret.png",
        "downloads/../../secret.png",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        ".covers/1.img",  # 内部目录不接受外部指定
        "games",  # 区根不是文件
    ],
)
def test_cover_path_traversal_rejected(api, evil):
    c, ws = api
    install_game(ws)
    (ws.parent / "secret.png").write_bytes(make_png(300, 300))
    scan(c)
    code, data = c.patch_meta("海风来信", {"cover_path": evil})
    assert code == 422, (evil, data)


def test_cover_symlink_escape_rejected(api):
    c, ws = api
    outside = ws.parent / "outside.png"
    outside.write_bytes(make_png(300, 300))
    install_game(ws, files={"cover.png": make_png(400, 560)})
    link = ws / "downloads" / "link.png"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("本机不能建符号链接（Windows 无权限时跳过，不假绿）")
    scan(c)
    code, data = c.patch_meta("海风来信", {"cover_path": "downloads/link.png"})
    assert code == 422, data

    # 游戏目录里的 cover 是指向区外的链接：识别时跳过，不顺链接读
    game_cover = ws / "games" / "海风来信" / "cover.png"
    game_cover.write_bytes(make_png(400, 560))  # 先确认真图能认
    assert c.meta("海风来信")[1]["cover"]["source"] == "directory"
    game_cover2 = ws / "games" / "海风来信" / "jacket.png"
    game_cover2.symlink_to(outside)
    code, data = c.meta("海风来信")
    assert data["cover"]["path"] == "games/海风来信/cover.png"


def test_cover_path_not_image_rejected(api):
    c, ws = api
    install_game(ws)
    fake = ws / "downloads" / "fake.png"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_bytes(b"this is not a png at all, just text with a png name")
    scan(c)
    code, data = c.patch_meta("海风来信", {"cover_path": "downloads/fake.png"})
    assert code == 422 and data["error"]["code"] == "invalid_cover"
    assert c.patch_meta("海风来信", {"cover_path": "downloads/missing.png"})[0] == 404


def test_meta_ambiguous_name_409(api):
    import sqlite3

    c, ws = api
    install_game(ws)
    scan(c)
    conn = sqlite3.connect(ws / "gg_agent.db")
    conn.execute(
        "INSERT INTO installed_games(name,path) VALUES (?,?)",
        ("海风来信", str(ws / "games" / "另一份拷贝")),
    )
    conn.commit()
    conn.close()
    code, data = c.meta("海风来信")
    assert code == 409 and data["error"]["code"] == "game_name_ambiguous"


def test_upload_covers_dir_symlink_rejected(api):
    c, ws = api
    install_game(ws)
    scan(c)
    outside = ws.parent / "outside-covers"
    outside.mkdir()
    try:
        (ws / ".covers").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("本机不能建符号链接（Windows 无权限时跳过，不假绿）")
    upload = make_png(240, 336)
    data_url = "data:image/png;base64," + base64.b64encode(upload).decode()
    code, data = c.patch_meta("海风来信", {"cover_data_url": data_url})
    assert code == 422, data
    assert list(outside.iterdir()) == []  # 没顺着链接写出去


def test_meta_method_not_allowed(api):
    c, ws = api
    install_game(ws)
    scan(c)
    code, _ = c.call("POST", "/api/library/games/%E6%B5%B7%E9%A3%8E%E6%9D%A5%E4%BF%A1/meta", {})
    assert code == 405
