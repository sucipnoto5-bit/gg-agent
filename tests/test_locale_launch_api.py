"""转区启动侧车端点：真 HTTP + 假工具脚本模拟 LEProc/LRProc。

真启动用例只在 POSIX 跑（假工具是脚本）；Windows 真机启动归 #40。
计划/探测/记忆端点跨平台都跑。
"""

import sys
import threading

import pytest

from gg_agent.server import make_server
from tests.fixtures.pe_factory import make_pe
from tests.m5_library.test_locale_launch import LE_GUID_JA, LR_GUID_JA, make_le, make_lr
from tests.test_sidecar_api import TOK, Client

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="假工具是 POSIX 脚本")


@pytest.fixture()
def api(tmp_path):
    tools = tmp_path / "tools"
    make_le(tools / "Locale Emulator", exit_code=3)  # LE 假装失败，验降级
    make_lr(tools / "Locale Remulator", exit_code=0)
    srv, _ = make_server(
        token=TOK, workspace=tmp_path / "ws", pan_cmd=[], locale_search_dirs=[tools]
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


def _game(ws, name="my-game", bits=32):
    root = ws / "games" / name
    make_pe(root / "Game.exe", bits=bits)
    (root / "data.xp3").write_bytes(b"x" * 64)
    return root


def test_locale_tools_and_plan_over_http(api):
    c, ws = api
    _game(ws)
    code, data = c.get("/api/library/locale-tools")
    assert code == 200, data
    tools = {t["id"]: t for t in data["tools"]}
    assert tools["le"]["found"] and tools["lr"]["found"]
    assert not tools["ntleas"]["found"]
    assert "不随包分发" in tools["ntleas"]["download_guidance"]

    code, plan = c.post("/api/library/launch/plan", {"game": "games/my-game"})
    assert code == 200, plan
    assert plan["mode"] == "locale" and plan["selected_tool"] == "le"
    assert plan["command"][1:3] == ["-runas", LE_GUID_JA]
    assert plan["main_exe"] == "Game.exe" and plan["bits"] == 32
    assert plan["prelaunch"]["blockers"] == []


@posix_only
def test_launch_falls_back_and_remembers_success(api):
    c, ws = api
    _game(ws)
    code, data = c.post("/api/library/launch", {"game": "games/my-game", "wait_seconds": 5})
    assert code == 200, data
    assert data["result"]["launched"] and data["result"]["tool"] == "lr"
    assert [t["tool"] for t in data["result"]["tried"]] == ["le", "lr"]

    # 成功方案记忆：下次计划优先 LR
    code, plan = c.post("/api/library/launch/plan", {"game": "games/my-game"})
    assert code == 200 and plan["attempts"][0]["tool"] == "lr"
    assert plan["saved_profile"]["last_tool"] == "lr"
    assert plan["saved_profile"]["last_outcome"] == "success"


def test_launch_profile_save_get_and_validation(api):
    c, ws = api
    _game(ws)
    code, data = c.post(
        "/api/library/launch/profile",
        {
            "game": "games/my-game",
            "mode": "locale",
            "variant": "patched_cht",
            "region": "zh-TW",
            "tool": "le",
            "args": ["-windowed"],
        },
    )
    assert code == 200, data
    assert data["profile"]["region"] == "zh-TW"
    code, data = c.get("/api/library/launch/profile?game=games/my-game")
    assert code == 200 and data["profile"]["tool"] == "le"
    # 计划吃记忆：繁中区域 + 参数
    code, plan = c.post("/api/library/launch/plan", {"game": "games/my-game"})
    assert code == 200 and plan["region"] == "zh-TW"
    assert "-windowed" in plan["command"]

    code, data = c.post("/api/library/launch/profile", {"game": "games/my-game", "region": "xx"})
    assert code == 422 and data["error"]["code"] == "invalid_launch_profile"


def test_launch_feedback_classifies_and_plans_next(api):
    c, ws = api
    _game(ws)
    code, data = c.post(
        "/api/library/launch/feedback",
        {
            "game": "games/my-game",
            "tool": "le",
            "outcome": "failure",
            "error_text": "Enum parse error",
        },
    )
    assert code == 200, data
    assert data["classification"]["kind"] == "profile_parse_error"
    assert data["next_plan"]["selected_tool"] == "lr"
    assert data["next_plan"]["command"][1] == LR_GUID_JA


def test_launch_path_gate_and_no_main_exe(api):
    c, ws = api
    _game(ws)
    (ws / "games" / "empty").mkdir(parents=True)
    for body, status, code_name in [
        ({"game": "/etc"}, 422, "path_outside_workspace"),
        ({"game": "downloads/g"}, 422, "path_outside_workspace"),
        ({"game": "games/missing"}, 404, "not_found"),
        ({"game": "games/empty"}, 422, "no_main_exe"),
        ({"game": "games/my-game", "mode": "warp"}, 422, "invalid_launch_options"),
        ({"game": "games/my-game", "args": "x"}, 422, "invalid_args"),
    ]:
        code, data = c.post("/api/library/launch/plan", body)
        assert code == status and data["error"]["code"] == code_name, (body, data)
    assert c.post("/api/library/launch/plan", {"game": "games/my-game"}, token=None)[0] == 401
