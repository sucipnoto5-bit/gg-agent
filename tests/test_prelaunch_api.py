"""启动前体检端点：真 HTTP + 四区路径门 + 部署前预演。"""

import threading

import pytest

from gg_agent.server import make_server
from tests.fixtures.pe_factory import make_pe
from tests.test_sidecar_api import TOK, Client


@pytest.fixture()
def api(tmp_path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


def _game(root):
    make_pe(root / "Game.exe", bits=32, imports=("KERNEL32.dll", "MSVCR120.dll", "cn.dll"))
    make_pe(root / "unins000.exe")
    (root / "data.xp3").write_bytes(b"x" * 64)
    (root / "savedata").mkdir()
    (root / "savedata" / "a.kdt").write_bytes(b"x" * 16)
    return root


def test_prelaunch_over_http(api):
    c, ws = api
    _game(ws / "games" / "my-game")
    code, data = c.post("/api/library/prelaunch", {"game": "games/my-game"})
    assert code == 200, data
    assert data["game"] == "games/my-game" and data["engine"] == "kirikiri"
    assert data["main_exe"] == "Game.exe" and data["bits"] == 32
    checks = {x["id"]: x for x in data["checks"]}
    assert checks["missing_dlls"]["evidence"]["missing"] == ["cn.dll"]
    assert "Visual C++ 2013 x86" in checks["runtime_dlls"]["message"]
    assert checks["save_dir"]["severity"] == "ok"
    assert all(x["message"] and x["title"] for x in data["checks"])
    assert data["manual_checks"] and data["read_only"] is True


def test_prelaunch_target_path_rehearsal_and_extracted(api):
    c, ws = api
    _game(ws / "extracted" / "fresh")
    code, data = c.post(
        "/api/library/prelaunch",
        {"game": "extracted/fresh", "target_path": r"C:\Program Files\[汉化组] 游戏"},
    )
    assert code == 200, data
    assert data["path_basis"] == "target"
    checks = {x["id"]: x for x in data["checks"]}
    assert checks["location"]["severity"] == "warning"
    assert checks["path_non_ascii"]["severity"] == "warning"
    assert checks["path_special_chars"]["severity"] == "warning"


def test_prelaunch_path_gate_and_validation(api):
    c, ws = api
    _game(ws / "games" / "g")
    for body, status, code_name in [
        ({"game": "/etc"}, 422, "path_outside_workspace"),
        ({"game": "games/../downloads/x"}, 422, "path_outside_workspace"),
        ({"game": "downloads/g"}, 422, "path_outside_workspace"),
        ({"game": "games/missing"}, 404, "not_found"),
        ({"game": "games/g", "target_path": 123}, 422, "invalid_target_path"),
        ({"game": "games/g", "exe": ["Game.exe"]}, 422, "invalid_exe"),
    ]:
        code, data = c.post("/api/library/prelaunch", body)
        assert code == status and data["error"]["code"] == code_name, (body, data)
    assert c.post("/api/library/prelaunch", {"game": "games/g"}, token=None)[0] == 401
