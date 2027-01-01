"""#260 D1 数值编辑端点测试：真 HTTP + 真文件，全离线。

链路按真实验收走：preview 出计划卡 → /api/agent/mcp-plans/confirm 由界面
确认面签发一次性确认码 → apply 落盘 → rollback 按备份逐字节还原。
不直调 SidecarApp 冒充链路；清理只靠 tmp_path。
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gg_agent.server import make_server

TOK = "t" * 24

SPEC = {
    "game": "演示RPG",
    "fields": [
        {"label": "金币", "path": "gold", "type": "int", "min": 0, "max": 9999999},
        {"label": "药水数量", "path": "items.potion", "type": "int", "min": 0, "max": 99},
    ],
    "templates": {"捡点药水": {"add": {"药水数量": 10}}},
}

SAVE = {"gold": 100, "items": {"potion": 3}}


class Client:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, body: dict | None = None):
        headers = {"Content-Type": "application/json", "X-GG-Token": TOK}
        data = json.dumps(body).encode() if body is not None else None
        if method == "POST" and data is None:
            data = b"{}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def get(self, path: str):
        return self.call("GET", path)

    def post(self, path: str, body: dict | None = None):
        return self.call("POST", path, body if body is not None else {})


@pytest.fixture()
def api(tmp_path: Path):
    srv, _ = make_server(token=TOK, workspace=tmp_path / "ws", pan_cmd=[])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield Client(srv.server_address[1]), tmp_path / "ws"
    srv.shutdown()


@pytest.fixture()
def seeded(api):
    client, ws = api
    save = ws / "games" / "demo" / "save1.json"
    save.parent.mkdir(parents=True, exist_ok=True)
    save.write_text(json.dumps(SAVE), encoding="utf-8")
    return client, ws, save


def _preview(client: Client, body: dict):
    return client.post("/api/values/preview", {"spec": SPEC, **body})


def test_preview_confirm_apply_end_to_end(seeded) -> None:
    client, ws, save = seeded
    status, resp = _preview(
        client, {"save": "games/demo/save1.json", "changes": [{"label": "金币", "value": 5000}]}
    )
    assert status == 200
    card = resp["card"]
    assert card["game"] == "演示RPG"
    assert card["fields"][0]["old_stored"] == 100
    assert card["fields"][0]["new_stored"] == 5000
    assert "5000" in card["summary"]

    status, confirmed = client.post("/api/agent/mcp-plans/confirm", {"plan_id": resp["plan_id"]})
    assert status == 200
    code = confirmed["confirmation_code"]

    status, applied = client.post(
        "/api/values/apply", {"plan_id": resp["plan_id"], "confirmation_code": code}
    )
    assert status == 200
    assert applied["save"] == "games/demo/save1.json"
    assert json.loads(save.read_text(encoding="utf-8"))["gold"] == 5000
    assert applied["backup"]["backup"].startswith("backups/value-engine/")
    backup_file = ws / applied["backup"]["backup"]
    assert backup_file.is_file()
    assert json.loads(backup_file.read_text(encoding="utf-8"))["gold"] == 100


def test_apply_with_template_via_preview(seeded) -> None:
    client, _, save = seeded
    status, resp = _preview(client, {"save": "games/demo/save1.json", "template": "捡点药水"})
    assert status == 200
    assert resp["card"]["fields"][0]["new_stored"] == 13
    _, confirmed = client.post("/api/agent/mcp-plans/confirm", {"plan_id": resp["plan_id"]})
    status, applied = client.post(
        "/api/values/apply",
        {"plan_id": resp["plan_id"], "confirmation_code": confirmed["confirmation_code"]},
    )
    assert status == 200
    assert json.loads(save.read_text(encoding="utf-8"))["items"]["potion"] == 13


def test_apply_without_confirmation_code_rejected(seeded) -> None:
    client, _, save = seeded
    before = save.read_bytes()
    _, resp = _preview(
        client, {"save": "games/demo/save1.json", "changes": [{"label": "金币", "value": 5000}]}
    )
    status, err = client.post("/api/values/apply", {"plan_id": resp["plan_id"]})
    assert status == 403
    assert err["error"]["code"] == "confirmation_invalid"
    assert save.read_bytes() == before  # 缺确认码零写入

    status, err = client.post(
        "/api/values/apply", {"plan_id": resp["plan_id"], "confirmation_code": "deadbeef"}
    )
    assert status == 403
    assert save.read_bytes() == before


def test_apply_replay_rejected(seeded) -> None:
    client, _, save = seeded
    _, resp = _preview(
        client, {"save": "games/demo/save1.json", "changes": [{"label": "金币", "value": 5000}]}
    )
    _, confirmed = client.post("/api/agent/mcp-plans/confirm", {"plan_id": resp["plan_id"]})
    status, _ = client.post(
        "/api/values/apply",
        {"plan_id": resp["plan_id"], "confirmation_code": confirmed["confirmation_code"]},
    )
    assert status == 200
    status, err = client.post(
        "/api/values/apply",
        {"plan_id": resp["plan_id"], "confirmation_code": confirmed["confirmation_code"]},
    )
    assert status in (403, 409)  # 确认码一次性：重放被拒
    assert err["error"]["code"] in ("confirmation_invalid", "plan_already_executed")


def test_preview_errors_are_honest(seeded) -> None:
    client, _, _ = seeded
    status, err = client.post(
        "/api/values/preview", {"spec": SPEC, "save": "games/demo/save1.json"}
    )
    assert status == 422
    assert err["error"]["code"] == "invalid_changes"

    status, err = _preview(
        client,
        {"save": "games/demo/save1.json", "changes": [{"label": "不存在的标签", "value": 1}]},
    )
    assert status == 422
    assert err["error"]["code"] == "label_unknown"
    assert "不存在的标签" in err["error"]["message"]

    status, err = _preview(
        client, {"save": "../outside.json", "changes": [{"label": "金币", "value": 1}]}
    )
    assert status == 422
    assert err["error"]["code"] == "path_outside_workspace"

    status, err = _preview(
        client, {"save": "games/demo/missing.json", "changes": [{"label": "金币", "value": 1}]}
    )
    assert status == 404
    assert err["error"]["code"] == "not_found"

    status, err = client.post("/api/values/preview", {"changes": [{"label": "金币", "value": 1}]})
    assert status == 422
    assert err["error"]["code"] == "spec_missing"


def test_inspect_endpoint_reuses_save_inspect(seeded) -> None:
    client, ws, _ = seeded
    binary = ws / "games" / "demo" / "junk.dat"
    binary.write_bytes(b"\x00\x01\x02")
    status, resp = client.get("/api/values/inspect?path=games/demo")
    assert status == 200
    assert resp["files"]["save1.json"]["fields"]["gold"] == 100
    assert resp["files"]["junk.dat"]["format"] == "unknown_binary"
    assert resp["path"] == "games/demo"

    status, err = client.get("/api/values/inspect?path=../../etc")
    assert status == 422


def test_rollback_endpoint_restores_bytes(seeded) -> None:
    client, _, save = seeded
    original_bytes = save.read_bytes()
    _, resp = _preview(
        client, {"save": "games/demo/save1.json", "changes": [{"label": "金币", "value": 5000}]}
    )
    _, confirmed = client.post("/api/agent/mcp-plans/confirm", {"plan_id": resp["plan_id"]})
    _, applied = client.post(
        "/api/values/apply",
        {"plan_id": resp["plan_id"], "confirmation_code": confirmed["confirmation_code"]},
    )
    assert json.loads(save.read_text(encoding="utf-8"))["gold"] == 5000

    status, rolled = client.post(
        "/api/values/rollback",
        {
            "save": applied["save"],
            "backup": applied["backup"]["backup"],
            "sha256_before": applied["backup"]["sha256_before"],
        },
    )
    assert status == 200
    assert save.read_bytes() == original_bytes  # 逐字节还原

    status, err = client.post(
        "/api/values/rollback",
        {
            "save": applied["save"],
            "backup": applied["backup"]["backup"],
            "sha256_before": "0" * 64,
        },
    )
    assert status == 422
    assert err["error"]["code"] == "backup_mismatch"
    assert save.read_bytes() == original_bytes  # 拒绝时也不动文件
